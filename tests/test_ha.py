"""The integration running inside a real Home Assistant core against the fake cloud."""
from __future__ import annotations

import asyncio
import functools

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.core import Context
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
def _home_assistant(socket_enabled, enable_custom_integrations, hass_storage):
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


async def _owner(hass, name: str = "Owner"):
    from homeassistant.auth.const import GROUP_ID_ADMIN

    return await hass.auth.async_create_user(name, group_ids=[GROUP_ID_ADMIN])


async def _unlock(hass, entity_id, user=None, **data):
    await hass.services.async_call(
        "lock",
        "unlock",
        {"entity_id": entity_id, **data},
        blocking=True,
        context=Context(user_id=user.id if user else None),
    )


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


async def test_overlapping_lock_calls_are_confirmed_once_by_the_latest(hass, wired):
    await _setup(hass)
    entity_id = _lock_entity_id(hass)
    wired.command_delay = 0.1
    reads_before = wired.hits["status"]

    await asyncio.gather(
        hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True),
        hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True),
    )
    await _settle(hass)

    assert wired.commands == ["CLOSE", "CLOSE"]
    # One read ahead of each command, then a single confirmation.
    assert wired.hits["status"] - reads_before == 3
    assert hass.states.get(entity_id).state == "locked"


async def test_cancelled_lock_call_still_reads_the_door_back(hass, wired):
    await _setup(hass)
    entity_id = _lock_entity_id(hass)
    entity = hass.data["lock"].get_entity(entity_id)
    wired.command_delay = 0.3
    reads_before = wired.hits["status"]

    call = hass.async_create_task(entity.async_lock())
    await asyncio.sleep(0.05)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    await asyncio.sleep(0.2)
    await hass.async_block_till_done()

    assert wired.hits["status"] > reads_before
    assert hass.states.get(entity_id).state == "locked"


async def test_failed_reads_after_a_command_show_unavailable_not_an_old_reading(hass, wired):
    await _setup(hass)
    entity_id = _lock_entity_id(hass)
    wired.status_responses = [(500, None), (500, None), (500, None)]

    await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    await _settle(hass)

    assert hass.states.get(entity_id).state == "unavailable"


async def test_first_reading_after_an_offline_spell_is_not_announced_as_a_door_event(hass, wired):
    wired.default_status = {"status": 1, "batteryLevel": 80, "isAvailable": 0}
    entry = await _setup(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    wired.default_status = {"status": 0, "batteryLevel": 80, "isAvailable": 1}

    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert coordinator.last_action is None


async def _save_options(hass, entry, **fields):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    form = result
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"polling_enabled": True, "poll_interval": 5.0, **fields}
    )
    await hass.async_block_till_done()
    return form, result


async def test_saved_unlock_code_is_neither_stored_nor_shown_again(hass, wired):
    entry = await _setup(hass)

    await _save_options(hass, entry, unlock_code="481209")
    form, _ = await _save_options(hass, entry)

    assert entry.options.get("unlock_code_verifier")
    assert "481209" not in repr(dict(entry.options))
    assert "481209" not in repr([getattr(key, "description", None) for key in form["data_schema"].schema])


async def test_blank_unlock_code_field_keeps_the_saved_code(hass, wired):
    entry = await _setup(hass)
    await _save_options(hass, entry, unlock_code="481209")
    saved = entry.options["unlock_code_verifier"]

    await _save_options(hass, entry)

    assert entry.options["unlock_code_verifier"] == saved


async def test_unlock_code_can_be_cleared(hass, wired):
    entry = await _setup(hass)
    await _save_options(hass, entry, unlock_code="481209")

    await _save_options(hass, entry, clear_unlock_code=True)

    assert not entry.options.get("unlock_code_verifier")


async def test_plaintext_unlock_code_from_an_earlier_revision_is_converted(hass, wired):
    from custom_components.rav_bariach_lock.unlock_code import code_matches

    entry = await _setup(hass, options={"unlock_code": "481209"})

    assert "unlock_code" not in entry.options
    assert "481209" not in repr(dict(entry.options))
    assert code_matches("481209", entry.options["unlock_code_verifier"]) is True


