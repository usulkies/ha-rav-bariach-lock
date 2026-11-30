"""The gate in front of every unlock sent from Home Assistant."""
from __future__ import annotations

import importlib

import pytest


@pytest.fixture
def unlock_permitted():
    return importlib.import_module("rbl.unlock_policy").unlock_permitted


def test_a_wrong_or_missing_code_never_opens_a_door_that_has_one_configured(unlock_permitted):
    assert unlock_permitted(code_configured=True, code_correct=False) is False
