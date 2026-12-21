from datetime import date
from decimal import Decimal

import httpx
import pytest

from mcp_server.tools.fx import EcbRateProvider, parse_ecb_xml
from shared.errors import BankError, ValidationError

URL = "https://ecb.test/eurofxref-daily.xml"
ECB_XML = b"""<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01"
                 xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
  <gesmes:subject>Reference rates</gesmes:subject>
  <Cube>
    <Cube time="2026-12-18">
      <Cube currency="USD" rate="1.0704"/>
      <Cube currency="CHF" rate="0.9312"/>
      <Cube currency="GBP" rate="0.8421"/>
    </Cube>
  </Cube>
</gesmes:Envelope>"""


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def make_provider(handler, clock=None, ttl=3600):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return EcbRateProvider(client, URL, ttl, clock or FakeClock())


def test_parse_ecb_xml():
    rate_date, rates = parse_ecb_xml(ECB_XML)
    assert rate_date == date(2026, 12, 18)
    assert rates == {"USD": Decimal("1.0704"), "CHF": Decimal("0.9312"), "GBP": Decimal("0.8421")}


def test_parse_rejects_xml_entity_attacks():
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>'
    with pytest.raises(Exception):  # noqa: B017 - defusedxml raises its own error types
        parse_ecb_xml(bomb)


@pytest.mark.anyio
async def test_rate_lookup_and_caching():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, content=ECB_XML)

    clock = FakeClock()
    fx = make_provider(handler, clock, ttl=60)
    usd = await fx.get_rate("usd")
    assert (usd.currency, usd.rate, usd.stale) == ("USD", Decimal("1.0704"), False)
    await fx.get_rate("CHF")
    assert len(calls) == 1, "second lookup must be served from cache"

    clock.now = 61
    await fx.get_rate("GBP")
    assert len(calls) == 2, "expired cache must refresh"


@pytest.mark.anyio
async def test_eur_is_one():
    fx = make_provider(lambda r: httpx.Response(200, content=ECB_XML))
    assert (await fx.get_rate("EUR")).rate == Decimal(1)


@pytest.mark.anyio
async def test_unknown_and_malformed_currency():
    fx = make_provider(lambda r: httpx.Response(200, content=ECB_XML))
    with pytest.raises(ValidationError, match="no reference rate for XYZ"):
        await fx.get_rate("XYZ")
    with pytest.raises(ValidationError):
        await fx.get_rate("dollars")


@pytest.mark.anyio
async def test_stale_cache_used_when_ecb_down():
    state = {"up": True}

    def handler(request):
        if state["up"]:
            return httpx.Response(200, content=ECB_XML)
        return httpx.Response(503)

    clock = FakeClock()
    fx = make_provider(handler, clock, ttl=60)
    await fx.get_rate("USD")
    state["up"], clock.now = False, 120
    rate = await fx.get_rate("USD")
    assert rate.stale is True and rate.rate == Decimal("1.0704")


@pytest.mark.anyio
async def test_error_when_ecb_down_and_no_cache():
    fx = make_provider(lambda r: httpx.Response(500))
    with pytest.raises(BankError, match="temporarily unavailable"):
        await fx.get_rate("USD")
