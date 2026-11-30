"""Which door position is shown: the cloud's reading or the last command sent."""
from __future__ import annotations

import importlib

import pytest


@pytest.fixture
def position():
    return importlib.import_module("rbl.position")


def test_without_a_command_the_cloud_reading_is_shown_as_fact(position):
    assert position.shown_position({"locked": True, "info_at": 100}, None) == (True, False)


def test_a_command_outranks_lock_info_the_cloud_already_had_when_it_was_sent(position):
    command = position.Command(locked=False, info_mark=100)

    assert position.shown_position({"locked": True, "info_at": 100}, command) == (False, True)


def test_lock_info_taken_after_the_command_outranks_it(position):
    command = position.Command(locked=False, info_mark=100)

    assert position.shown_position({"locked": True, "info_at": 101}, command) == (True, False)


def test_a_command_that_agrees_with_old_lock_info_is_still_only_assumed(position):
    command = position.Command(locked=True, info_mark=100)

    assert position.shown_position({"locked": True, "info_at": 100}, command) == (True, True)


def test_a_reading_without_an_info_stamp_cannot_be_outranked(position):
    command = position.Command(locked=False, info_mark=100)

    assert position.shown_position({"locked": True, "info_at": None}, command) == (True, False)


def test_a_stored_command_comes_back_as_it_was_saved(position):
    command = position.Command(locked=False, info_mark=100)

    assert position.Command.from_stored(command.as_stored()) == command


@pytest.mark.parametrize(
    "stored",
    [
        None,
        {},
        "unlocked",
        {"locked": "no", "info_mark": 100},
        {"locked": False, "info_mark": "100"},
        {"locked": False, "info_mark": True},
        {"locked": False},
    ],
)
def test_anything_else_found_in_storage_is_ignored(position, stored):
    assert position.Command.from_stored(stored) is None
