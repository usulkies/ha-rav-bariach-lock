"""Confirming a door command against what the cloud reports afterwards."""
from __future__ import annotations

import importlib

import pytest


@pytest.fixture
def confirm_module():
    return importlib.import_module("rbl.confirm")


async def _no_sleep(_seconds: float) -> None:
    return None


def _reader(readings: list):
    calls = {"n": 0}

    async def fetch():
        calls["n"] += 1
        item = readings.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return fetch, calls


async def test_stops_polling_once_the_door_reports_the_expected_state(confirm_module):
    fetch, calls = _reader(
        [
            {"locked": False, "available": True},
            {"locked": True, "available": True},
            {"locked": True, "available": True},
        ]
    )

    result = await confirm_module.wait_for_lock_state(fetch, True, (1, 1, 1), sleep=_no_sleep)

    assert result == {"locked": True, "available": True}
    assert calls["n"] == 2


async def test_returns_the_last_reading_when_the_door_never_reaches_the_state(confirm_module):
    fetch, calls = _reader([{"locked": False, "available": True}, {"locked": False, "available": True}])

    result = await confirm_module.wait_for_lock_state(fetch, True, (1, 1), sleep=_no_sleep)

    assert result == {"locked": False, "available": True}
    assert calls["n"] == 2


async def test_a_reading_from_an_offline_hub_does_not_confirm(confirm_module):
    fetch, calls = _reader([{"locked": True, "available": False}, {"locked": True, "available": False}])

    result = await confirm_module.wait_for_lock_state(fetch, True, (1, 1), sleep=_no_sleep)

    assert calls["n"] == 2
    assert result == {"locked": True, "available": False}


async def test_reports_nothing_when_every_read_fails(confirm_module):
    fetch, _ = _reader([RuntimeError("down"), RuntimeError("down")])

    result = await confirm_module.wait_for_lock_state(fetch, True, (1, 1), sleep=_no_sleep)

    assert result is None
