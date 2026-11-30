"""Behaviour of the cloud client that door safety and credential safety depend on."""
from __future__ import annotations

import asyncio

import pytest
from aiohttp import web

from conftest import make_jwt as conftest_jwt


def _client(api_module, cloud, **kwargs):
    kwargs.setdefault("device_id", "device-1")
    kwargs.setdefault("user_token", "user-token-1")
    kwargs.setdefault("lock_id", 7)
    return api_module.RavBariachAPI(base_url=cloud.base_url, **kwargs)


def test_status_is_locked_only_for_the_documented_value(api_module):
    parse = api_module.parse_status
    assert parse({"status": 1, "isAvailable": 1})["locked"] is True
    assert parse({"status": 0, "isAvailable": 1})["locked"] is False
    assert parse({"status": 2, "isAvailable": 1})["locked"] is None
    assert parse({"isAvailable": 1})["locked"] is None
    assert parse({"status": "garbage", "isAvailable": 1})["locked"] is None


def test_lock_info_stamp_is_kept_only_when_it_is_a_positive_whole_number(api_module):
    parse = api_module.parse_status
    assert parse({"status": 1, "lastInfoDatetime": 1796034270295})["info_at"] == 1796034270295
    for unusable in (None, "1796034270295", True, 0, -5, 1.5):
        assert parse({"status": 1, "lastInfoDatetime": unusable})["info_at"] is None
    assert parse({"status": 1})["info_at"] is None


def test_battery_outside_percentage_range_is_unknown(api_module):
    parse = api_module.parse_status
    assert parse({"status": 1, "batteryLevel": 82})["battery"] == 82
    assert parse({"status": 1, "batteryLevel": 250})["battery"] is None
    assert parse({"status": 1, "batteryLevel": "full"})["battery"] is None


async def test_login_yields_token_without_retaining_password(api_module, cloud, session):
    api = _client(api_module, cloud, user_token=None, lock_id=None)

    await api.login(session, "owner@example.com", "s3cret-pass")

    assert api.user_token == "user-token-1"
    assert "s3cret-pass" not in repr(vars(api))


async def test_login_does_not_follow_redirects(api_module, cloud, session):
    cloud.login_response = web.Response(status=307, headers={"Location": f"{cloud.origin}/elsewhere"})
    api = _client(api_module, cloud, user_token=None, lock_id=None)

    with pytest.raises(api_module.RavBariachConnectionError):
        await api.login(session, "owner@example.com", "s3cret-pass")

    assert cloud.hits.get("elsewhere", 0) == 0


async def test_rejected_user_token_asks_for_reauth_without_password_login(api_module, cloud, session):
    cloud.refresh_statuses = [403]
    api = _client(api_module, cloud)

    with pytest.raises(api_module.RavBariachAuthError):
        await api.get_status(session)

    assert cloud.hits.get("login", 0) == 0


async def test_cloud_outage_during_refresh_is_not_an_auth_failure(api_module, cloud, session):
    cloud.refresh_statuses = [500]
    api = _client(api_module, cloud)

    with pytest.raises(api_module.RavBariachConnectionError):
        await api.get_status(session)


async def test_status_read_is_retried_once_after_session_rejection(api_module, cloud, session):
    cloud.status_responses = [(403, None)]
    api = _client(api_module, cloud)

    status = await api.get_status(session)

    assert status == {"locked": True, "battery": 80, "available": True, "info_at": None}
    assert cloud.hits["status"] == 2
    assert cloud.hits["refresh"] == 2


async def test_rejected_command_is_never_replayed(api_module, cloud, session):
    cloud.command_responses = [(403, None)]
    api = _client(api_module, cloud)

    with pytest.raises(api_module.RavBariachAuthError):
        await api.unlock(session)

    assert cloud.commands == ["OPEN"]


async def test_commands_reach_the_cloud_in_the_order_they_were_issued(api_module, cloud, session):
    cloud.hold_first_refresh = asyncio.Event()
    api = _client(api_module, cloud)

    unlock = asyncio.create_task(api.unlock(session))
    await asyncio.sleep(0.05)
    lock = asyncio.create_task(api.lock(session))
    await asyncio.sleep(0.05)
    cloud.hold_first_refresh.set()
    await asyncio.gather(unlock, lock)

    assert cloud.commands == ["OPEN", "CLOSE"]


