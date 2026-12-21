"""EUR reference exchange rates from the European Central Bank, with an in-process cache.

The ECB publishes one XML document with all ~30 reference rates once per working day
(around 16:00 CET), so a single cached fetch serves every currency.
"""

import asyncio
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import httpx
from defusedxml import ElementTree

from mcp_server.models import ExchangeRate
from shared.errors import BankError, ValidationError

log = logging.getLogger(__name__)

SOURCE = "European Central Bank euro foreign exchange reference rates"


@dataclass(frozen=True)
class _RateTable:
    rate_date: date
    rates: dict[str, Decimal]
    fetched_at: float


def parse_ecb_xml(payload: bytes | str) -> tuple[date, dict[str, Decimal]]:
    root = ElementTree.fromstring(payload)
    for el in root.iter():
        if el.tag.endswith("Cube") and "time" in el.attrib:
            rates = {
                child.attrib["currency"]: Decimal(child.attrib["rate"])
                for child in el
                if "currency" in child.attrib
            }
            if rates:
                return date.fromisoformat(el.attrib["time"]), rates
    raise ValueError("no rates found in ECB response")


class EcbRateProvider:
    def __init__(
        self,
        client: httpx.AsyncClient,
        url: str,
        ttl_seconds: int = 3600,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self._url = url
        self._ttl = ttl_seconds
        self._clock = clock
        self._table: _RateTable | None = None
        self._lock = asyncio.Lock()

    async def _refresh(self) -> _RateTable:
        response = await self._client.get(self._url, timeout=10.0)
        response.raise_for_status()
        rate_date, rates = parse_ecb_xml(response.content)
        return _RateTable(rate_date, rates, self._clock())

    async def get_rate(self, currency: str) -> ExchangeRate:
        code = currency.strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", code):
            raise ValidationError("currency must be a 3-letter ISO 4217 code, e.g. USD")

        stale = False
        async with self._lock:
            fresh = self._table and self._clock() - self._table.fetched_at < self._ttl
            if not fresh:
                try:
                    self._table = await self._refresh()
                except (httpx.HTTPError, ValueError) as exc:
                    log.warning("ECB rate refresh failed: %s", exc)
                    if self._table is None:
                        raise BankError(
                            "exchange rates are temporarily unavailable (ECB unreachable)"
                        ) from None
                    stale = True
            table = self._table

        if code == "EUR":
            rate = Decimal(1)
        elif code in table.rates:
            rate = table.rates[code]
        else:
            supported = ", ".join(sorted(table.rates))
            raise ValidationError(
                f"ECB publishes no reference rate for {code}. Supported: {supported}"
            )
        return ExchangeRate(
            currency=code, rate=rate, rate_date=table.rate_date, source=SOURCE, stale=stale
        )
