"""Deterministic synthetic banking data for a single Slovenian retail customer.

The generator is pure (no I/O): given a seed and an `as_of` date it always produces the
same accounts, counterparties and transactions. `data.seed` persists the result.

Shape of the data (~500 transactions over 90 days, two accounts):
  * main account:   salary, rent, subscriptions, most groceries / restaurants, P2P transfers
  * second account: freelance income, most fuel, some groceries and transport
  * recurring payees: employer, landlord, subscriptions, a handful of friends and
    favourite merchants, so that "pay the landlord again" style requests are realistic.
"""

import calendar
import random
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from faker import Faker

from shared.iban import generate_si_iban

TZ = ZoneInfo("Europe/Ljubljana")
WINDOW_DAYS = 90
# Fixed default anchor so demos and evals are reproducible; pass as_of explicitly for "today".
DEFAULT_AS_OF = date(2026, 12, 20)
CENT = Decimal("0.01")
MIN_BALANCE_CUSHION = Decimal("500")

MAIN = "acc_main"
SECOND = "acc_second"


@dataclass(frozen=True)
class Account:
    id: str
    iban: str
    name: str
    owner_name: str
    opening_balance: Decimal
    opened_at: date
    currency: str = "EUR"


@dataclass(frozen=True)
class Counterparty:
    key: str
    name: str
    iban: str | None
    default_category: str
    is_merchant: bool


@dataclass(frozen=True)
class Transaction:
    account_id: str
    counterparty_key: str
    booked_at: datetime
    amount: Decimal
    category: str
    channel: str
    description: str
    currency: str = "EUR"


@dataclass
class Dataset:
    as_of: date
    accounts: list[Account]
    counterparties: list[Counterparty]
    transactions: list[Transaction] = field(default_factory=list)


# Card merchants: (brand, locations). Real brand names, synthetic transactions.
FUEL_STATIONS = [
    ("Petrol", ["Ljubljana Tržaška", "Ljubljana Celovška", "Kranj"]),
    ("OMV", ["Ljubljana Dunajska", "Domžale"]),
    ("MOL", ["Vrhnika"]),
]
GROCERY_STORES = [
    ("Mercator", ["Ljubljana Center", "Ljubljana Šiška"]),
    ("Spar", ["Ljubljana BTC"]),
    ("Hofer", ["Ljubljana Vič", "Domžale"]),
    ("Lidl", ["Ljubljana Rudnik"]),
    ("Tuš", ["Kranj"]),
    ("Pekarna Pečjak", ["Ljubljana"]),
]
TRANSPORT_MERCHANTS = [
    ("LPP Urbana", "Ljubljana"),
    ("Bolt", "Ljubljana"),
    ("Slovenske železnice", "Ljubljana"),
    ("Javno parkirišče Kongresni trg", "Ljubljana"),
]
CARD_SUBSCRIPTIONS = [  # (name, monthly amount, day of month)
    ("Netflix", Decimal("11.99"), 7),
    ("Spotify", Decimal("10.99"), 12),
    ("Microsoft 365", Decimal("9.99"), 21),
]
DIRECT_DEBIT_SUBSCRIPTIONS = [
    ("Telekom Slovenije d.d.", Decimal("39.99"), 5),
    ("Fitnes Klub Ljubljana d.o.o.", Decimal("45.00"), 3),
]


def _money(value: float | Decimal) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def _month_label_sl(d: date) -> str:
    months = [
        "januar", "februar", "marec", "april", "maj", "junij",
        "julij", "avgust", "september", "oktober", "november", "december",
    ]  # fmt: skip
    return f"{months[d.month - 1]} {d.year}"