async def test_rejected_command_still_reads_the_door_back(hass, wired):
    await _setup(hass)
    entity_id = _lock_entity_id(hass)
    wired.command_responses = [(403, None)]
    reads_before = wired.hits["status"]

    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    await _settle(hass)

    assert wired.hits["status"] > reads_before
    assert hass.states.get(entity_id).state == "locked"


async def test_reads_of_the_door_never_overlap(hass, wired):
    entry = await _setup(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    wired.status_delay = 0.1
    wired.max_status_in_flight = 0

    await asyncio.gather(coordinator._async_update_data(), coordinator._async_update_data())

    assert wired.max_status_in_flight == 1


async def test_unlock_overtaken_by_a_later_lock_is_dropped(hass, wired, monkeypatch):
    import time

    from custom_components.rav_bariach_lock import lock as lock_module
    from custom_components.rav_bariach_lock.unlock_code import make_verifier

    def slow_match(code, verifier):
        time.sleep(0.2)
        return True

    monkeypatch.setattr(lock_module, "code_matches", slow_match)
    owner = await _owner(hass)
    await _setup(
        hass, options={"unlock_users": [owner.id], "unlock_code_verifier": make_verifier("1234")}
    )
    entity_id = _lock_entity_id(hass)

    unlock = hass.async_create_task(
        hass.services.async_call(
            "lock",
            "unlock",
            {"entity_id": entity_id, "code": "1234"},
            blocking=True,
            context=Context(user_id=owner.id),
        )
    )
    await asyncio.sleep(0.05)
    await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    with pytest.raises(HomeAssistantError):
        await unlock
    await _settle(hass)

    assert wired.commands == ["CLOSE"]


async def test_refused_unlock_does_not_strand_a_lock_in_progress(hass, wired):
    await _setup(hass)
    entity_id = _lock_entity_id(hass)
    wired.command_delay = 0.1
    reads_before = wired.hits["status"]

    lock_call = hass.async_create_task(
        hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    )
    await asyncio.sleep(0.03)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("lock", "unlock", {"entity_id": entity_id}, blocking=True)
    await lock_call
    await _settle(hass)

    assert wired.commands == ["CLOSE"]
    assert wired.hits["status"] > reads_before
    assert hass.states.get(entity_id).state == "locked"


async def test_lock_is_sent_without_a_code_even_when_an_unlock_code_is_set(hass, wired):
    from custom_components.rav_bariach_lock.unlock_code import make_verifier

    await _setup(hass, options={"unlock_code_verifier": make_verifier("1234")})
    entity_id = _lock_entity_id(hass)
    assert hass.states.get(entity_id).state == "locked"

    await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    await _settle(hass)

    assert wired.commands == ["CLOSE"]


async def test_an_allowed_user_can_unlock(hass, wired):
    owner = await _owner(hass)
    await _setup(hass, options={"unlock_users": [owner.id]})

    await _unlock(hass, _lock_entity_id(hass), owner)
    await _settle(hass)

    assert wired.commands == ["OPEN"]


async def test_a_user_who_is_not_on_the_list_cannot_unlock(hass, wired):
    owner = await _owner(hass)
    guest = await _owner(hass, "Guest")
    await _setup(hass, options={"unlock_users": [owner.id]})

    with pytest.raises(HomeAssistantError):
        await _unlock(hass, _lock_entity_id(hass), guest)

    assert wired.commands == []


async def test_a_call_without_a_user_such_as_an_automation_cannot_unlock(hass, wired):
    owner = await _owner(hass)
    await _setup(hass, options={"unlock_users": [owner.id]})

    with pytest.raises(HomeAssistantError):
        await _unlock(hass, _lock_entity_id(hass), None)

    assert wired.commands == []


async def test_an_allowed_user_still_needs_the_code_when_one_is_set(hass, wired):
    from custom_components.rav_bariach_lock.unlock_code import make_verifier

    owner = await _owner(hass)
    await _setup(
        hass, options={"unlock_users": [owner.id], "unlock_code_verifier": make_verifier("4812")}
    )
    entity_id = _lock_entity_id(hass)

    with pytest.raises(HomeAssistantError):
        await _unlock(hass, entity_id, owner)
    with pytest.raises(HomeAssistantError):
        await _unlock(hass, entity_id, owner, code="0000")
    assert wired.commands == []

    await _unlock(hass, entity_id, owner, code="4812")
    await _settle(hass)
    assert wired.commands == ["OPEN"]


async def test_options_offer_real_users_and_save_who_may_unlock(hass, wired):
    owner = await _owner(hass)
    await hass.auth.async_create_system_user("Background service")
    entry = await _setup(hass)

    form, _ = await _save_options(hass, entry, unlock_users=[owner.id])

    selector = next(
        value for key, value in form["data_schema"].schema.items() if str(key) == "unlock_users"
    )
    offered = [option["label"] for option in selector.config["options"]]
    assert "Owner" in offered
    assert "Background service" not in offered
    assert entry.options["unlock_users"] == [owner.id]


async def test_options_reject_a_user_id_that_does_not_exist(hass, wired):
    entry = await _setup(hass)

    with pytest.raises(Exception):
        await _save_options(hass, entry, unlock_users=["not-a-real-user-id"])

    assert not entry.options.get("unlock_users")


def _entity(hass):
    return hass.data["lock"].get_entity(_lock_entity_id(hass))


async def test_a_bare_method_call_cannot_reuse_the_identity_of_an_earlier_unlock(hass, wired):
    owner = await _owner(hass)
    await _setup(hass, options={"unlock_users": [owner.id]})
    await _unlock(hass, _lock_entity_id(hass), owner)

    with pytest.raises(HomeAssistantError):
        await _entity(hass).async_unlock()
    await _settle(hass)

    assert wired.commands == ["OPEN"]


async def test_a_bare_method_call_cannot_reuse_the_identity_of_an_earlier_lock(hass, wired):
    owner = await _owner(hass)
    await _setup(hass, options={"unlock_users": [owner.id]})
    await hass.services.async_call(
        "lock",
        "lock",
        {"entity_id": _lock_entity_id(hass)},
        blocking=True,
        context=Context(user_id=owner.id),
    )

    with pytest.raises(HomeAssistantError):
        await _entity(hass).async_unlock()
    await _settle(hass)

    assert wired.commands == ["CLOSE"]


async def test_an_ordinary_user_who_is_not_on_the_list_cannot_unlock(hass, wired):
    from homeassistant.auth.const import GROUP_ID_USER

    owner = await _owner(hass)
    child = await hass.auth.async_create_user("Child", group_ids=[GROUP_ID_USER])
    await _setup(hass, options={"unlock_users": [owner.id]})

    with pytest.raises(HomeAssistantError):
        await _unlock(hass, _lock_entity_id(hass), child)

    assert wired.commands == []


async def test_an_automation_cannot_unlock_even_when_an_allowed_user_triggers_it(hass, wired):
    from homeassistant.setup import async_setup_component

    owner = await _owner(hass)
    await _setup(hass, options={"unlock_users": [owner.id]})
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "trigger": {"platform": "event", "event_type": "open_sesame"},
                "action": {"action": "lock.unlock", "target": {"entity_id": _lock_entity_id(hass)}},
            }
        },
    )

    hass.bus.async_fire("open_sesame", context=Context(user_id=owner.id))
    await hass.async_block_till_done()
    await _settle(hass)

    assert wired.commands == []


