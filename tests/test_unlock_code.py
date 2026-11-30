"""How the optional unlock code is kept and checked."""
from __future__ import annotations

import importlib

import pytest


@pytest.fixture
def unlock_code():
    return importlib.import_module("rbl.unlock_code")


def test_the_saved_form_accepts_the_code_it_was_made_from(unlock_code):
    verifier = unlock_code.make_verifier("4812")

    assert unlock_code.code_matches("4812", verifier) is True


def test_the_saved_form_rejects_any_other_code(unlock_code):
    verifier = unlock_code.make_verifier("4812")

    assert unlock_code.code_matches("4813", verifier) is False
    assert unlock_code.code_matches("", verifier) is False
    assert unlock_code.code_matches(None, verifier) is False


def test_the_saved_form_does_not_contain_the_code(unlock_code):
    assert "48120937" not in unlock_code.make_verifier("48120937")


def test_the_same_code_is_saved_differently_each_time(unlock_code):
    assert unlock_code.make_verifier("4812") != unlock_code.make_verifier("4812")


def test_a_damaged_saved_form_matches_nothing(unlock_code):
    assert unlock_code.code_matches("4812", "not-a-verifier") is False
    assert unlock_code.code_matches("4812", "") is False