def _at(d: date, rng: random.Random, start_hour: int = 7, end_hour: int = 21) -> datetime:
    minutes = rng.randrange(start_hour * 60, end_hour * 60)
    return datetime.combine(d, time(minutes // 60, minutes % 60), tzinfo=TZ)


def _business_day_on_or_before(d: date) -> date:
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _clamped(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _months_in_window(start: date, end: date) -> list[tuple[int, int]]:
    months, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        months.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return months


class _Builder:
    def __init__(self, seed: int, as_of: date) -> None:
        self.rng = random.Random(seed)
        self.fake = Faker("sl_SI")
        self.fake.seed_instance(seed)
        self.as_of = as_of
        self.start = as_of - timedelta(days=WINDOW_DAYS - 1)
        self._ibans: set[str] = set()
        self.counterparties: dict[str, Counterparty] = {}
        self.transactions: list[Transaction] = []

    # -- helpers -------------------------------------------------------------
    def iban(self, bank_code: str | None = None) -> str:
        while True:
            value = generate_si_iban(self.rng, bank_code)
            if value not in self._ibans:
                self._ibans.add(value)
                return value

    def counterparty(
        self, key: str, name: str, category: str, *, merchant: bool, with_iban: bool
    ) -> Counterparty:
        if key not in self.counterparties:
            self.counterparties[key] = Counterparty(
                key=key,
                name=name,
                iban=self.iban() if with_iban else None,
                default_category=category,
                is_merchant=merchant,
            )
        return self.counterparties[key]

    def add(
        self,
        account_id: str,
        cp: Counterparty,
        when: datetime,
        amount: Decimal,
        category: str,
        channel: str,
        description: str,
    ) -> None:
        if not (self.start <= when.date() <= self.as_of):
            return
        signed = amount if category == "income" else -amount
        self.transactions.append(
            Transaction(account_id, cp.key, when, _money(signed), category, channel, description)
        )

    def days(self):
        d = self.start
        while d <= self.as_of:
            yield d
            d += timedelta(days=1)

    def poisson(self, lam: float) -> int:
        # Knuth's algorithm; fine for small lambdas.
        threshold, k, p = pow(2.718281828459045, -lam), 0, 1.0
        while True:
            p *= self.rng.random()
            if p <= threshold:
                return k
            k += 1

    def pick_account(self, p_main: float) -> str:
        return MAIN if self.rng.random() < p_main else SECOND

    # -- recurring flows -----------------------------------------------------
    def recurring(self) -> None:
        employer = self.counterparty(
            "employer", f"{self.fake.last_name()} d.o.o.", "income", merchant=False, with_iban=True
        )
        landlord = self.counterparty(
            "landlord", self.fake.name(), "rent", merchant=False, with_iban=True
        )
        client = self.counterparty(
            "freelance_client",
            f"{self.fake.last_name()} {self.rng.choice(['d.o.o.', 's.p.'])}",
            "income",
            merchant=False,
            with_iban=True,
        )

        for y, m in _months_in_window(self.start, self.as_of):
            month_date = date(y, m, 1)
            prev_month = (month_date - timedelta(days=1)).replace(day=1)

            payday = _business_day_on_or_before(_clamped(y, m, 18))
            salary = _money(2460 + self.rng.uniform(-60, 90))
            self.add(
                MAIN,
                employer,
                datetime.combine(payday, time(6, 0), tzinfo=TZ),
                salary,
                "income",
                "sepa_transfer",
                f"Plača {prev_month:%m/%Y}",
            )

            rent_day = _clamped(y, m, self.rng.randint(1, 3))
            self.add(
                MAIN,
                landlord,
                _at(rent_day, self.rng, 8, 12),
                Decimal("650.00"),
                "rent",
                "sepa_transfer",
                f"Najemnina {_month_label_sl(month_date)}",
            )

            for _ in range(self.rng.randint(1, 2)):
                invoice_day = _clamped(y, m, self.rng.randint(5, 27))
                self.add(
                    SECOND,
                    client,
                    _at(invoice_day, self.rng, 9, 16),
                    _money(self.rng.uniform(280, 620)),
                    "income",
                    "sepa_transfer",
                    f"Račun {self.rng.randint(1, 99):02d}-{y}",
                )

            for name, amount, day in CARD_SUBSCRIPTIONS:
                cp = self.counterparty(
                    name.lower(), name, "subscriptions", merchant=True, with_iban=False
                )
                self.add(
                    MAIN,
                    cp,
                    _at(_clamped(y, m, day), self.rng, 2, 6),
                    amount,
                    "subscriptions",
                    "card",
                    f"{name} naročnina",
                )

            for name, amount, day in DIRECT_DEBIT_SUBSCRIPTIONS:
                cp = self.counterparty(
                    name.split()[0].lower(), name, "subscriptions", merchant=False, with_iban=True
                )
                self.add(
                    MAIN,
                    cp,
                    _at(_clamped(y, m, day), self.rng, 6, 9),
                    amount,
                    "subscriptions",
                    "direct_debit",
                    f"SEPA obremenitev {_month_label_sl(month_date)}",
                )

    # -- variable card spending ---------------------------------------------
    def card_spending(self) -> None:
        fuel = [(b, loc) for b, locs in FUEL_STATIONS for loc in locs]
        groceries = [(b, loc) for b, locs in GROCERY_STORES for loc in locs]
        restaurants = self._restaurants()

        next_fuel = self.start + timedelta(days=self.rng.randint(0, 4))
        for d in self.days():
            weekend = d.weekday() >= 5

            if d >= next_fuel:
                brand, loc = self.rng.choices(fuel, weights=[5, 3, 2, 3, 1, 1])[0]
                self._card(
                    self.pick_account(0.3), f"{brand} {loc}", "fuel", d, self.rng.uniform(42, 88)
                )
                next_fuel = d + timedelta(days=self.rng.randint(4, 8))

            for _ in range(self.poisson(1.5 if weekend else 1.8)):
                brand, loc = self.rng.choices(groceries, weights=[5, 3, 3, 4, 2, 2, 1, 3])[0]
                if brand.startswith("Pekarna"):
                    amount = self.rng.uniform(1.8, 9)
                else:
                    amount = min(self.rng.lognormvariate(2.7, 0.6), 140)
                self._card(
                    self.pick_account(0.7), f"{brand} {loc}", "groceries", d, max(amount, 2.1)
                )

            for _ in range(self.poisson(1.8 if weekend else 1.3)):
                name, kind = self.rng.choices(restaurants, weights=[w for *_, w in restaurants])[0][
                    :2
                ]
                amount = self.rng.uniform(2.2, 6.5) if kind == "cafe" else self.rng.uniform(8, 38)
                self._card(MAIN, name, "restaurants", d, amount)

            for _ in range(self.poisson(0.8 if weekend else 1.9)):
                name, city = self.rng.choices(TRANSPORT_MERCHANTS, weights=[6, 3, 1, 2])[0]
                amount = {
                    "LPP Urbana": 1.30,
                    "Bolt": self.rng.uniform(5.5, 19),
                    "Slovenske železnice": self.rng.choice([4.20, 5.80, 9.60]),
                }.get(name, self.rng.uniform(1.2, 6))
                self._card(self.pick_account(0.7), f"{name} {city}", "transport", d, amount)

    def _restaurants(self) -> list[tuple[str, str, int]]:
        names: list[tuple[str, str, int]] = [
            (f"Gostilna {self.fake.last_name()}", "restaurant", 4),  # recurring favourite
            (f"Kavarna {self.fake.last_name()}", "cafe", 6),  # daily coffee spot
            ("Pizzeria Foculus", "restaurant", 2),
            ("Hiša pod gradom", "restaurant", 1),
        ]
        names += [(f"Okrepčevalnica {self.fake.last_name()}", "restaurant", 1) for _ in range(4)]
        names += [(f"Bar {self.fake.first_name()}", "cafe", 1) for _ in range(3)]
        return names

    def _card(self, account_id: str, merchant: str, category: str, d: date, amount) -> None:
        key = f"card:{merchant.lower()}"
        cp = self.counterparty(key, merchant, category, merchant=True, with_iban=False)
        self.add(account_id, cp, _at(d, self.rng), _money(amount), category, "card", merchant)

    # -- person-to-person transfers -----------------------------------------
    def transfers(self) -> None:
        friends = [
            self.counterparty(
                f"friend_{i}", self.fake.name(), "transfers", merchant=False, with_iban=True
            )
            for i in range(4)
        ]
        purposes = ["Vračilo za kosilo", "Koncert vstopnice", "Darilo", "Izlet", "Za večerjo"]
        for d in self.days():
            if self.rng.random() < 0.22:
                friend = self.rng.choices(friends, weights=[5, 3, 2, 1])[0]
                self.add(
                    MAIN,
                    friend,
                    _at(d, self.rng, 9, 22),
                    _money(self.rng.choice([10, 15, 20, 25, 30, 40, 50, 80])),
                    "transfers",
                    "sepa_transfer",
                    self.rng.choice(purposes),
                )

    def build(self) -> Dataset:
        owner = self.fake.name()
        accounts = [
            Account(
                MAIN,
                self.iban("02010"),
                "Osebni račun",
                owner,
                Decimal("2850.00"),
                self.as_of - timedelta(days=self.rng.randint(2000, 4000)),
            ),
            Account(
                SECOND,
                self.iban("29000"),
                "Drugi račun",
                owner,
                Decimal("940.00"),
                self.as_of - timedelta(days=self.rng.randint(400, 1200)),
            ),
        ]
        self.recurring()
        self.card_spending()
        self.transfers()
        self.transactions.sort(key=lambda t: t.booked_at)
        accounts = [self._with_safe_opening_balance(a) for a in accounts]
        return Dataset(self.as_of, accounts, list(self.counterparties.values()), self.transactions)

    def _with_safe_opening_balance(self, account: Account) -> Account:
        """Raise the opening balance if needed so the account never drops below a cushion.

        Spending is random, so a fixed opening balance can occasionally dip below zero just
        before payday. Deriving it from the generated flows keeps the data deterministic.
        """
        running, lowest = Decimal(0), Decimal(0)
        for t in self.transactions:
            if t.account_id == account.id:
                running += t.amount
                lowest = min(lowest, running)
        floor = (MIN_BALANCE_CUSHION - lowest).quantize(Decimal("100"), rounding=ROUND_CEILING)
        return replace(account, opening_balance=max(account.opening_balance, floor))


def generate(seed: int = 42, as_of: date = DEFAULT_AS_OF) -> Dataset:
    """Generate a full dataset for the 90 days ending at `as_of`."""
    return _Builder(seed, as_of).build()
