"""The integration running inside a real Home Assistant core against the fake cloud."""
from __future__ import annotations

import asyncio
import functools

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

DOMAIN = "rav_bariach_lock"
ENTRY_DATA = {
    "email": "owner@example.com",
    "lock_id": 7,
    "device_id": "device-1",
    "user_token": "user-token-1",
}


@pytest.fixture(autouse=True)
def _home_assistant(socket_enabled, enable_custom_integrations):
    yield


@pytest.fixture
def wired(cloud, monkeypatch):
    """Point the integration at the fake cloud and make confirmation instant."""
    import custom_components.rav_bariach_lock as integration
    from custom_components.rav_bariach_lock import api, config_flow, confirm, lock

    client = functools.partial(api.RavBariachAPI, base_url=cloud.base_url)
    monkeypatch.setattr(integration, "RavBariachAPI", client)
    monkeypatch.setattr(config_flow, "RavBariachAPI", client)
    monkeypatch.setattr(
        lock,
        "wait_for_lock_state",
        functools.partial(confirm.wait_for_lock_state, delays=(0.01, 0.01)),
    )
    return cloud


async def _setup(hass, data=ENTRY_DATA, options=None) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data=dict(data), options=options or {}, unique_id="rav_bariach_7")
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _lock_entity_id(hass) -> str:
    entity_id = er.async_get(hass).async_get_entity_id("lock", DOMAIN, "rav_bariach_7_lock")
    assert entity_id is not None
    return entity_id


async def _settle(hass) -> None:
    await asyncio.sleep(0.1)
    await hass.async_block_till_done()


async def test_lock_entity_shows_the_state_the_cloud_reports(hass, wired):
    await _setup(hass)

    assert hass.states.get(_lock_entity_id(hass)).state == "locked"


async def test_password_saved_by_an_older_version_is_removed(hass, wired):
    entry = await _setup(hass, data={**ENTRY_DATA, "password": "s3cret-pass"})

    assert entry.state is ConfigEntryState.LOADED
    assert "password" not in entry.data


async def test_rejected_sign_in_asks_the_owner_to_reauthenticate(hass, wired):
    wired.refresh_statuses = [403]

    entry = await _setup(hass)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]
    assert wired.hits.get("login", 0) == 0


async def test_unlock_is_not_sent_while_the_policy_refuses_it(hass, wired):
    await _setup(hass)

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "lock", "unlock", {"entity_id": _lock_entity_id(hass)}, blocking=True
        )

    assert wired.commands == []


async def test_lock_command_ends_on_the_cloud_reading_not_on_an_assumption(hass, wired):
    wired.default_status = {"status": 0, "batteryLevel": 80, "isAvailable": 1}
    await _setup(hass)
    entity_id = _lock_entity_id(hass)
    assert hass.states.get(entity_id).state == "unlocked"

    await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    assert hass.states.get(entity_id).state == "locking"
    await _settle(hass)

    assert wired.commands == ["CLOSE"]
    assert hass.states.get(entity_id).state == "unlocked"


async def test_lock_command_shows_locked_once_the_cloud_confirms(hass, wired):
    wired.default_status = {"status": 0, "batteryLevel": 80, "isAvailable": 1}
    await _setup(hass)
    entity_id = _lock_entity_id(hass)
    wired.default_status = {"status": 1, "batteryLevel": 80, "isAvailable": 1}

    await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    await _settle(hass)

    assert hass.states.get(entity_id).state == "locked"


async def test_failed_lock_command_does_not_show_locked(hass, wired):
    wired.default_status = {"status": 0, "batteryLevel": 80, "isAvailable": 1}
    await _setup(hass)
    entity_id = _lock_entity_id(hass)
    wired.command_responses = [(500, None)]

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    await _settle(hass)

    assert hass.states.get(entity_id).state == "unlocked"


async def test_offline_hub_reading_is_not_announced_as_an_unlock(hass, wired):
    entry = await _setup(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    wired.default_status = {"status": 0, "batteryLevel": 80, "isAvailable": 0}

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_action is None
    assert hass.states.get(_lock_entity_id(hass)).state == "unavailable"


async def test_sign_in_flow_creates_an_entry_without_the_password(hass, wired):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": "owner@example.com", "password": "s3cret-pass"}
    )
    assert result["step_id"] == "pick_lock"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"lock_id": "7"})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["user_token"] == "user-token-1"
    assert "s3cret-pass" not in repr(result["data"])
