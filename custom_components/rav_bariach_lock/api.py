"""DESI cloud client for Rav-Bariach LockApp.

Kept free of Home Assistant imports so it can be tested on its own.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import time
from email.utils import parsedate_to_datetime
from typing import Any, Awaitable, Callable

from aiohttp import (
    ClientConnectorError,
    ClientError,
    ClientSession,
    ClientSSLError,
    ClientTimeout,
)

from .const import (
    API_BASE_URL,
    API_COM_TOKEN,
    API_LOCK_ENDPOINT,
    API_LOGIN_ENDPOINT,
    API_REFRESH_ENDPOINT,
    API_REGISTRATION_TOKEN,
    API_STATUS_ENDPOINT,
    API_SYNC_ENDPOINT,
    DISCOVERY_RESPONSE_LIMIT_BYTES,
    JWT_EXPIRY_BUFFER_SECONDS,
    RATE_LIMIT_COOLDOWN_DEFAULT_SECONDS,
    RATE_LIMIT_COOLDOWN_MAX_SECONDS,
    REQUEST_TIMEOUT_SECONDS,
    RESPONSE_LIMIT_BYTES,
)

_LOGGER = logging.getLogger(__name__)

HEADERS_BASE = {
    "com-token": API_COM_TOKEN,
    "Content-Type": "application/json",
    "User-Agent": "Dart/3.10 (dart:io)",
    "accept": "application/json",
    "accept-language": "he-IL",
    # Replies must arrive uncompressed so their size can be capped before
    # anything is expanded in memory.
    "Accept-Encoding": "identity",
}

OPERATION_LOCK = "CLOSE"
OPERATION_UNLOCK = "OPEN"


class RavBariachError(Exception):
    """Base error. Messages are fixed text: never the server's reply or a credential."""


class RavBariachAuthError(RavBariachError):
    """The cloud definitively rejected the credentials or the stored user token."""


class RavBariachConnectionError(RavBariachError):
    """Transport failure, timeout, redirect, server error or an unusable reply."""


class RavBariachUncertainError(RavBariachConnectionError):
    """The request may have reached the cloud; whether it was carried out is unknown."""


def _jwt_expiry(token: str) -> int | None:
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        exp = json.loads(base64.urlsafe_b64decode(payload)).get("exp")
    except (ValueError, AttributeError, RecursionError):
        return None
    return exp if isinstance(exp, int) and not isinstance(exp, bool) else None


def _jwt_from_headers(headers: Any) -> str | None:
    # The vendor has been seen putting extra words before the token, so take the last one.
    words = str(headers.get("authorization", "")).split()
    if not words or _jwt_expiry(words[-1]) is None:
        return None
    return words[-1]


def _jwt_is_fresh(token: str) -> bool:
    exp = _jwt_expiry(token)
    return exp is not None and time.time() < exp - JWT_EXPIRY_BUFFER_SECONDS


def _retry_after(headers: Any) -> float:
    """Seconds to stay away after HTTP 429; the header may be a number or an HTTP date."""
    raw = str(headers.get("Retry-After", "")).strip()
    seconds: float | None = None
    try:
        seconds = float(raw)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(raw).timestamp() - time.time()
        except (TypeError, ValueError):
            seconds = None
    if seconds is None or not math.isfinite(seconds):
        seconds = RATE_LIMIT_COOLDOWN_DEFAULT_SECONDS
    return min(max(seconds, 1.0), RATE_LIMIT_COOLDOWN_MAX_SECONDS)


def _os_reason(err: ClientConnectorError) -> str:
    """The operating system's reason for a failed connection; never anything from the cloud."""
    try:
        os_error = err.os_error
    except AttributeError:  # some aiohttp releases leave it unset on a few subclasses
        return "no further detail"
    reason = getattr(os_error, "strerror", None)
    return reason if isinstance(reason, str) and reason else type(os_error).__name__


def _device_info(device_id: str) -> dict:
    return {
        "isPhysicalDevice": "true",
        "systemVersion": "15",
        "model": "Seeker",
        "operatingSystem": "android",
        "manufacturer": "Solana Mobile Inc.",
        "deviceId": device_id,
        "appVersion": "1.1.32+671",
    }


