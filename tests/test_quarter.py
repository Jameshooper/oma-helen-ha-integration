"""Tests for 15-minute data and corrected hours."""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from helenservice.api_response import MeasurementsWithSpotPriceSeries
from homeassistant.core import HomeAssistant

from custom_components.helen_energy.const import DOMAIN
from custom_components.helen_energy.quarter import (
    async_save_quarter_data,
    fill_hours_from_quarters,
    hours_from_quarters,
)
from custom_components.helen_energy.services import async_setup_services
from custom_components.helen_energy.statistics import HelenStatisticsManager


async def test_quarter_data_is_merged(hass: HomeAssistant, tmp_path):
    hass.config.config_dir = str(tmp_path)
    client = MagicMock()
    response = client.get_measurements_with_spot_prices.return_value
    response.resolution = "quarter"
    start = "2026-12-11T00:00:00+02:00"
    response.series = [
        MeasurementsWithSpotPriceSeries(start=start, stop=start, electricity=0.1),
        MeasurementsWithSpotPriceSeries(
            start="2026-12-11T00:15:00+02:00", stop=start, electricity=None
        ),
    ]
    await async_save_quarter_data(hass, client, "ABCDEF123456", 7)
    response.series = [
        MeasurementsWithSpotPriceSeries(start=start, stop=start, electricity=0.2)
    ]
    result = await async_save_quarter_data(hass, client, "ABCDEF123456", 7)

    assert result["intervals"] == [{"start": start, "kwh": 0.2}]
    with open(result["file"], encoding="utf-8") as file:
        assert file.read().splitlines() == ["start,kwh", f"{start},0.2"]


@pytest.mark.parametrize(
    ("reading", "expected"), [(1.5, 0.5), (0.4, -0.6), (1.01, None)]
)
async def test_corrected_hour_is_adjusted(hass: HomeAssistant, reading, expected):
    first = datetime(2026, 12, 1, 10, tzinfo=ZoneInfo("UTC"))
    second = first + timedelta(hours=1)
    entry = MeasurementsWithSpotPriceSeries(
        start=second.isoformat(),
        stop=second.isoformat(),
        electricity=reading,
        electricity_spot_prices_vat=10.0,
    )
    manager = HelenStatisticsManager(
        hass, MagicMock(), "sensor.x", "entry123", "Home", fixed_unit_price=10.0
    )
    with patch(
        "custom_components.helen_energy.statistics.get_instance"
    ) as get_instance:
        totals = await manager._repair_zero_filled_hours(
            {second: entry},
            {first: 5.0, second: 6.0},
            True,
            {first: 1.0, second: 1.1},
        )
    adjust = get_instance.return_value.async_adjust_statistics
    if expected is None:
        adjust.assert_not_called()
        return
    assert totals.consumption == pytest.approx(expected)
    assert totals.cost == pytest.approx(reading * 0.1 - 0.1)
    assert totals.fixed_cost == pytest.approx(expected * 0.1)


async def test_fetch_action_returns_data(hass: HomeAssistant):
    coordinator = MagicMock()
    coordinator.async_fetch_quarter_data = AsyncMock(return_value={"intervals": []})
    hass.data[DOMAIN] = {"abc": {"coordinator": coordinator}}
    await async_setup_services(hass)

    result = await hass.services.async_call(
        DOMAIN, "fetch_quarter_data", {}, blocking=True, return_response=True
    )

    assert result == {"contracts": {"abc": {"intervals": []}}}
    coordinator.async_fetch_quarter_data.assert_awaited_once_with(7)


def _quarter(start: str, kwh, price=10.0):
    return MeasurementsWithSpotPriceSeries(
        start=start, stop=start, electricity=kwh, electricity_spot_prices_vat=price
    )


def _hour_of_quarters(hour: str, values, prices=(10.0, 10.0, 10.0, 10.0)):
    """Four quarters starting at hour (local, +02:00)."""
    return [
        _quarter(f"{hour}:{minute:02d}:00+02:00", kwh, price)
        for minute, kwh, price in zip((0, 15, 30, 45), values, prices, strict=True)
    ]


