"""Read-only WebSocket command that serves the saved 15-minute consumption."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.util import dt as dt_util

from .const import DOMAIN, WS_INTERVALS_MAX_DAYS
from .quarter import csv_path, read_quarters

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


@websocket_api.websocket_command(
    {
        vol.Required("type"): "helen_energy/intervals",
        vol.Required("start"): str,
        vol.Required("end"): str,
        vol.Optional("entry_id"): str,
    }
)
@websocket_api.async_response
async def ws_intervals(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return the saved quarter-hours in [start, end), at most 40 days."""
    start = dt_util.parse_datetime(msg["start"])
    end = dt_util.parse_datetime(msg["end"])
    if (
        start is None
        or end is None
        or end < start
        or end - start > timedelta(days=WS_INTERVALS_MAX_DAYS)
    ):
        connection.send_error(
            msg["id"],
            websocket_api.ERR_INVALID_FORMAT,
            f"start and end must be timestamps at most {WS_INTERVALS_MAX_DAYS} days apart",
        )
        return
    entries = hass.config_entries.async_entries(DOMAIN)
    if "entry_id" in msg:
        entries = [entry for entry in entries if entry.entry_id == msg["entry_id"]]
        if not entries:
            connection.send_error(
                msg["id"], websocket_api.ERR_NOT_FOUND, "no such entry"
            )
            return
    if not entries:
        connection.send_result(msg["id"], {"intervals": []})
        return
    path = csv_path(hass, entries[0].entry_id)
    intervals = await hass.async_add_executor_job(
        read_quarters, path, dt_util.as_utc(start), dt_util.as_utc(end)
    )
    connection.send_result(msg["id"], {"intervals": intervals})


def async_register_commands(hass: HomeAssistant) -> None:
    """Register the command once."""
    flag = f"{DOMAIN}_websocket"
    if not hass.data.get(flag):
        websocket_api.async_register_command(hass, ws_intervals)
        hass.data[flag] = True
