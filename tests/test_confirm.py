"""Confirming a door command against fresh readings taken after it."""
from __future__ import annotations

import importlib

import pytest


@pytest.fixture
def wait_for_lock_state():
    return importlib.import_module("rbl.confirm").wait_for_lock_state


async def _no_sleep(_seconds: float) -> None:
    return None


def _reader(readings: list):
    calls = {"n": 0}

    async def read():
        calls["n"] += 1
        return readings.pop(0)

    return read, calls


async def test_stops_reading_once_the_door_reports_the_expected_state(wait_for_lock_state):
    read, calls = _reader(
        [
            {"locked": False, "available": True},
            {"locked": True, "available": True},
            {"locked": True, "available": True},
        ]
    )

    confirmed = await wait_for_lock_state(read, True, (1, 1, 1), sleep=_no_sleep)

    assert confirmed is True
    assert calls["n"] == 2


async def test_is_not_confirmed_when_the_door_never_reaches_the_state(wait_for_lock_state):
    read, calls = _reader([{"locked": False, "available": True}, {"locked": False, "available": True}])

    confirmed = await wait_for_lock_state(read, True, (1, 1), sleep=_no_sleep)

    assert confirmed is False
    assert calls["n"] == 2


async def test_a_reading_from_an_offline_hub_does_not_confirm(wait_for_lock_state):
    read, _ = _reader([{"locked": True, "available": False}, {"locked": True, "available": False}])

    assert await wait_for_lock_state(read, True, (1, 1), sleep=_no_sleep) is False


async def test_failed_reads_do_not_confirm(wait_for_lock_state):
    read, calls = _reader([None, None])

    assert await wait_for_lock_state(read, True, (1, 1), sleep=_no_sleep) is False
    assert calls["n"] == 2


async def test_stops_without_reading_once_a_newer_command_took_over(wait_for_lock_state):
    read, calls = _reader([{"locked": True, "available": True}])

    confirmed = await wait_for_lock_state(
        read, True, (1, 1), sleep=_no_sleep, is_current=lambda: False
    )

    assert confirmed is False
    assert calls["n"] == 0