UTC = ZoneInfo("UTC")


def test_complete_hour_is_summed_with_weighted_price():
    series = _hour_of_quarters(
        "2026-12-15T02", (0.061, 0.068, 0.215, 0.059), (13.0, 12.0, 9.0, 8.0)
    )
    hours = hours_from_quarters(series)

    hour = datetime(2026, 12, 15, 0, tzinfo=UTC)
    assert list(hours) == [hour]
    entry = hours[hour]
    assert entry.electricity == pytest.approx(0.403)
    cost = 0.061 * 13 + 0.068 * 12 + 0.215 * 9 + 0.059 * 8
    assert entry.electricity * entry.electricity_spot_prices_vat == pytest.approx(cost)
    assert datetime.fromisoformat(entry.start) == hour


def test_partial_hours_are_skipped():
    missing_one = _hour_of_quarters("2026-12-15T02", (0.1, 0.1, 0.1, 0.1))[:3]
    pending = _hour_of_quarters("2026-12-15T03", (0.1, 0.1, None, 0.1))
    assert hours_from_quarters(missing_one + pending) == {}


def test_unpriced_quarter_leaves_price_out():
    series = _hour_of_quarters(
        "2026-12-15T02", (0.1, 0.1, 0.1, 0.1), (10.0, None, 10.0, 10.0)
    )
    entry = next(iter(hours_from_quarters(series).values()))
    assert entry.electricity == pytest.approx(0.4)
    assert entry.electricity_spot_prices_vat is None


def test_zero_consumption_hour_uses_plain_average_price():
    series = _hour_of_quarters(
        "2026-12-15T02", (0.0, 0.0, 0.0, 0.0), (8.0, 10.0, 12.0, 14.0)
    )
    entry = next(iter(hours_from_quarters(series).values()))
    assert entry.electricity == 0.0
    assert entry.electricity_spot_prices_vat == pytest.approx(11.0)


def test_quarters_fill_only_hours_without_hourly_consumption():
    hourly = [
        # Helen's hourly value wins where it exists.
        _quarter("2026-12-15T00:00:00+02:00", 0.5, 18.0),
        # Priced but not yet measured: pending in the hourly series.
        MeasurementsWithSpotPriceSeries(
            start="2026-12-15T01:00:00+02:00",
            stop="2026-12-15T01:00:00+02:00",
            electricity_spot_prices_vat=14.0,
        ),
        # Pending with no quarters either: stays pending.
        MeasurementsWithSpotPriceSeries(
            start="2026-12-15T03:00:00+02:00",
            stop="2026-12-15T03:00:00+02:00",
            electricity_spot_prices_vat=12.0,
        ),
    ]
    quarters = (
        _hour_of_quarters("2026-12-15T00", (0.1, 0.1, 0.1, 0.1))
        + _hour_of_quarters(
            "2026-12-15T01", (0.084, 0.067, 0.065, 0.05), (16.0, None, 13.0, 12.0)
        )
        # Not in the hourly series at all.
        + _hour_of_quarters("2026-12-15T02", (0.061, 0.068, 0.215, 0.059))
    )

    merged = fill_hours_from_quarters(hourly, quarters)
    by_hour = {datetime.fromisoformat(e.start).astimezone(UTC): e for e in merged}

    assert [h.hour for h in by_hour] == [22, 23, 0, 1]
    assert by_hour[datetime(2026, 12, 14, 22, tzinfo=UTC)].electricity == 0.5
    filled = by_hour[datetime(2026, 12, 14, 23, tzinfo=UTC)]
    assert filled.electricity == pytest.approx(0.266)
    # One quarter unpriced, so the hourly price is used.
    assert filled.electricity_spot_prices_vat == 14.0
    added = by_hour[datetime(2026, 12, 15, 0, tzinfo=UTC)]
    assert added.electricity == pytest.approx(0.403)
    assert by_hour[datetime(2026, 12, 15, 1, tzinfo=UTC)].electricity is None