async def test_failed_command_error_does_not_echo_the_server_reply(api_module, cloud, session):
    cloud.command_responses = [(200, {"status": "unsuccess", "message": "token=abc123 leaked", "data": ""})]
    api = _client(api_module, cloud)

    with pytest.raises(api_module.RavBariachError) as raised:
        await api.lock(session)

    assert "abc123" not in str(raised.value)


async def test_failed_status_error_does_not_echo_the_server_reply(api_module, cloud, session):
    cloud.status_responses = [(200, {"status": "unsuccess", "message": "owner@example.com", "data": ""})]
    api = _client(api_module, cloud)

    with pytest.raises(api_module.RavBariachConnectionError) as raised:
        await api.get_status(session)

    assert "owner@example.com" not in str(raised.value)


async def test_stalled_request_fails_within_the_deadline(api_module, cloud, session):
    cloud.status_delay = 2.0
    api = _client(api_module, cloud, request_timeout=0.3)

    with pytest.raises(api_module.RavBariachConnectionError):
        await asyncio.wait_for(api.get_status(session), timeout=1.5)


async def test_discovery_lists_locks_on_the_account(api_module, cloud, session):
    api = _client(api_module, cloud, lock_id=None)

    locks = await api.get_smart_locks(session)

    assert locks == [{"id": 7, "name": "Front door", "mac": "AA:BB"}]


async def test_rate_limited_cloud_is_left_alone_for_the_time_it_asked(api_module, cloud, session):
    cloud.status_responses = [(429, None, {"headers": {"Retry-After": "120"}})]
    api = _client(api_module, cloud)

    with pytest.raises(api_module.RavBariachConnectionError):
        await api.get_status(session)
    with pytest.raises(api_module.RavBariachConnectionError):
        await api.get_status(session)

    assert cloud.hits["status"] == 1


async def test_late_rejection_of_an_old_session_does_not_force_another_refresh(api_module, cloud, session):
    cloud.status_responses = [(403, None), (403, None, {"delay": 0.2})]
    api = _client(api_module, cloud)

    first, second = await asyncio.gather(api.get_status(session), api.get_status(session))

    assert first["locked"] is True and second["locked"] is True
    assert cloud.hits["refresh"] == 2


async def test_refresh_reply_that_declares_failure_is_not_trusted(api_module, cloud, session):
    cloud.refresh_body_status = "unsuccess"
    api = _client(api_module, cloud)

    with pytest.raises(api_module.RavBariachConnectionError):
        await api.get_status(session)

    assert cloud.hits.get("status", 0) == 0


async def test_already_expired_session_token_is_not_accepted(api_module, cloud, session):
    cloud.refresh_jwt_lifetime = -60
    api = _client(api_module, cloud)

    with pytest.raises(api_module.RavBariachConnectionError):
        await api.get_status(session)

    assert cloud.hits.get("status", 0) == 0


async def test_command_stuck_behind_another_gives_up_instead_of_running_late(api_module, cloud, session):
    cloud.command_delay = 0.5
    api = _client(api_module, cloud, command_admission_timeout=0.1)

    running = asyncio.create_task(api.lock(session))
    await asyncio.sleep(0.05)
    with pytest.raises(api_module.RavBariachConnectionError):
        await api.unlock(session)
    await running

    assert cloud.commands == ["CLOSE"]


def test_retry_after_given_as_a_date_is_honoured(api_module):
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime

    when = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=300), usegmt=True)

    assert 280 <= api_module._retry_after({"Retry-After": when}) <= 300


def test_non_finite_retry_after_falls_back_to_the_default_cooldown(api_module):
    assert api_module._retry_after({"Retry-After": "NaN"}) == 60


