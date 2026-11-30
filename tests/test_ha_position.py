"""The position shown for a lock whose cloud reading does not follow commands."""
from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from pytest_homeassistant_custom_component.common import MockConfigEntry

from test_ha import (  # noqa: F401  (the fixtures are used by name)
    DOMAIN,
    ENTRY_DATA,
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


async def test_info_that_may_predate_the_command_and_contradicts_it_shows_unknown(hass, wired):
    entry, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)
    # The phone app refreshed the lock's info after Home Assistant's last poll.
    wired.default_status = {**STALE_LOCKED, "lastInfoDatetime": 2000}

    await _unlock(hass, entity_id, owner)
    await _settle(hass)

    state = hass.states.get(entity_id)
    assert state.state == "unknown"
    assert state.attributes.get("assumed_state") is True

    wired.default_status = {**STALE_UNLOCKED, "lastInfoDatetime": 3000}
    await hass.data[DOMAIN][entry.entry_id]["coordinator"].async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == "unlocked"
    assert state.attributes.get("assumed_state") is None


async def test_a_door_command_is_not_preceded_by_a_status_read(hass, wired):
    _, _, entity_id = await _setup_with_owner(hass, wired, STALE_UNLOCKED)
    wired.command_delay = 0.2
    reads_before = wired.hits["status"]

    call = hass.async_create_task(
        hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    )
    await asyncio.sleep(0.1)

    assert wired.hits.get("command") == 1
    assert wired.hits["status"] == reads_before
    await call
    await _settle(hass)


async def test_one_reply_without_a_stamp_does_not_erase_the_command(hass, wired):
    entry, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    await _unlock(hass, entity_id, owner)
    await _settle(hass)
    wired.status_responses = [
        (200, {"status": "success", "data": {"status": 1, "batteryLevel": 80, "isAvailable": 1}})
    ]

    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "unknown"

    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "unlocked"


async def test_a_command_the_cloud_refuses_is_not_shown_as_done(hass, wired):
    _, _, entity_id = await _setup_with_owner(hass, wired, STALE_UNLOCKED)
    wired.command_responses = [(400, None)]

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    await _settle(hass)

    state = hass.states.get(entity_id)
    assert state.state == "unlocked"
    assert state.attributes.get("assumed_state") is None


async def test_a_newer_command_replaces_the_one_before_it(hass, wired):
    _, owner, entity_id = await _setup_with_owner(hass, wired, STALE_UNLOCKED)
    await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    await _settle(hass)

    await _unlock(hass, entity_id, owner)
    await _settle(hass)

    assert hass.states.get(entity_id).state == "unlocked"


async def test_the_last_command_is_still_shown_after_a_restart(hass, wired):
    entry, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)
    await _unlock(hass, entity_id, owner)

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert state.state == "unlocked"
    assert state.attributes.get("assumed_state") is True


async def test_an_accepted_command_is_written_to_storage_without_waiting_for_a_restart(
    hass, wired, hass_storage
):
    entry, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)

    await _unlock(hass, entity_id, owner)
    await hass.async_block_till_done(wait_background_tasks=True)

    stored = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]
    assert stored["command"]["locked"] is False


async def test_a_failed_write_is_tried_again_at_the_next_reading(hass, wired, hass_storage, monkeypatch):
    from homeassistant.helpers.storage import Store

    entry, _, _ = await _setup_with_owner(hass, wired, STALE_LOCKED)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    key = f"{DOMAIN}.{entry.entry_id}"
    real_save = Store.async_save
    failures = [OSError("disk full")]

    async def flaky_save(self, data):
        if self.key == key and failures:
            raise failures.pop()
        await real_save(self, data)

    monkeypatch.setattr(Store, "async_save", flaky_save)
    wired.default_status = {**STALE_LOCKED, "lastInfoDatetime": 2000}
    await coordinator.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass_storage[key]["data"]["high"] == 1000

    # The same reading again: nothing new to remember, only the write to repeat.
    await coordinator.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert hass_storage[key]["data"]["high"] == 2000


