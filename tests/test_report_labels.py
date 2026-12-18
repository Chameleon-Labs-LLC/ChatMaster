"""Report labels: words or codes, and only labels a user may pick (#68)."""
import pytest

from app.github_issues import (
    USER_LABELS, format_label_list, label_choices_text, resolve_label, resolve_labels,
)
from app.tools import ReportCreationRequest


@pytest.mark.parametrize("text, label", [
    ("P3", "P3: Low"), ("low", "P3: Low"), ("low priority", "P3: Low"),
    ("Low  Priority", "P3: Low"), ("priority: high", "P1: High"),
    ("priority P2", "P2: Medium"), ("low-priority", "P3: Low"), ("High-Priority", "P1: High"), ("critical", "P0: Critical"),
    ("p1: high", "P1: High"), ("bug", "bug"), ("Security", "security"),
])
def test_resolves_words_and_codes(text, label):
    assert resolve_label(text) == label


@pytest.mark.parametrize("text", [
    "priority", "urgent priority", "test", "wontfix", "from-discord", "", "made-up",
])
def test_rejects_anything_a_user_may_not_pick(text):
    assert resolve_label(text) is None


def test_resolve_labels_keeps_order_and_drops_repeats_and_unknowns():
    assert resolve_labels(["low priority", "P3", "test", None, 7, "bug"]) == ["P3: Low", "bug"]
    assert resolve_labels(None) == []


def test_chat_report_request_never_carries_an_internal_label():
    assert ReportCreationRequest("p", "error", "t", "d", ["test", "wontfix"]).extra_labels is None
    req = ReportCreationRequest("p", "error", "t", "d", ["high priority", "Security"])
    assert req.extra_labels == ["P1: High", "security"]


def test_the_model_is_told_the_labels():
    text = label_choices_text()
    assert all(label in text for label in USER_LABELS)
    assert "low priority" in text and "low priority" in format_label_list()


def test_a_bare_string_is_one_label_and_other_shapes_carry_none():
    # "security" must survive: it forces a private filing.
    assert resolve_labels("security") == ["security"]
    assert resolve_labels("low priority") == ["P3: Low"]
    assert resolve_labels(5) == [] and resolve_labels({"a": 1}) == []
    assert ReportCreationRequest("p", "error", "t", "d", "Security").extra_labels == ["security"]


def test_legacy_executor_keeps_requested_labels():
    import asyncio
    from app import tools

    req = asyncio.run(tools.execute_tool("create_report", {
        "project": "ChatMaster", "category": "error", "title": "t", "details": "d",
        "extra_labels": ["low priority", "test"],
    }))
    assert req.extra_labels == ["P3: Low"]


def test_dropped_labels_are_logged(caplog):
    with caplog.at_level("INFO", logger="app.github_issues"):
        resolve_labels(["bug", "wontfix", "private report text"])
    assert "left out" in caplog.text and ": 2" in caplog.text
    assert "wontfix" not in caplog.text and "private" not in caplog.text


def test_non_list_labels_are_logged(caplog):
    with caplog.at_level("INFO", logger="app.github_issues"):
        resolve_labels({"a": 1})
    assert "not a list" in caplog.text
