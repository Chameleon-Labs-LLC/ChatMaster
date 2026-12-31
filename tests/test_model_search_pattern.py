"""Model search patterns: plain-text fallback for patterns that backtrack."""
import time

import pytest

from app import llm_models
from app.llm_models import _pattern_can_backtrack, _search_regex


@pytest.mark.parametrize("pattern", [
    "(a+)+$", "(a*)*b", "(a|ab)*c", "((ab)+)+", "(?:x+)+y", "(a{1,5})+", "(a?)+",
])
def test_backtracking_patterns_are_detected(pattern):
    assert _pattern_can_backtrack(pattern)


@pytest.mark.parametrize("pattern", [
    "gpt", "claude.*opus", "^gemini-2", "gpt-(4|5)", "(sonnet)+", "o[1-4]-mini",
    r"\(a+\)+", "[()+*]+", "(abc){2}",
])
def test_ordinary_patterns_are_kept(pattern):
    assert not _pattern_can_backtrack(pattern)


def test_backtracking_pattern_is_matched_as_plain_text():
    regex = _search_regex("(a+)+$")
    assert regex.pattern == r"\(a\+\)\+\$"
    start = time.monotonic()
    assert regex.search("a" * 60 + "!") is None
    assert time.monotonic() - start < 0.5


def test_long_pattern_is_matched_as_plain_text_and_capped():
    regex = _search_regex("x" * 500)
    assert len(regex.pattern) == llm_models._MAX_SEARCH_PATTERN


def test_backreference_is_matched_as_plain_text():
    assert _search_regex(r"(a)\1").pattern == r"\(a\)\\1"


def test_ordinary_regex_still_works():
    regex = _search_regex("claude.*opus")
    assert regex.search("Claude-Opus-5") and not regex.search("gpt-5")


def test_invalid_pattern_returns_none():
    assert _search_regex("(unclosed") is None
