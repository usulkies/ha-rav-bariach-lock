"""The gate in front of every unlock sent from Home Assistant."""
from __future__ import annotations

import importlib

import pytest


@pytest.fixture
def unlock_permitted():
    return importlib.import_module("rbl.unlock_policy").unlock_permitted


def test_a_wrong_code_never_opens_the_door(unlock_permitted):
    assert unlock_permitted(entered_code="0000", configured_code="1234") is False


def test_a_missing_code_never_opens_a_door_that_has_one_configured(unlock_permitted):
    assert unlock_permitted(entered_code=None, configured_code="1234") is False
    assert unlock_permitted(entered_code="", configured_code="1234") is False
