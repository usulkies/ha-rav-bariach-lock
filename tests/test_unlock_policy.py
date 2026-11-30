"""The gate in front of every unlock sent from Home Assistant."""
from __future__ import annotations

import importlib
import itertools

import pytest


@pytest.fixture
def unlock_permitted():
    return importlib.import_module("rbl.unlock_policy").unlock_permitted


def test_a_caller_who_is_not_an_allowed_user_never_opens_the_door(unlock_permitted):
    for code_configured, code_correct in itertools.product((False, True), repeat=2):
        assert unlock_permitted(False, code_configured, code_correct) is False


def test_an_allowed_user_opens_the_door_when_no_code_is_configured(unlock_permitted):
    assert unlock_permitted(caller_allowed=True, code_configured=False, code_correct=False) is True


def test_an_allowed_user_needs_the_right_code_when_one_is_configured(unlock_permitted):
    assert unlock_permitted(caller_allowed=True, code_configured=True, code_correct=False) is False
    assert unlock_permitted(caller_allowed=True, code_configured=True, code_correct=True) is True