async def test_import_uses_quarters_for_newest_hours(hass: HomeAssistant):
    manager = HelenStatisticsManager(hass, MagicMock(), "sensor.x", "entry123", "Home")
    pending = MeasurementsWithSpotPriceSeries(
        start="2026-12-15T02:00:00+02:00",
        stop="2026-12-15T02:00:00+02:00",
        electricity_spot_prices_vat=10.0,
    )
    quarters = _hour_of_quarters("2026-12-15T02", (0.061, 0.068, 0.215, 0.059))
    with (
        patch.object(
            manager, "_fetch_interval_data", AsyncMock(return_value=[pending])
        ),
        patch.object(manager, "_write_statistics_chain", AsyncMock()) as write,
    ):
        await manager.import_recent_statistics(quarters)

    (series,), _ = write.call_args
    assert len(series) == 1
    assert series[0].electricity == pytest.approx(0.403)


async def test_import_without_quarters_is_unchanged(hass: HomeAssistant):
    manager = HelenStatisticsManager(hass, MagicMock(), "sensor.x", "entry123", "Home")
    hourly = [_quarter("2026-12-15T02:00:00+02:00", 0.4)]
    with (
        patch.object(manager, "_fetch_interval_data", AsyncMock(return_value=hourly)),
        patch.object(manager, "_write_statistics_chain", AsyncMock()) as write,
    ):
        await manager.import_recent_statistics()

    write.assert_awaited_once_with(hourly)


async def test_filled_hour_writes_to_chain_then_helen_value_repairs_it(
    hass: HomeAssistant,
):
    """End to end: a quarter-filled hour lands in the chain, and Helen's later
    hourly value for it is a correction, not a second write."""
    manager = HelenStatisticsManager(hass, MagicMock(), "sensor.x", "entry123", "Home")
    previous = datetime(2026, 12, 14, 23, tzinfo=UTC)
    hour = previous + timedelta(hours=1)
    pending = MeasurementsWithSpotPriceSeries(
        start=hour.isoformat(), stop=hour.isoformat(), electricity_spot_prices_vat=10.0
    )
    quarters = _hour_of_quarters("2026-12-15T02", (0.1, 0.1, 0.1, 0.1))
    with (
        patch.object(
            manager, "_fetch_interval_data", AsyncMock(return_value=[pending])
        ),
        patch.object(
            manager,
            "_get_existing_statistics_in_window",
            AsyncMock(return_value={previous: 100.0}),
        ),
        patch(
            "custom_components.helen_energy.statistics.async_add_external_statistics"
        ) as add,
        patch("custom_components.helen_energy.statistics.get_instance"),
    ):
        await manager.import_recent_statistics(quarters)

    consumption = add.call_args_list[0].args[2]
    assert [s["start"] for s in consumption] == [hour]
    assert consumption[0]["sum"] == pytest.approx(100.4)

    # Later Helen's hourly value arrives, slightly different.
    helen = MeasurementsWithSpotPriceSeries(
        start=hour.isoformat(),
        stop=hour.isoformat(),
        electricity=0.42,
        electricity_spot_prices_vat=10.0,
    )
    with (
        patch.object(manager, "_fetch_interval_data", AsyncMock(return_value=[helen])),
        patch.object(
            manager,
            "_get_existing_statistics_in_window",
            AsyncMock(return_value={previous: 100.0, hour: 100.4}),
        ),
        patch(
            "custom_components.helen_energy.statistics.async_add_external_statistics"
        ) as add,
        patch("custom_components.helen_energy.statistics.get_instance") as instance,
    ):
        await manager.import_recent_statistics(quarters)

    add.assert_not_called()
    adjust = instance.return_value.async_adjust_statistics
    kwh_call = adjust.call_args_list[0].args
    assert kwh_call[1] == hour
    assert kwh_call[2] == pytest.approx(0.02)
