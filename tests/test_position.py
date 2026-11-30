"""Which door position is shown: the cloud's reading or the last command sent."""
from __future__ import annotations

import importlib
import itertools

import pytest


@pytest.fixture
def position():
    return importlib.import_module("rbl.position")


def reading(locked, info_at):
    return {"locked": locked, "info_at": info_at}


def after_command(position, locked, mark, seen_locked=None):
    """Memory as it stands once a command has been accepted."""
    return position.Memory(
        high=mark,
        high_locked=seen_locked if seen_locked is not None else not locked,
        command=position.Command(locked=locked, mark=mark),
    )


def test_without_a_command_the_cloud_reading_is_shown_as_fact(position):
    locked, assumed, memory = position.judge(reading(True, 100), position.Memory())

    assert (locked, assumed) == (True, False)
    assert (memory.high, memory.high_locked) == (100, True)


def test_a_command_outranks_the_lock_info_it_was_sent_after(position):
    memory = after_command(position, locked=False, mark=100)

    assert position.judge(reading(True, 100), memory)[:2] == (False, True)


def test_info_stamped_after_a_reading_taken_since_the_command_is_news(position):
    memory = after_command(position, locked=False, mark=100)
    memory = position.judge(reading(True, 100), memory)[2]

    locked, assumed, memory = position.judge(reading(True, 101), memory)

    assert (locked, assumed) == (True, False)
    assert memory.command is None


def test_newer_info_first_seen_after_the_command_that_contradicts_it_leaves_the_position_unknown(position):
    # It may have reached the cloud just before the command or just after it.
    memory = after_command(position, locked=False, mark=100)

    locked, assumed, memory = position.judge(reading(True, 200), memory)

    assert (locked, assumed) == (None, True)
    assert memory.command is not None
    assert position.judge(reading(True, 200), memory)[:2] == (None, True)


def test_newer_info_first_seen_after_the_command_that_agrees_with_it_is_still_only_assumed(position):
    # The door may have been moved by hand in between and the command may have missed.
    memory = after_command(position, locked=True, mark=100)

    locked, assumed, memory = position.judge(reading(True, 200), memory)

    assert (locked, assumed) == (True, True)
    assert memory.command is not None


def test_a_reading_that_overlapped_the_command_cannot_date_later_info(position):
    memory = after_command(position, locked=False, mark=100)
    memory = position.judge(reading(True, 100), memory, taken_after=False)[2]

    # Had the overlapping reading set the reference point, this would pass for news.
    assert position.judge(reading(True, 150), memory)[:2] == (None, True)


def test_a_reading_without_a_stamp_neither_erases_nor_overrules_the_command(position):
    memory = after_command(position, locked=False, mark=100)

    locked, assumed, kept = position.judge(reading(True, None), memory)

    assert (locked, assumed) == (None, True)
    assert kept == memory
    assert position.judge(reading(False, None), memory)[:2] == (False, True)


def test_a_stamp_that_goes_backwards_is_not_evidence_against_a_command(position):
    memory = after_command(position, locked=True, mark=100)
    memory = position.judge(reading(False, 100), memory)[2]

    assert position.judge(reading(False, 50), memory)[:2] == (None, True)


def test_older_info_cannot_overrule_what_newer_info_already_showed(position):
    memory = position.judge(reading(False, 200), position.Memory())[2]

    locked, assumed, kept = position.judge(reading(True, 100), memory)

    assert (locked, assumed) == (None, True)
    assert kept == memory
    assert position.judge(reading(True, None), memory)[:2] == (None, True)
    assert position.judge(reading(False, None), memory)[:2] == (False, False)


def test_a_cloud_that_never_stamps_its_readings_is_taken_at_its_word(position):
    assert position.judge(reading(True, None), position.Memory())[:2] == (True, False)


def test_a_command_sent_before_any_stamp_was_seen_can_still_be_overtaken(position):
    memory = position.Memory(command=position.Command(locked=False, mark=None))

    locked, assumed, memory = position.judge(reading(True, 100), memory)
    assert (locked, assumed) == (None, True)

    assert position.judge(reading(True, 101), memory)[:2] == (True, False)


def test_showing_a_reading_again_never_changes_the_answer(position):
    stamps = (None, 50, 100, 150)
    commands = [None] + [
        position.Command(locked=locked, mark=mark, floor=floor)
        for locked, mark, floor in itertools.product((True, False, None), stamps, stamps)
        if floor is None or mark is None or floor >= mark
    ]
    for command, high, high_locked, locked, info_at, taken_after in itertools.product(
        commands, stamps, (True, False, None), (True, False, None), stamps, (True, False)
    ):
        memory = position.Memory(high=high, high_locked=high_locked, command=command)
        seen = reading(locked, info_at)

        first = position.judge(seen, memory, taken_after=taken_after)

        assert position.judge(seen, first[2], taken_after=False)[:2] == first[:2]


def test_a_stored_memory_comes_back_as_it_was_saved(position):
    for memory in (
        position.Memory(),
        position.Memory(high=120, high_locked=True),
        position.Memory(
            high=120, high_locked=None, command=position.Command(locked=False, mark=100, floor=120)
        ),
        position.Memory(command=position.Command(locked=True, mark=None)),
    ):
        assert position.Memory.from_stored(memory.as_stored()) == memory


@pytest.mark.parametrize(
    "stored",
    [
        None,
        "unlocked",
        {"high": "100", "high_locked": True, "command": None},
        {"high": True, "high_locked": True, "command": None},
        {"high": 100, "high_locked": "yes", "command": None},
        {"high": 100, "high_locked": True, "command": "open"},
        {"high": 100, "high_locked": True, "command": {"locked": "no", "mark": 100, "floor": None}},
        {"high": 100, "high_locked": True, "command": {"locked": False, "mark": "1", "floor": None}},
        {"high": 100, "high_locked": True, "command": {"locked": False, "mark": 100, "floor": "x"}},
        {"high": 100, "high_locked": True, "command": {}},
        {"high": 100, "high_locked": True, "command": {"mark": 100, "floor": None}},
        {"high": 100, "high_locked": True, "command": {"locked": False}},
    ],
)
def test_anything_unusable_found_in_storage_starts_from_nothing(position, stored):
    assert position.Memory.from_stored(stored) == position.Memory()


def test_two_answers_for_the_same_lock_info_leave_the_position_unknown(position):
    memory = position.judge(reading(False, 200), position.Memory())[2]

    locked, uncertain, memory = position.judge(reading(True, 200), memory)

    assert (locked, uncertain) == (None, True)
    # Neither a repeat nor older info settles it; only newer info does.
    assert position.judge(reading(True, 200), memory)[:2] == (None, True)
    assert position.judge(reading(False, 200), memory)[:2] == (None, True)
    assert position.judge(reading(True, 100), memory)[:2] == (None, True)
    assert position.judge(reading(True, 201), memory)[:2] == (True, False)


def test_a_command_whose_delivery_is_unknown_leaves_the_position_unknown_until_news(position):
    memory = position.Memory(
        high=100, high_locked=True, command=position.Command(locked=None, mark=100)
    )

    for seen in (reading(True, 100), reading(False, 100), reading(False, None)):
        locked, uncertain, memory = position.judge(seen, memory)
        assert (locked, uncertain) == (None, True)

    assert position.judge(reading(False, 150), memory)[:2] == (False, False)


def test_a_command_of_unknown_delivery_survives_storage(position):
    memory = position.Memory(high=100, high_locked=True, command=position.Command(locked=None, mark=100))

    assert position.Memory.from_stored(memory.as_stored()) == memory
