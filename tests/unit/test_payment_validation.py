from decimal import Decimal

import pytest

from shared.errors import PaymentRefusedError, ValidationError
from shared.payments import validate_amount, validate_iban, validate_payment, validate_purpose

LIMIT = Decimal("5000.00")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(10, "10.00"), ("12.5", "12.50"), (Decimal("0.01"), "0.01"), (99.99, "99.99")],
)
def test_valid_amounts(raw, expected):
    assert validate_amount(raw, LIMIT) == Decimal(expected)


@pytest.mark.parametrize("raw", [0, -5, "abc", "NaN", "Infinity", "1.234"])
def test_invalid_amounts(raw):
    with pytest.raises(ValidationError):
        validate_amount(raw, LIMIT)


def test_amount_over_limit_is_refused():
    with pytest.raises(PaymentRefusedError, match="limit"):
        validate_amount("5000.01", LIMIT)
    assert validate_amount("5000.00", LIMIT) == LIMIT


def test_iban_normalized_and_checked():
    assert validate_iban("si56 2633 0001 2039 086") == "SI56263300012039086"
    with pytest.raises(ValidationError):
        validate_iban("SI56263300012039087")


def test_purpose_rules():
    assert validate_purpose("  Najemnina   januar ") == "Najemnina januar"
    for bad in ["", "   ", "x" * 141, "pay\x00me"]:
        with pytest.raises(ValidationError):
            validate_purpose(bad)


def test_validate_payment_combines_rules():
    fields = validate_payment("SI56263300012039086", "20", "Darilo", LIMIT)
    assert fields.amount == Decimal("20.00") and fields.purpose == "Darilo"