async def test_a_shorter_rate_limit_does_not_cut_an_active_longer_one(api_module, cloud, session):
    import time

    cloud.status_responses = [
        (429, None, {"headers": {"Retry-After": "120"}}),
        (429, None, {"headers": {"Retry-After": "5"}, "delay": 0.1}),
    ]
    api = _client(api_module, cloud)

    await asyncio.gather(api.get_status(session), api.get_status(session), return_exceptions=True)

    assert api._rate_limited_until - time.monotonic() > 100


async def test_wrong_password_is_reported_as_rejected_credentials(api_module, cloud, session):
    api = _client(api_module, cloud, user_token=None, lock_id=None)

    with pytest.raises(api_module.RavBariachAuthError):
        await api.login(session, "owner@example.com", "wrong-pass")


async def test_oversized_reply_is_refused_instead_of_being_loaded(api_module, cloud, session):
    cloud.status_responses = [(200, {"status": "success", "data": {"padding": "x" * 2_000_000}})]
    api = _client(api_module, cloud)

    with pytest.raises(api_module.RavBariachConnectionError):
        await api.get_status(session)


async def test_absurdly_nested_reply_is_a_connection_error(api_module, cloud, session):
    cloud.raw_status_body = "[" * 100_000 + "]" * 100_000
    api = _client(api_module, cloud)

    with pytest.raises(api_module.RavBariachConnectionError):
        await api.get_status(session)


async def test_command_is_not_sent_when_its_guard_says_no_at_the_last_moment(api_module, cloud, session):
    api = _client(api_module, cloud)

    async def no_longer_allowed() -> bool:
        return False

    with pytest.raises(api_module.RavBariachError):
        await api.unlock(session, guard=no_longer_allowed)

    assert cloud.commands == []


async def test_compressed_reply_is_refused_and_never_asked_for(api_module, cloud, session):
    cloud.compress_status = True
    api = _client(api_module, cloud)

    with pytest.raises(api_module.RavBariachConnectionError):
        await api.get_status(session)

    assert cloud.accept_encodings == ["identity"]


async def test_session_token_with_absurd_nesting_is_a_connection_error(api_module, cloud, session):
    import base64

    payload = base64.urlsafe_b64encode(("[" * 3000 + "]" * 3000).encode()).rstrip(b"=").decode()
    cloud.refresh_raw_jwt = f"aGVhZGVy.{payload}.sig"
    api = _client(api_module, cloud)

    with pytest.raises(api_module.RavBariachConnectionError):
        await api.get_status(session)


class _FixedResolver:
    """Resolves every name to one address, standing in for a family that does or does not work."""

    def __init__(self, address: str, port: int | None = None) -> None:
        self._address = address
        self._port = port

    async def resolve(self, host, port=0, family=0):
        import socket

        return [
            {
                "hostname": host,
                "host": self._address,
                "port": self._port or port,
                "family": socket.AF_INET,
                "proto": 0,
                "flags": socket.AI_NUMERICHOST,
            }
        ]

    async def close(self) -> None:
        return None


def _named(cloud) -> str:
    return cloud.base_url.replace("127.0.0.1", "cloud.test")


def _session(closed_port: bool = False):
    """A session that reaches the fake cloud, or one sent to a port nothing listens on."""
    import aiohttp

    resolver = _FixedResolver("127.0.0.1", port=1 if closed_port else None)
    return aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(resolver=resolver, use_dns_cache=False)
    )


async def test_read_falls_back_to_the_ipv4_session_when_the_first_cannot_connect(api_module, cloud):
    async with _session(closed_port=True) as unreachable, _session() as ipv4:
        api = api_module.RavBariachAPI(
            device_id="device-1",
            user_token="user-token-1",
            lock_id=7,
            base_url=_named(cloud),
            ipv4_session=lambda: ipv4,
        )

        status = await api.get_status(unreachable)

    assert status["locked"] is True


async def test_command_that_could_not_connect_is_sent_once_over_ipv4(api_module, cloud):
    async with _session(closed_port=True) as unreachable, _session() as ipv4:
        api = api_module.RavBariachAPI(
            device_id="device-1",
            user_token="user-token-1",
            lock_id=7,
            base_url=_named(cloud),
            ipv4_session=lambda: ipv4,
        )

        await api.lock(unreachable)

    assert cloud.commands == ["CLOSE"]


