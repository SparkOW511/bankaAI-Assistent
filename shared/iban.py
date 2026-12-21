"""IBAN validation (ISO 13616) and synthetic Slovenian IBAN generation.

A Slovenian IBAN is `SI56` + 15-digit BBAN:
    BBAN = 5-digit bank/branch code + 8-digit account number + 2 national check digits
The national check digits are ISO 7064 MOD 97-10 over the first 13 digits. A side effect
of that scheme is that every valid Slovenian IBAN has IBAN check digits `56`.
"""

import random
import re

# Real Slovenian bank prefixes with plausible branch codes. Generated account numbers
# are random, so these IBANs are structurally valid but not real accounts.
SI_BANK_CODES: dict[str, str] = {
    "02010": "NLB",
    "03100": "SKB",
    "04515": "OTP banka",
    "06100": "Banka Celje",
    "10100": "Intesa Sanpaolo",
    "19100": "Deželna banka Slovenije",
    "29000": "UniCredit",
    "33000": "Addiko",
    "34000": "Sparkasse",
    "61000": "Delavska hranilnica",
}

_IBAN_RE = re.compile(r"^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$")
_SI_IBAN_LENGTH = 19


def normalize_iban(value: str) -> str:
    """Strip spaces and uppercase, e.g. 'si56 0201 ...' -> 'SI560201...'."""
    return re.sub(r"\s+", "", value).upper()


def _mod97(numeric: str) -> int:
    return int(numeric) % 97


def _to_numeric(value: str) -> str:
    # A=10 ... Z=35 as per ISO 13616.
    return "".join(str(int(ch, 36)) for ch in value)


def iban_check_digits(country: str, bban: str) -> str:
    rearranged = _to_numeric(f"{bban}{country}00")
    return f"{98 - _mod97(rearranged):02d}"


def is_valid_iban(value: str) -> bool:
    iban = normalize_iban(value)
    if not _IBAN_RE.match(iban):
        return False
    if iban.startswith("SI") and len(iban) != _SI_IBAN_LENGTH:
        return False
    return _mod97(_to_numeric(iban[4:] + iban[:4])) == 1


def si_national_check_digits(first13: str) -> str:
    """ISO 7064 MOD 97-10 check digits for the 13-digit Slovenian bank account prefix."""
    if not (len(first13) == 13 and first13.isdigit()):
        raise ValueError("expected 13 digits")
    return f"{98 - _mod97(first13 + '00'):02d}"


def generate_si_iban(rng: random.Random, bank_code: str | None = None) -> str:
    code = bank_code or rng.choice(list(SI_BANK_CODES))
    if code not in SI_BANK_CODES:
        raise ValueError(f"unknown Slovenian bank code: {code}")
    first13 = code + f"{rng.randrange(10**8):08d}"
    bban = first13 + si_national_check_digits(first13)
    return f"SI{iban_check_digits('SI', bban)}{bban}"


def format_iban(value: str) -> str:
    """Human-readable grouping: 'SI56 0201 0000 1234 567'."""
    iban = normalize_iban(value)
    return " ".join(iban[i : i + 4] for i in range(0, len(iban), 4))
