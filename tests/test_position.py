"""Which door position is shown: the cloud's reading or the last command sent."""
from __future__ import annotations

import importlib

import pytest


@pytest.fixture
def position():
    return importlib.import_module("rbl.position")


def reading(locked, info_at):
    return {"locked": locked, "info_at": info_at}


def test_without_a_command_the_cloud_reading_is_shown_as_fact(position):
    assert position.judge(reading(True, 100), None) == (True, False, None)


def test_a_command_outranks_the_lock_info_it_was_sent_after(position):
    command = position.Command(locked=False, mark=100)

    locked, assumed, kept = position.judge(reading(True, 100), command)

    assert (locked, assumed) == (False, True)
    assert kept.locked is False


def test_lock_info_that_appears_after_a_reading_taken_since_the_command_is_news(position):
    command = position.Command(locked=False, mark=100)
    _, _, command = position.judge(reading(True, 100), command)

    assert position.judge(reading(True, 101), command) == (True, False, None)


def test_newer_info_first_seen_after_the_command_that_contradicts_it_leaves_the_position_unknown(position):
    # It may have reached the cloud just before the command or just after it.
    command = position.Command(locked=False, mark=100)

    locked, assumed, kept = position.judge(reading(True, 200), command)

    assert (locked, assumed) == (None, True)
    assert kept is not None


def test_that_uncertainty_does_not_fade_while_the_same_info_keeps_coming(position):
    command = position.Command(locked=False, mark=100)
    _, _, command = position.judge(reading(True, 200), command)

    assert position.judge(reading(True, 200), command)[:2] == (None, True)


def test_newer_info_first_seen_after_the_command_that_agrees_with_it_confirms_it(position):
    command = position.Command(locked=True, mark=100)

    assert position.judge(reading(True, 200), command) == (True, False, None)


def test_a_reading_that_overlapped_the_command_cannot_date_later_info(position):
    command = position.Command(locked=False, mark=100)
    _, _, command = position.judge(reading(True, 100), command, taken_after=False)

    # Had the overlapping reading set the reference point, this would pass for news.
    assert position.judge(reading(True, 150), command)[:2] == (None, True)


def test_a_reading_without_a_stamp_neither_erases_nor_overrules_the_command(position):
    command = position.Command(locked=False, mark=100)

    locked, assumed, kept = position.judge(reading(True, None), command)

    assert (locked, assumed) == (None, True)
    assert kept == command
    assert position.judge(reading(False, None), command)[:2] == (False, True)


def test_a_stamp_that_goes_backwards_is_not_evidence_either_way(position):
    command = position.Command(locked=True, mark=100)
    _, _, command = position.judge(reading(False, 100), command)

    assert position.judge(reading(False, 50), command)[:2] == (None, True)


def test_a_command_sent_when_no_stamp_was_known_is_still_the_latest_wish(position):
    command = position.Command(locked=False, mark=None)

    assert position.judge(reading(True, 100), command)[:2] == (None, True)
    assert position.judge(reading(False, 100), command)[:2] == (False, True)


def test_a_stored_command_comes_back_as_it_was_saved(position):
    for command in (
        position.Command(locked=False, mark=100, floor=120),
        position.Command(locked=True, mark=None),
    ):
        assert position.Command.from_stored(command.as_stored()) == command


@pytest.mark.parametrize(
    "stored",
    [
        None,
        {},
        "unlocked",
        {"locked": "no", "mark": 100, "floor": None},
        {"locked": False, "mark": "100", "floor": None},
        {"locked": False, "mark": True, "floor": None},
        {"locked": False, "mark": 100, "floor": "x"},
        {"mark": 100, "floor": None},
    ],
)
def test_anything_else_found_in_storage_is_ignored(position, stored):
    assert position.Command.from_stored(stored) is None
