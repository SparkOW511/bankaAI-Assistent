from collections import Counter
from datetime import date, timedelta
from decimal import Decimal

import pytest

from data.generator import DEFAULT_AS_OF, MAIN, SECOND, WINDOW_DAYS, generate
from shared.iban import is_valid_iban

AS_OF = DEFAULT_AS_OF
CATEGORIES = {
    "fuel",
    "groceries",
    "rent",
    "subscriptions",
    "restaurants",
    "transport",
    "income",
    "transfers",
}


@pytest.fixture(scope="module")
def ds():
    return generate(seed=42, as_of=AS_OF)


def test_deterministic_for_same_seed_and_date(ds):
    again = generate(seed=42, as_of=AS_OF)
    assert again.transactions == ds.transactions
    assert again.counterparties == ds.counterparties
    assert again.accounts == ds.accounts


def test_different_seed_gives_different_data(ds):
    assert generate(seed=43, as_of=AS_OF).transactions != ds.transactions


@pytest.mark.parametrize("seed", [1, 7, 42, 99, 2024])
def test_volume_is_around_500(seed):
    assert 430 <= len(generate(seed=seed, as_of=AS_OF).transactions) <= 570


def test_two_accounts_with_valid_si_ibans(ds):
    assert [a.id for a in ds.accounts] == [MAIN, SECOND]
    for a in ds.accounts:
        assert is_valid_iban(a.iban) and a.iban.startswith("SI56")
    assert len({a.owner_name for a in ds.accounts}) == 1


def test_transactions_within_90_day_window(ds):
    start = AS_OF - timedelta(days=WINDOW_DAYS - 1)
    assert all(start <= t.booked_at.date() <= AS_OF for t in ds.transactions)
    assert all(t.booked_at.tzinfo is not None for t in ds.transactions)


def test_all_categories_present_and_valid(ds):
    assert {t.category for t in ds.transactions} == CATEGORIES


def test_amount_sign_matches_category(ds):
    for t in ds.transactions:
        assert t.amount != 0
        assert (t.amount > 0) == (t.category == "income"), t
        assert t.amount == t.amount.quantize(Decimal("0.01"))


def test_counterparty_ibans_valid_and_unique(ds):
    ibans = [cp.iban for cp in ds.counterparties if cp.iban]
    assert len(ibans) == len(set(ibans))
    assert all(is_valid_iban(i) for i in ibans)
    account_ibans = {a.iban for a in ds.accounts}
    assert account_ibans.isdisjoint(ibans)


def test_card_merchants_have_no_iban_and_sepa_payees_do(ds):
    cps = {cp.key: cp for cp in ds.counterparties}
    for t in ds.transactions:
        cp = cps[t.counterparty_key]
        if t.channel == "card":
            assert cp.iban is None
        else:
            assert cp.iban is not None


def test_monthly_recurring_payees(ds):
    per_key = Counter(t.counterparty_key for t in ds.transactions)
    # Window 2026-09-22..2026-12-20 covers rent and salary in Oct, Nov, Dec.
    assert per_key["landlord"] == 3
    assert per_key["employer"] == 3
    assert per_key["netflix"] == 3
    assert all(
        t.amount == Decimal("-650.00") for t in ds.transactions if t.counterparty_key == "landlord"
    )
    # Several payees recur often enough to be found by name later.
    assert sum(1 for n in per_key.values() if n >= 5) >= 10


def test_balances_never_go_negative(ds):
    for a in ds.accounts:
        balance = a.opening_balance
        for t in ds.transactions:
            if t.account_id == a.id:
                balance += t.amount
                assert balance >= 0, (a.id, t)


@pytest.mark.parametrize("seed", range(0, 200, 7))
def test_balances_non_negative_across_seeds(seed):
    for d in (generate(seed=seed), generate(seed=seed, as_of=date(2026, 6, 30))):
        for a in d.accounts:
            balance = a.opening_balance
            for t in (t for t in d.transactions if t.account_id == a.id):
                balance += t.amount
                assert balance >= 0, (seed, a.id, t)