async def test_connection_failure_names_the_reason_when_there_is_no_fallback(api_module, cloud):
    async with _session(closed_port=True) as unreachable:
        api = api_module.RavBariachAPI(
            device_id="device-1", user_token="user-token-1", lock_id=7, base_url=_named(cloud)
        )

        with pytest.raises(api_module.RavBariachConnectionError) as raised:
            await api.get_status(unreachable)

    assert "could not connect (Connect call failed" in str(raised.value)


async def test_unlock_is_checked_again_before_the_ipv4_attempt(api_module, cloud):
    answers = [True, False]

    async def allowed_only_the_first_time() -> bool:
        return answers.pop(0)

    async with _session(closed_port=True) as unreachable, _session() as ipv4:
        api = api_module.RavBariachAPI(
            device_id="device-1",
            user_token="user-token-1",
            lock_id=7,
            base_url=_named(cloud),
            ipv4_session=lambda: ipv4,
        )
        await api.get_status(unreachable)  # sign in first, so only the command is under test

        with pytest.raises(api_module.RavBariachError):
            await api.unlock(unreachable, guard=allowed_only_the_first_time)

    assert cloud.commands == []


async def test_both_attempts_share_one_deadline(api_module, cloud):
    import aiohttp

    class SlowThenClosed(_FixedResolver):
        async def resolve(self, host, port=0, family=0):
            await asyncio.sleep(0.3)
            return await super().resolve(host, port, family)

    cloud.status_delay = 0.3
    slow_unreachable = aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(
            resolver=SlowThenClosed("127.0.0.1", port=1), use_dns_cache=False
        )
    )
    async with slow_unreachable, _session() as ipv4:
        api = api_module.RavBariachAPI(
            device_id="device-1",
            user_token="user-token-1",
            lock_id=7,
            base_url=_named(cloud),
            ipv4_session=lambda: ipv4,
            request_timeout=0.45,
        )
        api._jwt = conftest_jwt()

        with pytest.raises(api_module.RavBariachConnectionError):
            await api.get_status(slow_unreachable)


def test_connection_error_without_an_os_reason_still_gets_a_fixed_text(api_module):
    from aiohttp import ClientConnectorError

    class NoReason(ClientConnectorError):
        @property
        def os_error(self):
            raise AttributeError("not set on this aiohttp version")

    assert api_module._os_reason(NoReason.__new__(NoReason)) == "no further detail"


async def test_acceptance_is_reported_before_the_next_command_can_start(api_module, cloud, session):
    api = _client(api_module, cloud)
    seen = []

    await asyncio.gather(
        api.lock(session, accepted=lambda: seen.append(("lock", list(cloud.commands)))),
        api.unlock(session, accepted=lambda: seen.append(("unlock", list(cloud.commands)))),
    )

    assert seen == [("lock", ["CLOSE"]), ("unlock", ["CLOSE", "OPEN"])]


async def test_a_command_the_cloud_did_not_accept_is_not_reported_as_accepted(api_module, cloud, session):
    cloud.command_responses = [(500, None), (200, {"status": "unsuccess", "message": "", "data": ""})]
    api = _client(api_module, cloud)
    seen = []

    for _ in range(2):
        with pytest.raises(api_module.RavBariachError):
            await api.lock(session, accepted=lambda: seen.append("lock"))

    assert seen == []


async def test_closing_the_client_waits_for_the_command_in_flight_and_refuses_later_ones(
    api_module, cloud, session
):
    cloud.command_delay = 0.2
    api = _client(api_module, cloud)
    seen = []
    in_flight = asyncio.create_task(api.lock(session, accepted=lambda: seen.append("lock")))
    await asyncio.sleep(0.05)

    await api.async_close()

    assert seen == ["lock"]
    await in_flight
    with pytest.raises(api_module.RavBariachError):
        await api.unlock(session)
    assert cloud.commands == ["CLOSE"]


async def _send_lock(api, session, api_module):
    seen = []
    with pytest.raises(api_module.RavBariachError):
        await api.lock(
            session, accepted=lambda: seen.append("accepted"), unsure=lambda: seen.append("unsure")
        )
    return seen


