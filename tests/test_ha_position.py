"""The position shown for a lock whose cloud reading does not follow commands."""
from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from test_ha import (  # noqa: F401  (the fixtures are used by name)
    DOMAIN,
    _home_assistant,
    _lock_entity_id,
    _owner,
    _settle,
    _setup,
    _unlock,
    wired,
)

STALE_LOCKED = {"status": 1, "batteryLevel": 80, "isAvailable": 1, "lastInfoDatetime": 1000}
STALE_UNLOCKED = {"status": 0, "batteryLevel": 80, "isAvailable": 1, "lastInfoDatetime": 1000}


async def _setup_with_owner(hass, wired, status):
    wired.default_status = dict(status)
    owner = await _owner(hass)
    entry = await _setup(hass, options={"unlock_users": [owner.id]})
    return entry, owner, _lock_entity_id(hass)


async def test_an_unlock_the_cloud_never_reflects_is_shown_as_unlocked_but_assumed(hass, wired):
    _, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)

    await _unlock(hass, entity_id, owner)
    await _settle(hass)

    state = hass.states.get(entity_id)
    assert wired.commands == ["OPEN"]
    assert state.state == "unlocked"
    assert state.attributes.get("assumed_state") is True


async def test_a_lock_the_cloud_never_reflects_is_shown_as_locked_but_assumed(hass, wired):
    _, _, entity_id = await _setup_with_owner(hass, wired, STALE_UNLOCKED)

    await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    await _settle(hass)

    state = hass.states.get(entity_id)
    assert state.state == "locked"
    assert state.attributes.get("assumed_state") is True


async def test_a_cloud_reading_is_not_marked_as_assumed(hass, wired):
    _, _, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)

    assert hass.states.get(entity_id).attributes.get("assumed_state") is None


async def test_lock_info_newer_than_the_command_replaces_it(hass, wired):
    entry, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)
    await _unlock(hass, entity_id, owner)
    await _settle(hass)
    wired.default_status = {**STALE_LOCKED, "lastInfoDatetime": 2000}

    await hass.data[DOMAIN][entry.entry_id]["coordinator"].async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == "locked"
    assert state.attributes.get("assumed_state") is None


async def test_lock_info_that_reached_the_cloud_just_before_a_command_is_not_news(hass, wired):
    _, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)
    # The phone app refreshed the lock's info after Home Assistant's last poll.
    wired.default_status = {**STALE_LOCKED, "lastInfoDatetime": 2000}

    await _unlock(hass, entity_id, owner)
    await _settle(hass)

    assert hass.states.get(entity_id).state == "unlocked"


async def test_a_slow_status_read_does_not_hold_a_command_back(hass, wired, monkeypatch):
    import custom_components.rav_bariach_lock as integration

    monkeypatch.setattr(integration, "INFO_MARK_TIMEOUT_SECONDS", 0.05)
    _, _, entity_id = await _setup_with_owner(hass, wired, STALE_UNLOCKED)
    wired.status_delay = 0.5

    await asyncio.wait_for(
        hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True), 0.3
    )

    assert wired.commands == ["CLOSE"]
    wired.status_delay = 0
    await _settle(hass)


async def test_a_command_the_cloud_refuses_is_not_shown_as_done(hass, wired):
    _, _, entity_id = await _setup_with_owner(hass, wired, STALE_UNLOCKED)
    wired.command_responses = [(500, None)]

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    await _settle(hass)

    state = hass.states.get(entity_id)
    assert state.state == "unlocked"
    assert state.attributes.get("assumed_state") is None


async def test_the_last_command_is_still_shown_after_a_restart(hass, wired):
    entry, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)
    await _unlock(hass, entity_id, owner)
    await _settle(hass)
    await asyncio.sleep(1.1)

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == "unlocked"
    assert state.attributes.get("assumed_state") is True


async def test_removing_the_integration_removes_the_stored_command(hass, wired, hass_storage):
    entry, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)
    await _unlock(hass, entity_id, owner)
    await _settle(hass)
    await asyncio.sleep(1.1)
    assert any(key.startswith(DOMAIN) for key in hass_storage)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert not any(key.startswith(DOMAIN) for key in hass_storage)


async def test_an_accepted_command_is_announced_as_a_door_event(hass, wired):
    entry, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)

    await _unlock(hass, entity_id, owner)
    await _settle(hass)

    action = hass.data[DOMAIN][entry.entry_id]["coordinator"].last_action
    assert (action["locked"], action["source"]) == (False, "command")


async def test_the_lock_state_sensor_agrees_with_the_lock(hass, wired):
    _, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)
    sensor_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, "rav_bariach_7_lock_state")

    await _unlock(hass, entity_id, owner)
    await _settle(hass)

    assert hass.states.get(sensor_id).state == "Unlocked"


async def test_a_command_the_cloud_has_overtaken_never_comes_back(hass, wired):
    entry, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    await _unlock(hass, entity_id, owner)
    await _settle(hass)
    wired.default_status = {**STALE_LOCKED, "lastInfoDatetime": 2000}
    await coordinator.async_refresh()
    # A later reading with an older stamp must not revive the unlock.
    wired.default_status = {**STALE_LOCKED, "lastInfoDatetime": 500}

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == "locked"
    assert state.attributes.get("assumed_state") is None
