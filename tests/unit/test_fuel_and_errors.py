import pytest
from mcp.server.fastmcp.exceptions import ToolError

from mcp_server.fuel import (
    FuelPriceForecaster,
    SampleDataForecaster,
    load_forecaster,
    validate_horizon,
)
from mcp_server.server import _tool_errors
from shared.errors import PaymentRefusedError, ValidationError


def test_stub_returns_latest_prices_and_note():
    result = SampleDataForecaster().forecast(7)
    assert result.forecast is None
    assert "forecast model in development" in result.note.lower()
    assert {p.fuel_type for p in result.latest} == {"petrol_95", "diesel"}
    assert all(str(p.date) == "2026-12-08" for p in result.latest)


def test_default_forecaster_loads_and_satisfies_protocol():
    forecaster = load_forecaster("mcp_server.fuel:SampleDataForecaster")
    assert isinstance(forecaster, FuelPriceForecaster)


@pytest.mark.parametrize("path", ["mcp_server.fuel", "builtins:dict"])
def test_invalid_forecaster_paths(path):
    with pytest.raises((ValueError, TypeError)):
        load_forecaster(path)


@pytest.mark.parametrize("days", [0, 31])
def test_horizon_bounds(days):
    with pytest.raises(ValidationError):
        validate_horizon(days)


def test_domain_errors_are_passed_through():
    with pytest.raises(ToolError, match="not approved"), _tool_errors("t"):
        raise PaymentRefusedError("not approved")


def test_internal_errors_are_hidden():
    with pytest.raises(ToolError) as exc_info, _tool_errors("t"):
        raise RuntimeError("connection to 10.0.0.5 failed: password authentication failed")
    assert "10.0.0.5" not in str(exc_info.value)
    assert "internal error" in str(exc_info.value)