def parse_status(raw: Any) -> dict[str, Any]:
    """Turn a get-status payload into known values; anything unexpected becomes unknown."""
    if not isinstance(raw, dict):
        raw = {}

    locked: bool | None = None
    state = raw.get("status")
    if not isinstance(state, bool) and state in (0, 1, "0", "1"):
        locked = int(state) == 1

    battery: int | None = None
    level = raw.get("batteryLevel")
    if isinstance(level, int) and not isinstance(level, bool) and 0 <= level <= 100:
        battery = level

    info_at: int | None = None
    stamp = raw.get("lastInfoDatetime")
    if isinstance(stamp, int) and not isinstance(stamp, bool) and stamp > 0:
        info_at = stamp

    return {
        "locked": locked,
        "battery": battery,
        "available": raw.get("isAvailable") == 1,
        "info_at": info_at,
    }


class RavBariachAPI:
    """Async client for the endpoints the LockApp mobile app uses.

    The password is used once, in `login`, and is not kept. Normal operation
    runs on the long-lived user token; if the cloud rejects it the caller must
    send the owner through re-authentication.
    """

    def __init__(
        self,
        device_id: str,
        user_token: str | None = None,
        lock_id: int | None = None,
        base_url: str = API_BASE_URL,
        request_timeout: float = REQUEST_TIMEOUT_SECONDS,
        command_admission_timeout: float = REQUEST_TIMEOUT_SECONDS,
        ipv4_session: Callable[[], ClientSession] | None = None,
    ) -> None:
        self._device_id = device_id
        self._user_token = user_token
        self._lock_id = lock_id
        self._base_url = base_url
        self._request_timeout = request_timeout
        self._command_admission_timeout = command_admission_timeout
        self._ipv4_session = ipv4_session
        self._jwt: str | None = None
        self._rate_limited_until = 0.0
        self._auth_lock = asyncio.Lock()
        # Held from before authentication until the reply, so two commands for
        # the same door can never overtake each other on the way to the cloud.
        self._command_lock = asyncio.Lock()
        self._closed = False

    @property
    def user_token(self) -> str | None:
        return self._user_token

    async def _post(
        self,
        session: ClientSession,
        endpoint: str,
        payload: dict,
        operation: str,
        *,
        before_send: Callable[[], Awaitable[None]] | None = None,
        **options: Any,
    ) -> tuple[Any, dict]:
        """One request, with a single deadline covering every attempt.

        `before_send` runs immediately before each attempt and may raise to
        stop it, so a command is never sent on a permission that was only
        checked before an earlier, failed attempt.
        """
        deadline = asyncio.get_running_loop().time() + self._request_timeout
        try:
            if before_send is not None:
                await before_send()
            return await self._exchange(session, endpoint, payload, operation, deadline, **options)
        except ClientSSLError as err:
            # A TLS failure is not an address-family problem; do not try again.
            raise RavBariachConnectionError(f"{operation}: secure connection failed") from err
        except ClientConnectorError as first:
            # No connection was made, so nothing was sent and trying again
            # cannot repeat a command. The cloud publishes IPv6 addresses, and
            # a host with no IPv6 route fails here; the second try is IPv4-only.
            fallback = self._ipv4_session() if self._ipv4_session is not None else None
            if fallback is None or fallback is session:
                raise RavBariachConnectionError(
                    f"{operation}: could not connect ({_os_reason(first)})"
                ) from first
        if before_send is not None:
            await before_send()
        try:
            return await self._exchange(fallback, endpoint, payload, operation, deadline, **options)
        except ClientSSLError as err:
            raise RavBariachConnectionError(f"{operation}: secure connection failed") from err
        except ClientConnectorError as second:
            raise RavBariachConnectionError(
                f"{operation}: could not connect ({_os_reason(second)})"
            ) from second

    async def _exchange(
        self,
        session: ClientSession,
        endpoint: str,
        payload: dict,
        operation: str,
        deadline: float,
        *,
        jwt: str | None = None,
        rejection_statuses: tuple[int, ...] = (401, 403),
        size_limit: int = RESPONSE_LIMIT_BYTES,
    ) -> tuple[Any, dict]:
        if time.monotonic() < self._rate_limited_until:
            raise RavBariachConnectionError(f"{operation}: waiting out the cloud's rate limit")
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise RavBariachConnectionError(f"{operation}: out of time")
        headers = dict(HEADERS_BASE)
        if jwt:
            headers["authorization"] = f"Bearer {jwt}"
        try:
            # Redirects are refused: the body carries the password or the user token.
            async with session.post(
                f"{self._base_url}{endpoint}",
                json=payload,
                headers=headers,
                allow_redirects=False,
                auto_decompress=False,
                timeout=ClientTimeout(total=remaining),
            ) as resp:
                if resp.status in rejection_statuses:
                    raise RavBariachAuthError(f"{operation}: rejected by the cloud")
                if resp.status == 429:
                    # Never shortened: an overlapping reply may ask for less time.
                    self._rate_limited_until = max(
                        self._rate_limited_until, time.monotonic() + _retry_after(resp.headers)
                    )
                    raise RavBariachConnectionError(f"{operation}: rate limited by the cloud")
                if 400 <= resp.status < 500:
                    raise RavBariachConnectionError(f"{operation}: HTTP {resp.status}")
                if resp.status != 200:
                    # Not a refusal and not the answer this client knows.
                    raise RavBariachUncertainError(f"{operation}: HTTP {resp.status}")
                # From here the cloud has answered 200, so it acted on the request.
                if resp.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise RavBariachUncertainError(f"{operation}: compressed reply refused")
                raw = bytearray()
                async for chunk in resp.content.iter_chunked(8192):
                    raw += chunk
                    if len(raw) > size_limit:
                        raise RavBariachUncertainError(f"{operation}: reply too large")
                try:
                    body = json.loads(raw)
                except (ValueError, RecursionError) as err:
                    raise RavBariachUncertainError(f"{operation}: unreadable reply") from err
                return resp.headers, body if isinstance(body, dict) else {}
        except ClientConnectorError:
            raise
        except (ClientError, asyncio.TimeoutError) as err:
            # Past the connection, the request may already be on its way.
            raise RavBariachUncertainError(f"{operation}: {type(err).__name__}") from err

    async def login(self, session: ClientSession, email: str, password: str) -> None:
        """Interactive sign-in. Obtains the user token; the password is not stored."""
        headers, body = await self._post(
            session,
            API_LOGIN_ENDPOINT,
            {
                "userLoginText": email,
                "password": password,
                "userToken": "",
                "application": 4,
                "registrationToken": API_REGISTRATION_TOKEN,
                "deviceInfo": _device_info(self._device_id),
            },
            "login",
            # The cloud answers a wrong email or password with HTTP 400.
            rejection_statuses=(400, 401, 403),
        )
        data = body.get("data")
        user_token = data.get("userToken") if isinstance(data, dict) else None
        jwt = _jwt_from_headers(headers)
        if body.get("status") != "success" or not isinstance(user_token, str) or not user_token or not jwt:
            raise RavBariachAuthError("login: credentials not accepted")
        self._user_token = user_token
        self._jwt = jwt

    async def _session_jwt(self, session: ClientSession, *, rejected: str | None = None) -> str:
        """Return a usable session token, refreshing it when needed.

        `rejected` names a token the cloud just refused. If another caller has
        already replaced it, the replacement is used rather than refreshing again.
        """
        async with self._auth_lock:
            if self._jwt and self._jwt != rejected and _jwt_is_fresh(self._jwt):
                return self._jwt
            if not self._user_token:
                raise RavBariachAuthError("no user token stored")
            headers, body = await self._post(
                session,
                API_REFRESH_ENDPOINT,
                {
                    "userToken": self._user_token,
                    "application": 4,
                    # The cloud answers 500 without this key and 403 without deviceInfo.
                    "registrationToken": "",
                    "deviceInfo": _device_info(self._device_id),
                },
                "token refresh",
            )
            jwt = _jwt_from_headers(headers)
            if body.get("status") != "success" or not jwt or not _jwt_is_fresh(jwt):
                raise RavBariachConnectionError("token refresh: no usable session token in reply")
            self._jwt = jwt
            return jwt

    async def get_smart_locks(self, session: ClientSession) -> list[dict[str, Any]]:
        """Locks on the account, as {"id": int, "name": str, "mac": str}."""
        jwt = await self._session_jwt(session)
        _, body = await self._post(
            session,
            API_SYNC_ENDPOINT,
            # An explicit empty list asks for the full device list rather than a delta.
            {"userToken": self._user_token, "devices": []},
            "device discovery",
            jwt=jwt,
            size_limit=DISCOVERY_RESPONSE_LIMIT_BYTES,
        )
        data = body.get("data")
        entries = data.get("smartLocks") if isinstance(data, dict) else None
        locks = []
        for entry in entries if isinstance(entries, list) else []:
            lock_id = entry.get("idSmartLock") if isinstance(entry, dict) else None
            if not isinstance(lock_id, int) or isinstance(lock_id, bool):
                continue
            name = entry.get("name")
            mac = entry.get("macId")
            locks.append(
                {
                    "id": lock_id,
                    "name": name if isinstance(name, str) and name else f"Lock {lock_id}",
                    "mac": mac if isinstance(mac, str) else "",
                }
            )
        return locks

    async def lock(
        self,
        session: ClientSession,
        accepted: Callable[[], None] | None = None,
        unsure: Callable[[], None] | None = None,
    ) -> None:
        """Send a lock.

        `accepted` is called once the cloud has accepted it, `unsure` when it
        may have been delivered but no usable answer came back. Either runs
        before any later command can start, so outcomes are seen in order.
        """
        await self._command(session, OPERATION_LOCK, None, accepted, unsure)

    async def unlock(
        self,
        session: ClientSession,
        guard: Callable[[], Awaitable[bool]] | None = None,
        accepted: Callable[[], None] | None = None,
        unsure: Callable[[], None] | None = None,
    ) -> None:
        """Send an unlock. `guard` is asked once more just before it goes out,
        after any wait for an earlier command or a new session token."""
        await self._command(session, OPERATION_UNLOCK, guard, accepted, unsure)

    async def async_close(self) -> None:
        """Refuse further door commands and wait for the one in flight."""
        self._closed = True
        async with self._command_lock:
            pass

    async def _command(
        self,
        session: ClientSession,
        operation: str,
        guard: Callable[[], Awaitable[bool]] | None = None,
        accepted: Callable[[], None] | None = None,
        unsure: Callable[[], None] | None = None,
    ) -> None:
        # A command that cannot start promptly is dropped, never sent late.
        try:
            async with asyncio.timeout(self._command_admission_timeout):
                await self._command_lock.acquire()
        except TimeoutError as err:
            raise RavBariachConnectionError(
                "lock command: another command is still in progress"
            ) from err
        try:
            if self._closed:
                raise RavBariachConnectionError("lock command: this client has been closed")
            jwt = await self._session_jwt(session)
            may_have_left = False

            async def check_guard() -> None:
                nonlocal may_have_left
                # Each attempt starts over: an earlier one that never connected sent nothing.
                may_have_left = False
                if guard is not None and not await guard():
                    raise RavBariachError("lock command: no longer permitted")
                may_have_left = True

            try:
                _, body = await self._post(
                    session,
                    API_LOCK_ENDPOINT,
                    {"userToken": self._user_token, "idSmartLock": self._lock_id, "operation": operation},
                    "lock command",
                    jwt=jwt,
                    before_send=check_guard,
                )
                reply = body.get("status")
                if reply == "unsuccess":
                    raise RavBariachConnectionError("lock command: not accepted by the cloud")
                if reply != "success":
                    # Only the cloud's own refusal counts as one.
                    raise RavBariachUncertainError("lock command: unrecognised reply")
            except RavBariachAuthError:
                # A door command is never replayed; the next call gets a fresh session.
                if self._jwt == jwt:
                    self._jwt = None
                raise
            except (RavBariachUncertainError, asyncio.CancelledError):
                if may_have_left and unsure is not None:
                    unsure()
                raise
            if accepted is not None:
                accepted()
        finally:
            self._command_lock.release()

    async def get_status(self, session: ClientSession) -> dict[str, Any]:
        """{"locked": bool | None, "battery": int | None, "available": bool, "info_at": int | None}"""
        payload = {"userToken": self._user_token, "idSmartLock": self._lock_id}
        jwt = await self._session_jwt(session)
        try:
            _, body = await self._post(session, API_STATUS_ENDPOINT, payload, "status", jwt=jwt)
        except RavBariachAuthError:
            # Reads are safe to repeat: the session token may simply have been revoked early.
            jwt = await self._session_jwt(session, rejected=jwt)
            _, body = await self._post(session, API_STATUS_ENDPOINT, payload, "status", jwt=jwt)
        if body.get("status") != "success":
            raise RavBariachConnectionError("status: not accepted by the cloud")
        return parse_status(body.get("data"))