async def test_a_deactivated_user_left_on_the_list_cannot_unlock(hass, wired):
    await _owner(hass)  # Home Assistant will not deactivate its first user
    partner = await _owner(hass, "Partner")
    await _setup(hass, options={"unlock_users": [partner.id]})
    await hass.auth.async_deactivate_user(partner)

    with pytest.raises(HomeAssistantError):
        await _unlock(hass, _lock_entity_id(hass), partner)

    assert wired.commands == []


async def test_permission_is_checked_again_just_before_the_unlock_is_sent(hass, wired):
    await _owner(hass)  # Home Assistant will not deactivate its first user
    owner = await _owner(hass, "Partner")
    await _setup(hass, options={"unlock_users": [owner.id]})
    entity_id = _lock_entity_id(hass)
    wired.command_delay = 0.2

    lock_call = hass.async_create_task(
        hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    )
    await asyncio.sleep(0.05)
    unlock_call = hass.async_create_task(_unlock(hass, entity_id, owner))
    await asyncio.sleep(0.05)
    await hass.auth.async_deactivate_user(owner)
    await lock_call
    with pytest.raises(HomeAssistantError):
        await unlock_call
    await _settle(hass)

    assert wired.commands == ["CLOSE"]


async def _setup_with_code(hass, monkeypatch, max_failures=2, lockout=0.3):
    from custom_components.rav_bariach_lock import lock as lock_module
    from custom_components.rav_bariach_lock.unlock_code import make_verifier

    monkeypatch.setattr(lock_module, "CODE_MAX_FAILURES", max_failures)
    monkeypatch.setattr(lock_module, "CODE_LOCKOUT_SECONDS", lockout)
    owner = await _owner(hass)
    await _setup(
        hass, options={"unlock_users": [owner.id], "unlock_code_verifier": make_verifier("4812")}
    )
    return owner, _lock_entity_id(hass)


