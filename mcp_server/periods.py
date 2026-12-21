"""Parse human-friendly reporting periods into inclusive date ranges."""

import re
from datetime import date, timedelta

from shared.errors import ValidationError

PERIOD_HELP = (
    "one of: 'this_month', 'last_month', 'last_N_days' (N = 1..366), 'YYYY-MM', 'YYYY', "
    "or an explicit range 'YYYY-MM-DD..YYYY-MM-DD'"
)
MAX_SPAN_DAYS = 366


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    first = date(year, month, 1)
    next_first = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
    return first, next_first - timedelta(days=1)


def parse_period(period: str, today: date) -> tuple[date, date]:
    p = period.strip().lower()
    try:
        if p == "this_month":
            return date(today.year, today.month, 1), today
        if p == "last_month":
            last_of_prev = date(today.year, today.month, 1) - timedelta(days=1)
            return _month_bounds(last_of_prev.year, last_of_prev.month)
        if m := re.fullmatch(r"last_(\d{1,3})_days", p):
            n = int(m.group(1))
            if not 1 <= n <= MAX_SPAN_DAYS:
                raise ValidationError(f"last_N_days supports N between 1 and {MAX_SPAN_DAYS}")
            return today - timedelta(days=n - 1), today
        if m := re.fullmatch(r"(\d{4})-(\d{2})", p):
            return _month_bounds(int(m.group(1)), int(m.group(2)))
        if re.fullmatch(r"\d{4}", p):
            return date(int(p), 1, 1), date(int(p), 12, 31)
        if m := re.fullmatch(r"(\d{4}-\d{2}-\d{2})\.\.(\d{4}-\d{2}-\d{2})", p):
            return validate_range(date.fromisoformat(m.group(1)), date.fromisoformat(m.group(2)))
    except ValueError as exc:  # invalid calendar values such as 2026-13
        raise ValidationError(f"invalid period {period!r}: {exc}") from None
    raise ValidationError(f"unsupported period {period!r}; use {PERIOD_HELP}")


def validate_range(date_from: date, date_to: date) -> tuple[date, date]:
    if date_from > date_to:
        raise ValidationError("date_from must be on or before date_to")
    if (date_to - date_from).days + 1 > MAX_SPAN_DAYS:
        raise ValidationError(f"date range may span at most {MAX_SPAN_DAYS} days")
    return date_from, date_to