async def test_a_reload_waits_for_a_command_in_flight_and_keeps_it(hass, wired):
    entry, _, entity_id = await _setup_with_owner(hass, wired, STALE_UNLOCKED)
    wired.command_delay = 0.2
    call = hass.async_create_task(hass.data["lock"].get_entity(entity_id).async_lock())
    await asyncio.sleep(0.05)

    await hass.config_entries.async_reload(entry.entry_id)
    await asyncio.gather(call, return_exceptions=True)
    await hass.async_block_till_done()

    state = hass.states.get(entity_id)
    assert wired.commands == ["CLOSE"]
    assert state.state == "locked"
    assert state.attributes.get("assumed_state") is True


async def test_older_info_cannot_bring_back_a_position_newer_info_replaced(hass, wired):
    entry, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    await _unlock(hass, entity_id, owner)
    await _settle(hass)
    wired.default_status = {**STALE_UNLOCKED, "lastInfoDatetime": 2000}
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "unlocked"
    wired.default_status = {**STALE_LOCKED, "lastInfoDatetime": 500}

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "unknown"
    # The newer info was announced as a door event; the stale reading is not one.
    assert coordinator.last_action["locked"] is False


async def test_removing_the_integration_removes_the_stored_command(hass, wired, hass_storage):
    entry, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)
    await _unlock(hass, entity_id, owner)
    await _settle(hass)
    assert any(key.startswith(DOMAIN) for key in hass_storage)

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert not any(key.startswith(DOMAIN) for key in hass_storage)


async def test_a_command_finishing_after_removal_does_not_bring_the_file_back(hass, wired, hass_storage):
    entry, _, entity_id = await _setup_with_owner(hass, wired, STALE_UNLOCKED)
    wired.command_delay = 0.2
    call = hass.async_create_task(hass.data["lock"].get_entity(entity_id).async_lock())
    await asyncio.sleep(0.05)

    await hass.config_entries.async_remove(entry.entry_id)
    await asyncio.gather(call, return_exceptions=True)
    await _settle(hass)

    assert wired.commands == ["CLOSE"]
    assert not any(key.startswith(DOMAIN) for key in hass_storage)


async def test_an_accepted_command_alone_is_not_announced_as_a_door_event(hass, wired):
    entry, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)

    await _unlock(hass, entity_id, owner)
    await _settle(hass)

    assert hass.data[DOMAIN][entry.entry_id]["coordinator"].last_action is None


async def test_the_lock_state_sensor_agrees_with_the_lock_and_says_it_is_assumed(hass, wired):
    _, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)
    sensor_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, "rav_bariach_7_lock_state")

    await _unlock(hass, entity_id, owner)
    await _settle(hass)

    state = hass.states.get(sensor_id)
    assert state.state == "Unlocked"
    assert state.attributes.get("assumed_state") is True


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


async def test_the_card_asks_for_the_code_while_the_position_is_unknown(hass, wired):
    from custom_components.rav_bariach_lock.unlock_code import make_verifier

    wired.default_status = dict(STALE_LOCKED)
    owner = await _owner(hass)
    await _setup(
        hass, options={"unlock_users": [owner.id], "unlock_code_verifier": make_verifier("2468")}
    )
    entity_id = _lock_entity_id(hass)
    wired.default_status = {**STALE_LOCKED, "lastInfoDatetime": 2000}

    await _unlock(hass, entity_id, owner, code="2468")
    await _settle(hass)

    state = hass.states.get(entity_id)
    assert state.state == "unknown"
    assert state.attributes.get("code_format")


async def test_a_poll_that_overlapped_the_command_cannot_date_later_info(hass, wired):
    entry, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    in_flight = {"status": "success", "data": {**STALE_LOCKED, "lastInfoDatetime": 1500}}
    wired.status_responses = [(200, in_flight, {"delay": 0.3})]
    wired.default_status = {**STALE_LOCKED, "lastInfoDatetime": 1700}
    poll = hass.async_create_task(coordinator.async_refresh())
    await asyncio.sleep(0.05)

    await _unlock(hass, entity_id, owner)
    await poll
    await _settle(hass)

    # Both stamps may belong to info taken before the unlock was sent.
    assert hass.states.get(entity_id).state == "unknown"


async def test_an_unlock_that_may_have_reached_the_door_shows_unknown(hass, wired):
    entry, owner, entity_id = await _setup_with_owner(hass, wired, STALE_LOCKED)
    wired.command_responses = [(500, None)]

    with pytest.raises(HomeAssistantError):
        await _unlock(hass, entity_id, owner)
    await _settle(hass)

    state = hass.states.get(entity_id)
    assert state.state == "unknown"
    assert state.attributes.get("assumed_state") is True

    wired.default_status = {**STALE_UNLOCKED, "lastInfoDatetime": 2000}
    await hass.data[DOMAIN][entry.entry_id]["coordinator"].async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == "unlocked"


