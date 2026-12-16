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
    merge_csv,
    read_quarters,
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


def test_read_quarters_returns_rows_in_range(tmp_path):
    path = str(tmp_path / "q.csv")
    merge_csv(
        path,
        {
            "2026-12-15T00:00:00+02:00": 0.1,
            "2026-12-15T00:15:00+02:00": 0.2,
            "2026-12-15T00:30:00+02:00": 0.3,
            "2026-12-15T00:45:00+02:00": 0.4,
        },
    )

    rows = read_quarters(
        path,
        datetime(2026, 12, 14, 22, 15, tzinfo=ZoneInfo("UTC")),
        datetime(2026, 12, 14, 22, 45, tzinfo=ZoneInfo("UTC")),
    )

    assert rows == [["2026-12-14T22:15:00Z", 0.2], ["2026-12-14T22:30:00Z", 0.3]]


def test_read_quarters_missing_file_is_empty(tmp_path):
    start = datetime(2026, 12, 14, tzinfo=ZoneInfo("UTC"))
    assert read_quarters(str(tmp_path / "none.csv"), start, start) == []
