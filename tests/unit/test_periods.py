from datetime import date

import pytest

from mcp_server.periods import parse_period, validate_range
from shared.errors import ValidationError

TODAY = date(2026, 12, 20)


@pytest.mark.parametrize(
    ("period", "expected"),
    [
        ("this_month", (date(2026, 12, 1), TODAY)),
        ("last_month", (date(2026, 11, 1), date(2026, 11, 30))),
        ("last_30_days", (date(2026, 11, 21), TODAY)),
        ("last_1_days", (TODAY, TODAY)),
        ("2026-02", (date(2026, 2, 1), date(2026, 2, 28))),
        ("2026-12", (date(2026, 12, 1), date(2026, 12, 31))),
        ("2026", (date(2026, 1, 1), date(2026, 12, 31))),
        ("2026-10-01..2026-10-15", (date(2026, 10, 1), date(2026, 10, 15))),
        ("  LAST_MONTH ", (date(2026, 11, 1), date(2026, 11, 30))),
    ],
)
def test_parse_period(period, expected):
    assert parse_period(period, TODAY) == expected


def test_last_month_in_january_wraps_year():
    assert parse_period("last_month", date(2027, 1, 5)) == (date(2026, 12, 1), date(2026, 12, 31))


@pytest.mark.parametrize(
    "period", ["yesterday", "2026-13", "last_0_days", "last_400_days", "2026-12-10..2026-12-01", ""]
)
def test_invalid_periods(period):
    with pytest.raises(ValidationError):
        parse_period(period, TODAY)


def test_range_limits():
    with pytest.raises(ValidationError):
        validate_range(date(2025, 1, 1), date(2026, 12, 31))
    assert validate_range(TODAY, TODAY) == (TODAY, TODAY)
