import random

import pytest

from shared.iban import (
    SI_BANK_CODES,
    format_iban,
    generate_si_iban,
    is_valid_iban,
    normalize_iban,
    si_national_check_digits,
)


@pytest.mark.parametrize(
    "iban",
    [
        "SI56 2633 0001 2039 086",  # Example SI IBAN from the official IBAN registry
        "DE89370400440532013000",
        "GB82WEST12345698765432",
    ],
)
def test_known_valid_ibans(iban):
    assert is_valid_iban(iban)


@pytest.mark.parametrize(
    "iban",
    [
        "SI56263300012039087",  # wrong check digit
        "SI5626330001203908",  # too short for SI
        "SI57263300012039086",  # wrong IBAN check digits
        "not an iban",
        "",
    ],
)
def test_invalid_ibans(iban):
    assert not is_valid_iban(iban)


def test_generated_si_ibans_are_valid_and_start_with_si56():
    rng = random.Random(0)
    for _ in range(500):
        iban = generate_si_iban(rng)
        assert is_valid_iban(iban), iban
        assert iban.startswith("SI56")
        assert len(iban) == 19
        assert iban[4:9] in SI_BANK_CODES


def test_national_check_digits_are_consistent():
    # The 15-digit BBAN must itself satisfy MOD 97-10 (remainder 1).
    rng = random.Random(1)
    for _ in range(100):
        first13 = rng.choice(list(SI_BANK_CODES)) + f"{rng.randrange(10**8):08d}"
        assert int(first13 + si_national_check_digits(first13)) % 97 == 1


def test_generation_is_deterministic():
    assert generate_si_iban(random.Random(5)) == generate_si_iban(random.Random(5))


def test_unknown_bank_code_rejected():
    with pytest.raises(ValueError):
        generate_si_iban(random.Random(0), bank_code="99999")


def test_normalize_and_format_roundtrip():
    raw = "si56 2633 0001 2039 086"
    assert normalize_iban(raw) == "SI56263300012039086"
    assert format_iban(raw) == "SI56 2633 0001 2039 086"