async def test_door_events_come_from_newer_lock_info_only(hass, wired):
    entry, _, _ = await _setup_with_owner(hass, wired, STALE_LOCKED)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    wired.default_status = {**STALE_UNLOCKED, "lastInfoDatetime": 500}
    await coordinator.async_refresh()
    assert coordinator.last_action is None

    wired.default_status = {**STALE_UNLOCKED, "lastInfoDatetime": 2000}
    await coordinator.async_refresh()
    assert coordinator.last_action["locked"] is False


async def test_entities_are_told_of_an_accepted_command_after_the_next_command_may_start(hass, wired):
    entry, _, entity_id = await _setup_with_owner(hass, wired, STALE_UNLOCKED)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    held = []
    coordinator.async_add_listener(lambda: held.append(coordinator.api._command_lock.locked()))

    await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    await _settle(hass)

    assert held and not any(held)


async def test_a_failed_confirmation_does_not_leave_the_entity_locking(hass, wired, monkeypatch):
    from custom_components.rav_bariach_lock import lock

    _, _, entity_id = await _setup_with_owner(hass, wired, STALE_UNLOCKED)

    async def boom(*args, **kwargs):
        raise RavBariachErrorStandIn("confirmation failed")

    monkeypatch.setattr(lock, "wait_for_lock_state", boom)

    await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    await _settle(hass)

    assert hass.states.get(entity_id).state == "locked"


class RavBariachErrorStandIn(Exception):
    """Something the confirmation did not expect."""


async def test_an_offline_stale_reply_in_between_does_not_swallow_a_door_event(hass, wired):
    entry, _, _ = await _setup_with_owner(hass, wired, STALE_LOCKED)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    wired.default_status = {**STALE_LOCKED, "lastInfoDatetime": 900, "isAvailable": 0}
    await coordinator.async_refresh()
    wired.default_status = {**STALE_UNLOCKED, "lastInfoDatetime": 2000}
    await coordinator.async_refresh()

    assert coordinator.last_action["locked"] is False


async def test_lock_info_that_became_disputed_is_not_a_baseline_for_a_door_event(hass, wired):
    entry, _, _ = await _setup_with_owner(hass, wired, STALE_LOCKED)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    wired.default_status = dict(STALE_UNLOCKED)
    await coordinator.async_refresh()
    wired.default_status = {**STALE_UNLOCKED, "lastInfoDatetime": 2000}
    await coordinator.async_refresh()

    assert coordinator.last_action is None


async def test_a_damaged_storage_file_does_not_stop_the_lock_from_loading(hass, wired, hass_storage):
    entry = MockConfigEntry(domain=DOMAIN, data=dict(ENTRY_DATA), unique_id="rav_bariach_7")
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {"high": 100, "high_locked": True, "command": {}},
    }
    wired.default_status = dict(STALE_LOCKED)
    entry.add_to_hass(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(_lock_entity_id(hass)).state == "locked"


async def test_newer_info_read_while_the_hub_is_offline_is_announced_once_it_is_read_online(hass, wired):
    entry, _, _ = await _setup_with_owner(hass, wired, STALE_LOCKED)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    wired.default_status = {**STALE_UNLOCKED, "lastInfoDatetime": 2000, "isAvailable": 0}
    await coordinator.async_refresh()
    assert coordinator.last_action is None

    wired.default_status = {**STALE_UNLOCKED, "lastInfoDatetime": 2000}
    await coordinator.async_refresh()
    assert coordinator.last_action["locked"] is False


async def test_a_baseline_disputed_after_an_offline_reading_is_not_used_for_a_door_event(hass, wired):
    entry, _, _ = await _setup_with_owner(hass, wired, STALE_LOCKED)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    for status in (
        {**STALE_LOCKED, "lastInfoDatetime": 2000, "isAvailable": 0},
        dict(STALE_UNLOCKED),
        {**STALE_UNLOCKED, "lastInfoDatetime": 3000},
    ):
        wired.default_status = status
        await coordinator.async_refresh()

    assert coordinator.last_action is None
