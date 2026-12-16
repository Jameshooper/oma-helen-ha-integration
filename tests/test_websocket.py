"""Tests for the read-only 15-minute WebSocket command."""

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import ConfigEntryDisabler

from custom_components.helen_energy.const import DOMAIN
from custom_components.helen_energy.quarter import csv_path, merge_csv
from homeassistant.setup import async_setup_component


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(scope="module", autouse=True)
def _start_dns_helper_thread():
    """pycares starts one process-wide helper thread on first use; start it before
    each test's thread check so it is not counted as left behind by the test."""
    import pycares

    pycares._shutdown_manager.start()


async def _client(hass, hass_ws_client):
    assert await async_setup_component(hass, DOMAIN, {})
    return await hass_ws_client(hass)


def _entry(hass):
    # Disabled, so setting up the component does not log in to Helen.
    entry = MockConfigEntry(
        domain=DOMAIN, data={}, disabled_by=ConfigEntryDisabler.USER
    )
    entry.add_to_hass(hass)
    return entry


async def test_intervals_returns_range_from_csv(hass, hass_ws_client, tmp_path):
    hass.config.config_dir = str(tmp_path)
    entry = _entry(hass)
    merge_csv(
        csv_path(hass, entry.entry_id),
        {
            "2026-12-15T00:00:00+02:00": 0.1,
            "2026-12-15T00:15:00+02:00": 0.2,
            "2026-12-15T00:30:00+02:00": 0.3,
        },
    )
    client = await _client(hass, hass_ws_client)

    await client.send_json_auto_id(
        {
            "type": "helen_energy/intervals",
            "start": "2026-12-14T22:15:00Z",
            "end": "2026-12-14T22:45:00Z",
        }
    )
    reply = await client.receive_json()

    assert reply["success"]
    assert reply["result"] == {
        "intervals": [["2026-12-14T22:15:00Z", 0.2], ["2026-12-14T22:30:00Z", 0.3]]
    }


async def test_intervals_rejects_range_over_40_days(hass, hass_ws_client):
    _entry(hass)
    client = await _client(hass, hass_ws_client)

    await client.send_json_auto_id(
        {
            "type": "helen_energy/intervals",
            "start": "2026-10-01T00:00:00Z",
            "end": "2026-12-01T00:00:00Z",
        }
    )
    reply = await client.receive_json()

    assert not reply["success"]
    assert reply["error"]["code"] == "invalid_format"


async def test_intervals_unknown_entry_id_is_not_found(hass, hass_ws_client):
    _entry(hass)
    client = await _client(hass, hass_ws_client)

    await client.send_json_auto_id(
        {
            "type": "helen_energy/intervals",
            "start": "2026-12-14T00:00:00Z",
            "end": "2026-12-15T00:00:00Z",
            "entry_id": "nope",
        }
    )
    reply = await client.receive_json()

    assert not reply["success"]
    assert reply["error"]["code"] == "not_found"


async def test_intervals_without_entries_returns_empty_list(hass, hass_ws_client):
    client = await _client(hass, hass_ws_client)

    await client.send_json_auto_id(
        {
            "type": "helen_energy/intervals",
            "start": "2026-12-14T00:00:00Z",
            "end": "2026-12-15T00:00:00Z",
        }
    )
    reply = await client.receive_json()

    assert reply["success"]
    assert reply["result"] == {"intervals": []}