async def test_repeated_wrong_codes_lock_code_entry_out_for_a_while(hass, wired, monkeypatch):
    owner, entity_id = await _setup_with_code(hass, monkeypatch)

    for guess in ("0000", "1111"):
        with pytest.raises(HomeAssistantError):
            await _unlock(hass, entity_id, owner, code=guess)
    with pytest.raises(HomeAssistantError):
        await _unlock(hass, entity_id, owner, code="4812")
    assert wired.commands == []

    await asyncio.sleep(0.35)
    await _unlock(hass, entity_id, owner, code="4812")
    await _settle(hass)
    assert wired.commands == ["OPEN"]


async def test_an_unlock_without_a_code_does_not_count_as_a_wrong_guess(hass, wired, monkeypatch):
    owner, entity_id = await _setup_with_code(hass, monkeypatch)

    for _ in range(3):
        with pytest.raises(HomeAssistantError):
            await _unlock(hass, entity_id, owner)
    await _unlock(hass, entity_id, owner, code="4812")
    await _settle(hass)

    assert wired.commands == ["OPEN"]


async def test_a_refused_caller_cannot_make_an_allowed_unlock_fail(hass, wired, monkeypatch):
    import time

    from custom_components.rav_bariach_lock import lock as lock_module

    owner, entity_id = await _setup_with_code(hass, monkeypatch)
    guest = await _owner(hass, "Guest")

    def slow_match(code, verifier):
        time.sleep(0.2)
        return code == "4812"

    monkeypatch.setattr(lock_module, "code_matches", slow_match)

    allowed = hass.async_create_task(_unlock(hass, entity_id, owner, code="4812"))
    await asyncio.sleep(0.05)
    with pytest.raises(HomeAssistantError):
        await _unlock(hass, entity_id, guest, code="4812")
    await allowed
    await _settle(hass)

    assert wired.commands == ["OPEN"]


async def test_overlapping_guesses_cannot_exceed_the_guess_limit(hass, wired, monkeypatch):
    import time

    from custom_components.rav_bariach_lock import lock as lock_module

    owner, entity_id = await _setup_with_code(hass, monkeypatch)
    checked: list[str] = []

    def counting_match(code, verifier):
        checked.append(code)
        time.sleep(0.05)
        return False

    monkeypatch.setattr(lock_module, "code_matches", counting_match)

    results = await asyncio.gather(
        *(_unlock(hass, entity_id, owner, code=f"000{n}") for n in range(6)),
        return_exceptions=True,
    )

    assert all(isinstance(result, HomeAssistantError) for result in results)
    assert len(checked) == 2
    assert wired.commands == []


async def test_one_users_wrong_guesses_do_not_lock_out_another_user(hass, wired, monkeypatch):
    owner, entity_id = await _setup_with_code(hass, monkeypatch)
    partner = await _owner(hass, "Partner")
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "unlock_users": [owner.id, partner.id]}
    )
    await hass.async_block_till_done()
    entity_id = _lock_entity_id(hass)

    for guess in ("0000", "1111", "2222"):
        with pytest.raises(HomeAssistantError):
            await _unlock(hass, entity_id, partner, code=guess)
    await _unlock(hass, entity_id, owner, code="4812")
    await _settle(hass)

    assert wired.commands == ["OPEN"]


