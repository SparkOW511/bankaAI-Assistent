"""Fuel price forecasting behind a small, swappable interface.

To plug in a real model, implement `FuelPriceForecaster` and point the `FUEL_FORECASTER`
setting at it (``"my_package.module:MyForecaster"``). The class is constructed with no
arguments; read your own configuration inside it.
"""

import importlib
import json
from datetime import date
from decimal import Decimal
from importlib.resources import files
from typing import Protocol, runtime_checkable

from mcp_server.models import FuelPriceForecast, FuelPricePoint
from shared.errors import ValidationError

MAX_HORIZON_DAYS = 30


@runtime_checkable
class FuelPriceForecaster(Protocol):
    name: str

    def forecast(self, days: int) -> FuelPriceForecast:
        """Return the latest known prices and, if available, a forecast `days` ahead."""
        ...


class SampleDataForecaster:
    """Placeholder: returns the latest prices from bundled sample data, no forecast yet."""

    name = "sample-data-stub"

    def __init__(self) -> None:
        raw = json.loads(files("mcp_server.fuel").joinpath("sample_prices.json").read_text())
        self._source = raw["source"]
        self._points = [
            FuelPricePoint(
                fuel_type=o["fuel_type"],
                price_eur_per_litre=Decimal(o["price"]),
                date=date.fromisoformat(o["date"]),
            )
            for o in raw["observations"]
        ]

    def latest(self) -> list[FuelPricePoint]:
        newest: dict[str, FuelPricePoint] = {}
        for p in self._points:
            if p.fuel_type not in newest or p.date > newest[p.fuel_type].date:
                newest[p.fuel_type] = p
        return sorted(newest.values(), key=lambda p: p.fuel_type)

    def forecast(self, days: int) -> FuelPriceForecast:
        return FuelPriceForecast(
            horizon_days=days,
            latest=self.latest(),
            forecast=None,
            model=self.name,
            note=f"Forecast model in development; returning latest data only. {self._source}",
        )


def validate_horizon(days: int) -> int:
    if not 1 <= days <= MAX_HORIZON_DAYS:
        raise ValidationError(f"days must be between 1 and {MAX_HORIZON_DAYS}")
    return days


def load_forecaster(dotted_path: str) -> FuelPriceForecaster:
    module_name, _, class_name = dotted_path.partition(":")
    if not class_name:
        raise ValueError("FUEL_FORECASTER must look like 'package.module:ClassName'")
    forecaster = getattr(importlib.import_module(module_name), class_name)()
    if not isinstance(forecaster, FuelPriceForecaster):
        raise TypeError(f"{dotted_path} does not implement FuelPriceForecaster")
    return forecaster
