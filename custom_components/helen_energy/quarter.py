"""Keep a copy of Helen's 15-minute consumption data.

Home Assistant's long-term statistics only hold hourly values, so the finer
readings are saved to a CSV file in the config directory instead. Complete
hours of quarters are also summed into hourly entries, because Helen
publishes quarters before the matching hourly values.
"""

from __future__ import annotations

import csv
import logging
import os
from datetime import UTC, date, datetime, timedelta

from helenservice import RESOLUTION_QUARTER, HelenApiClient
from helenservice.api_response import (
    MeasurementsWithSpotPriceResponse,
    MeasurementsWithSpotPriceSeries,
)
from homeassistant.core import HomeAssistant

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


def csv_path(hass: HomeAssistant, config_entry_id: str) -> str:
    """CSV file for one config entry, suffixed like its statistic ids."""
    suffix = config_entry_id.replace("-", "").lower()[:8]
    return hass.config.path(f"{DOMAIN}_quarter_{suffix}.csv")


def merge_csv(path: str, rows: dict[str, float]) -> int:
    """Merge rows into the CSV, newer values replacing older ones."""
    stored: dict[str, str | float] = {}
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as file:
            stored = {row["start"]: row["kwh"] for row in csv.DictReader(file)}
    stored.update(rows)
    temporary = f"{path}.tmp"
    with open(temporary, "w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["start", "kwh"])
        writer.writerows(
            sorted(stored.items(), key=lambda item: datetime.fromisoformat(item[0]))
        )
    os.replace(temporary, path)
    return len(stored)


async def async_fetch_quarter_response(
    hass: HomeAssistant, api_client: HelenApiClient, days: int
) -> MeasurementsWithSpotPriceResponse:
    """Fetch the last ``days`` days of 15-minute data.

    The client must already be logged in.
    """
    end = date.today()
    return await hass.async_add_executor_job(
        api_client.get_measurements_with_spot_prices,
        end - timedelta(days=days),
        end,
        RESOLUTION_QUARTER,
    )


async def async_store_quarter_response(
    hass: HomeAssistant,
    config_entry_id: str,
    response: MeasurementsWithSpotPriceResponse,
) -> dict:
    """Add a fetched response to the CSV file and summarise it."""
    rows = {
        entry.start: entry.electricity
        for entry in response.series
        if entry.electricity is not None
    }
    path = csv_path(hass, config_entry_id)
    if rows:
        await hass.async_add_executor_job(merge_csv, path, rows)
    _LOGGER.debug("Saved %d intervals to %s", len(rows), path)
    return {
        "file": path,
        "resolution": response.resolution,
        "intervals": [
            {"start": start, "kwh": rows[start]}
            for start in sorted(rows, key=datetime.fromisoformat)
        ],
    }


async def async_save_quarter_data(
    hass: HomeAssistant,
    api_client: HelenApiClient,
    config_entry_id: str,
    days: int,
) -> dict:
    """Fetch recent 15-minute consumption and add it to the CSV file.

    The client must already be logged in.
    """
    response = await async_fetch_quarter_response(hass, api_client, days)
    return await async_store_quarter_response(hass, config_entry_id, response)


def hours_from_quarters(
    series: list[MeasurementsWithSpotPriceSeries],
) -> dict[datetime, MeasurementsWithSpotPriceSeries]:
    """Sum complete hours of quarters into hourly entries, keyed by UTC hour.

    An hour counts only when all four of its quarters have consumption, so a
    partly delivered hour is never written as if it were whole. The spot
    price is the consumption-weighted average of the quarter prices, which
    makes consumption times price equal the sum of the quarters' costs. It is
    left out (None) unless every quarter is priced.
    """
    quarters: dict[datetime, dict[datetime, MeasurementsWithSpotPriceSeries]] = {}
    for entry in series:
        start = datetime.fromisoformat(entry.start).astimezone(UTC)
        hour = start.replace(minute=0, second=0, microsecond=0)
        quarters.setdefault(hour, {})[start] = entry

    hours: dict[datetime, MeasurementsWithSpotPriceSeries] = {}
    for hour, entries in quarters.items():
        if len(entries) != 4 or any(e.electricity is None for e in entries.values()):
            continue
        kwh = sum(e.electricity for e in entries.values())
        prices = [e.electricity_spot_prices_vat for e in entries.values()]
        price = None
        if all(p is not None for p in prices):
            price = (
                sum(
                    e.electricity * e.electricity_spot_prices_vat
                    for e in entries.values()
                )
                / kwh
                if kwh
                else sum(prices) / len(prices)
            )
        hours[hour] = MeasurementsWithSpotPriceSeries(
            start=hour.isoformat(),
            stop=(hour + timedelta(hours=1)).isoformat(),
            electricity=round(kwh, 6),
            electricity_spot_prices_vat=price,
        )
    return hours


def fill_hours_from_quarters(
    hourly: list[MeasurementsWithSpotPriceSeries],
    quarter_series: list[MeasurementsWithSpotPriceSeries],
) -> list[MeasurementsWithSpotPriceSeries]:
    """Fill hours that have no hourly consumption yet from complete quarters.

    Helen's own hourly values always win; quarters only stand in until they
    land. When they do, the repair pass corrects any difference.
    """
    by_hour: dict[datetime, MeasurementsWithSpotPriceSeries] = {}
    for entry in hourly:
        hour = datetime.fromisoformat(entry.start).astimezone(UTC)
        by_hour[hour.replace(minute=0, second=0, microsecond=0)] = entry

    filled = 0
    for hour, entry in hours_from_quarters(quarter_series).items():
        existing = by_hour.get(hour)
        if existing is not None and existing.electricity is not None:
            continue
        if (
            existing is not None
            and entry.electricity_spot_prices_vat is None
            and existing.electricity_spot_prices_vat is not None
        ):
            entry.electricity_spot_prices_vat = existing.electricity_spot_prices_vat
        by_hour[hour] = entry
        filled += 1

    if filled:
        _LOGGER.debug("Filled %d hour(s) from 15-minute data", filled)
    return [by_hour[hour] for hour in sorted(by_hour)]