async def test_a_command_with_no_reply_is_reported_as_possibly_delivered(api_module, cloud, session):
    cloud.command_delay = 0.5
    api = _client(api_module, cloud, request_timeout=0.1)

    assert await _send_lock(api, session, api_module) == ["unsure"]
    assert cloud.commands == ["CLOSE"]


@pytest.mark.parametrize(
    "reply",
    [
        (500, None),
        (502, None),
        (200, {}),
        (200, {"state": "success"}),
        (200, {"status": "ok", "message": "", "data": ""}),
        (202, {"status": "success", "message": "", "data": ""}),
        (204, None),
        (302, None),
    ],
)
async def test_a_reply_that_neither_accepts_nor_refuses_is_reported_as_possibly_delivered(
    api_module, cloud, session, reply
):
    cloud.command_responses = [reply]
    api = _client(api_module, cloud)

    assert await _send_lock(api, session, api_module) == ["unsure"]


@pytest.mark.parametrize(
    "reply",
    [
        (400, None),
        (403, None),
        (404, None),
        (429, None),
        (200, {"status": "unsuccess", "message": "", "data": ""}),
    ],
)
async def test_a_command_the_cloud_turned_down_is_not_reported_as_possibly_delivered(
    api_module, cloud, session, reply
):
    cloud.command_responses = [reply]
    api = _client(api_module, cloud)

    assert await _send_lock(api, session, api_module) == []


async def test_a_command_that_never_left_is_not_reported_as_possibly_delivered(api_module, cloud, session):
    seen = []

    async def refuse() -> bool:
        return False

    api = _client(api_module, cloud)
    with pytest.raises(api_module.RavBariachError):
        await api.unlock(session, refuse, unsure=lambda: seen.append("unsure"))
    unreachable = api_module.RavBariachAPI(
        device_id="device-1", user_token="user-token-1", lock_id=7, base_url="http://127.0.0.1:1/api/mobile/"
    )
    unreachable._jwt = conftest_jwt()
    with pytest.raises(api_module.RavBariachError):
        await unreachable.lock(session, unsure=lambda: seen.append("unsure"))

    assert seen == []
    assert cloud.commands == []


async def test_a_command_cancelled_while_it_is_out_is_reported_as_possibly_delivered(
    api_module, cloud, session
):
    cloud.command_delay = 0.5
    api = _client(api_module, cloud)
    seen = []
    call = asyncio.create_task(api.lock(session, unsure=lambda: seen.append("unsure")))
    await asyncio.sleep(0.1)

    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    assert seen == ["unsure"]


async def test_a_command_cancelled_before_it_is_sent_is_not_reported_as_possibly_delivered(
    api_module, cloud, session
):
    api = _client(api_module, cloud)
    seen = []

    async def slow_guard() -> bool:
        await asyncio.sleep(0.5)
        return True

    call = asyncio.create_task(api.unlock(session, slow_guard, unsure=lambda: seen.append("unsure")))
    await asyncio.sleep(0.1)

    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    assert seen == []
    assert cloud.commands == []


async def test_a_command_cancelled_before_the_ipv4_attempt_is_not_reported_as_possibly_delivered(
    api_module, cloud
):
    seen = []
    asked = []
    second_guard_running = asyncio.Event()

    async def held_the_second_time() -> bool:
        asked.append(None)
        if len(asked) == 2:
            second_guard_running.set()
            await asyncio.Event().wait()
        return True

    async with _session(closed_port=True) as unreachable, _session() as ipv4:
        api = api_module.RavBariachAPI(
            device_id="device-1",
            user_token="user-token-1",
            lock_id=7,
            base_url=_named(cloud),
            ipv4_session=lambda: ipv4,
        )
        api._jwt = conftest_jwt()
        call = asyncio.create_task(
            api.unlock(unreachable, held_the_second_time, unsure=lambda: seen.append("unsure"))
        )
        await asyncio.wait_for(second_guard_running.wait(), 5)

        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call

    assert len(asked) == 2
    assert seen == []
    assert cloud.commands == []