async def test_a_listed_user_without_the_code_cannot_displace_anothers_unlock(hass, wired, monkeypatch):
    import time

    from custom_components.rav_bariach_lock import lock as lock_module

    owner, entity_id = await _setup_with_code(hass, monkeypatch)
    partner = await _owner(hass, "Partner")
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "unlock_users": [owner.id, partner.id]}
    )
    await hass.async_block_till_done()
    entity_id = _lock_entity_id(hass)

    def slow_match(code, verifier):
        time.sleep(0.2)
        return code == "4812"

    monkeypatch.setattr(lock_module, "code_matches", slow_match)

    allowed = hass.async_create_task(_unlock(hass, entity_id, owner, code="4812"))
    await asyncio.sleep(0.05)
    with pytest.raises(HomeAssistantError):
        await _unlock(hass, entity_id, partner)
    await allowed
    await _settle(hass)

    assert wired.commands == ["OPEN"]


async def test_unlock_waiting_to_be_sent_is_dropped_when_a_code_is_then_required(hass, wired):
    from custom_components.rav_bariach_lock.unlock_code import make_verifier

    owner = await _owner(hass)
    entry = await _setup(hass, options={"unlock_users": [owner.id]})
    entity_id = _lock_entity_id(hass)
    wired.command_delay = 0.3

    lock_call = hass.async_create_task(
        hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    )
    await asyncio.sleep(0.05)
    unlock_call = hass.async_create_task(_unlock(hass, entity_id, owner))
    await asyncio.sleep(0.05)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "unlock_code_verifier": make_verifier("4812")}
    )
    results = await asyncio.gather(lock_call, unlock_call, return_exceptions=True)
    await _settle(hass)

    assert isinstance(results[1], HomeAssistantError)
    assert wired.commands == ["CLOSE"]


