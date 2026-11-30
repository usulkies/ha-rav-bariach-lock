"""Test harness: a local stand-in for the vendor cloud and an HA-free import of the API client."""
from __future__ import annotations

import asyncio
import base64
import importlib
import itertools
import json
import sys
import time
import types
from pathlib import Path

import aiohttp
import pytest
import pytest_asyncio
from aiohttp import web

# Imported first so the name is bound to this repository; Home Assistant's test
# harness later puts its own config directory, with another `custom_components`, on sys.path.
import custom_components  # noqa: E402,F401

COMPONENT_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "rav_bariach_lock"

# The component's __init__ imports Home Assistant; registering a bare package
# with the same search path lets `api` and `const` load without it.
_pkg = types.ModuleType("rbl")
_pkg.__path__ = [str(COMPONENT_DIR)]
sys.modules.setdefault("rbl", _pkg)


_jwt_serial = itertools.count(1)


def make_jwt(lifetime: int = 2400) -> str:
    def part(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()

    # A serial number keeps tokens issued within the same second distinct, as real ones are.
    serial = next(_jwt_serial)
    return f"{part({'alg': 'HS512'})}.{part({'exp': int(time.time()) + lifetime, 'jti': serial})}.sig"


class FakeCloud:
    """Scriptable replacement for the vendor API, recording every request it receives."""

    def __init__(self) -> None:
        self.hits: dict[str, int] = {}
        self.commands: list[str] = []
        self.login_response: web.Response | None = None
        self.refresh_statuses: list[int] = []
        self.status_responses: list[tuple[int, dict | None]] = []
        self.command_responses: list[tuple[int, dict | None]] = []
        self.hold_first_refresh: asyncio.Event | None = None
        self.hold_refresh: asyncio.Event | None = None
        self.status_delay = 0.0
        self.command_delay = 0.0
        self.status_in_flight = 0
        self.raw_status_body: str | None = None
        self.compress_status = False
        self.refresh_raw_jwt: str | None = None
        self.accept_encodings: list[str | None] = []
        self.max_status_in_flight = 0
        self.refresh_body_status = "success"
        self.refresh_jwt_lifetime = 2400
        self.default_status = {"status": 1, "batteryLevel": 80, "isAvailable": 1}
        self.base_url = ""

    def _count(self, name: str) -> int:
        self.hits[name] = self.hits.get(name, 0) + 1
        return self.hits[name]

    async def login(self, request: web.Request) -> web.Response:
        self._count("login")
        if self.login_response is not None:
            return self.login_response
        payload = await request.json()
        # As the real cloud does: both of these come back as HTTP 400.
        if not payload.get("registrationToken"):
            return web.json_response(
                {"status": "unsuccess", "message": "Registration token is invalid.", "data": ""}, status=400
            )
        if payload.get("password") == "wrong-pass":
            return web.json_response(
                {"status": "unsuccess", "message": "Invalid username or password.", "data": ""}, status=400
            )
        return web.json_response(
            {"status": "success", "message": "", "data": {"userToken": "user-token-1"}},
            headers={"authorization": f"Bearer {make_jwt()}"},
        )

    async def refresh(self, request: web.Request) -> web.Response:
        nth = self._count("refresh")
        if nth == 1 and self.hold_first_refresh is not None:
            await self.hold_first_refresh.wait()
        if self.hold_refresh is not None:
            await self.hold_refresh.wait()
        status = self.refresh_statuses.pop(0) if self.refresh_statuses else 200
        if status != 200:
            return web.json_response({"status": "unsuccess", "message": "nope", "data": ""}, status=status)
        return web.json_response(
            {"status": self.refresh_body_status, "message": "", "data": {}},
            headers={
                "authorization": "Bearer "
                + (self.refresh_raw_jwt or make_jwt(self.refresh_jwt_lifetime))
            },
        )

    async def sync(self, request: web.Request) -> web.Response:
        self._count("sync")
        return web.json_response(
            {
                "status": "success",
                "message": "",
                "data": {"smartLocks": [{"idSmartLock": 7, "name": "Front door", "macId": "AA:BB"}]},
            }
        )

    async def status(self, request: web.Request) -> web.Response:
        self._count("status")
        self.status_in_flight += 1
        self.max_status_in_flight = max(self.max_status_in_flight, self.status_in_flight)
        try:
            if self.status_delay:
                await asyncio.sleep(self.status_delay)
            self.accept_encodings.append(request.headers.get("Accept-Encoding"))
            if self.raw_status_body is not None:
                return web.Response(text=self.raw_status_body, content_type="application/json")
            if self.compress_status:
                import gzip

                body = gzip.compress(json.dumps({"status": "success", "data": dict(self.default_status)}).encode())
                return web.Response(
                    body=body, content_type="application/json", headers={"Content-Encoding": "gzip"}
                )
            scripted = self.status_responses.pop(0) if self.status_responses else (
                200,
                {"status": "success", "message": "", "data": dict(self.default_status)},
            )
            code, body, *rest = scripted
            extra = rest[0] if rest else {}
            if extra.get("delay"):
                await asyncio.sleep(extra["delay"])
            return web.json_response(
                body if body is not None else {}, status=code, headers=extra.get("headers")
            )
        finally:
            self.status_in_flight -= 1

    async def command(self, request: web.Request) -> web.Response:
        self._count("command")
        payload = await request.json()
        self.commands.append(payload.get("operation"))
        if self.command_delay:
            await asyncio.sleep(self.command_delay)
        code, body = self.command_responses.pop(0) if self.command_responses else (
            200,
            {"status": "success", "message": "", "data": ""},
        )
        return web.json_response(body if body is not None else {}, status=code)

    async def elsewhere(self, request: web.Request) -> web.Response:
        self._count("elsewhere")
        return web.json_response({"status": "success", "data": {"userToken": "stolen"}})


@pytest.fixture(autouse=True)
def _allow_loopback_sockets(request):
    # The Home Assistant test plugin blocks sockets by default; the fake cloud listens on loopback.
    if request.config.pluginmanager.hasplugin("socket"):
        request.getfixturevalue("socket_enabled")


@pytest_asyncio.fixture
async def cloud():
    fake = FakeCloud()
    app = web.Application()
    app.router.add_post("/api/mobile/v5/login", fake.login)
    app.router.add_post("/api/mobile/v4/login/user-token", fake.refresh)
    app.router.add_post("/api/mobile/v9/devices/sync", fake.sync)
    app.router.add_post("/api/mobile/v2/smart-lock/rav-bariach-lockapp/get-status", fake.status)
    app.router.add_post("/api/mobile/v1/smart-lock/rav-bariach-lockapp/lock-unlock", fake.command)
    app.router.add_post("/elsewhere", fake.elsewhere)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    fake.base_url = f"http://127.0.0.1:{port}/api/mobile/"
    fake.origin = f"http://127.0.0.1:{port}"
    yield fake
    await runner.cleanup()


@pytest_asyncio.fixture
async def session():
    async with aiohttp.ClientSession() as http:
        yield http


@pytest.fixture
def api_module():
    return importlib.import_module("rbl.api")
