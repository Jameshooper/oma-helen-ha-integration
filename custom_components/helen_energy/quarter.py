"""Keep a copy of Helen's 15-minute consumption data.

Home Assistant's long-term statistics only hold hourly values, so the finer
readings are saved to a CSV file in the config directory instead.
"""

from __future__ import annotations

import csv
import logging
import os
from datetime import UTC, date, datetime, timedelta

from helenservice import RESOLUTION_QUARTER, HelenApiClient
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


def read_quarters(path: str, start: datetime, end: datetime) -> list[list]:
    """Read the saved 15-minute rows with start <= row start < end.

    Rows come back sorted as [start as UTC ISO text, kWh]; a missing file gives [].
    """
    if not os.path.exists(path):
        return []
    rows: list[tuple[datetime, float]] = []
    with open(path, newline="", encoding="utf-8") as file:
        for row in csv.DictReader(file):
            moment = datetime.fromisoformat(row["start"])
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            if start <= moment < end:
                rows.append((moment.astimezone(UTC), float(row["kwh"])))
    rows.sort()
    return [[moment.strftime("%Y-%m-%dT%H:%M:%SZ"), kwh] for moment, kwh in rows]


async def async_save_quarter_data(
    hass: HomeAssistant,
    api_client: HelenApiClient,
    config_entry_id: str,
    days: int,
) -> dict:
    """Fetch recent 15-minute consumption and add it to the CSV file.

    The client must already be logged in.
    """
    end = date.today()
    response = await hass.async_add_executor_job(
        api_client.get_measurements_with_spot_prices,
        end - timedelta(days=days),
        end,
        RESOLUTION_QUARTER,
    )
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