async def test_unexpected_failure_while_sending_does_not_leave_the_entity_locking(hass, wired, monkeypatch):
    entry = await _setup(hass)
    entity_id = _lock_entity_id(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    async def boom(session):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(coordinator.api, "lock", boom)

    with pytest.raises(Exception):
        await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    await _settle(hass)

    assert hass.states.get(entity_id).state == "locked"


async def test_a_context_set_for_something_else_cannot_authorise_a_bare_unlock(hass, wired):
    owner = await _owner(hass)
    await _setup(hass, options={"unlock_users": [owner.id]})
    entity = _entity(hass)

    entity.async_set_context(Context(user_id=owner.id))
    await asyncio.sleep(0)
    with pytest.raises(HomeAssistantError):
        await entity.async_unlock()

    assert wired.commands == []


async def test_unlock_still_signing_in_is_dropped_when_a_lock_is_requested_meanwhile(hass, wired):
    owner = await _owner(hass)
    entry = await _setup(hass, options={"unlock_users": [owner.id]})
    entity_id = _lock_entity_id(hass)
    api = hass.data[DOMAIN][entry.entry_id]["coordinator"].api
    api._jwt = None
    api._command_admission_timeout = 0.1
    wired.hold_refresh = asyncio.Event()

    unlock_call = hass.async_create_task(_unlock(hass, entity_id, owner))
    await asyncio.sleep(0.05)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    wired.hold_refresh.set()
    with pytest.raises(HomeAssistantError):
        await unlock_call
    await _settle(hass)

    assert wired.commands == []


async def test_lock_requested_during_the_final_account_lookup_still_cancels_the_unlock(
    hass, wired, monkeypatch
):
    owner = await _owner(hass)
    entry = await _setup(hass, options={"unlock_users": [owner.id]})
    entity_id = _lock_entity_id(hass)
    api = hass.data[DOMAIN][entry.entry_id]["coordinator"].api
    api._command_admission_timeout = 0.05
    real_lookup = hass.auth.async_get_user
    real_unlock = api.unlock
    sending = {"now": False}

    async def marking_unlock(session, guard=None):
        sending["now"] = True
        return await real_unlock(session, guard)

    async def lookup_slow_while_sending(user_id):
        # Only the lookup made by the last-moment check, inside the send, is slowed.
        if sending["now"]:
            sending["now"] = False
            await asyncio.sleep(0.3)
        return await real_lookup(user_id)

    monkeypatch.setattr(api, "unlock", marking_unlock)
    monkeypatch.setattr(hass.auth, "async_get_user", lookup_slow_while_sending)

    unlock_call = hass.async_create_task(_unlock(hass, entity_id, owner))
    await asyncio.sleep(0.1)
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    with pytest.raises(HomeAssistantError):
        await unlock_call
    await _settle(hass)

    assert wired.commands == []


async def test_lock_card_is_told_to_ask_for_a_code_only_to_unlock_a_coded_lock(hass, wired):
    from custom_components.rav_bariach_lock.unlock_code import make_verifier

    owner = await _owner(hass)
    await _setup(
        hass, options={"unlock_users": [owner.id], "unlock_code_verifier": make_verifier("4812")}
    )
    entity_id = _lock_entity_id(hass)
    assert hass.states.get(entity_id).state == "locked"
    assert hass.states.get(entity_id).attributes.get("code_format")

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    wired.default_status = {"status": 0, "batteryLevel": 80, "isAvailable": 1}
    await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert hass.states.get(entity_id).state == "unlocked"
    assert hass.states.get(entity_id).attributes.get("code_format") is None


async def test_no_code_prompt_when_no_unlock_code_is_set(hass, wired):
    owner = await _owner(hass)
    await _setup(hass, options={"unlock_users": [owner.id]})

    assert hass.states.get(_lock_entity_id(hass)).attributes.get("code_format") is None


async def test_unlock_list_shows_the_login_name_next_to_the_display_name(hass, wired):
    owner = await _owner(hass, "Dana Levi")
    from homeassistant.auth.models import Credentials

    await hass.auth.async_link_user(
        owner,
        Credentials(auth_provider_type="homeassistant", auth_provider_id=None, data={"username": "dana"}),
    )
    entry = await _setup(hass)

    form, _ = await _save_options(hass, entry)

    selector = next(
        value for key, value in form["data_schema"].schema.items() if str(key) == "unlock_users"
    )
    assert [option["label"] for option in selector.config["options"]] == ["Dana Levi (dana)"]


async def _coded_lock(hass):
    from custom_components.rav_bariach_lock.unlock_code import make_verifier

    owner = await _owner(hass)
    await _setup(
        hass, options={"unlock_users": [owner.id], "unlock_code_verifier": make_verifier("4812")}
    )
    return owner, _lock_entity_id(hass)


async def test_lock_is_sent_even_with_a_code_that_is_not_a_valid_unlock_code(hass, wired):
    _, entity_id = await _coded_lock(hass)

    await hass.services.async_call(
        "lock", "lock", {"entity_id": entity_id, "code": "not-a-code"}, blocking=True
    )
    await _settle(hass)

    assert wired.commands == ["CLOSE"]


async def test_lock_is_sent_even_when_the_entity_has_an_unusable_default_code(hass, wired):
    _, entity_id = await _coded_lock(hass)
    er.async_get(hass).async_update_entity_options(entity_id, "lock", {"default_code": "stale!"})
    await hass.async_block_till_done()
    assert _entity(hass)._lock_option_default_code == "stale!"

    await hass.services.async_call("lock", "lock", {"entity_id": entity_id}, blocking=True)
    await _settle(hass)

    assert wired.commands == ["CLOSE"]


async def test_an_absurdly_long_code_is_refused_without_being_hashed(hass, wired, monkeypatch):
    from custom_components.rav_bariach_lock import lock as lock_module

    owner, entity_id = await _coded_lock(hass)
    hashed: list[str] = []

    def counting_match(code, verifier):
        hashed.append(code)
        return False

    monkeypatch.setattr(lock_module, "code_matches", counting_match)

    with pytest.raises(HomeAssistantError):
        await _unlock(hass, entity_id, owner, code="1" * 5000)

    assert hashed == []
    assert wired.commands == []
