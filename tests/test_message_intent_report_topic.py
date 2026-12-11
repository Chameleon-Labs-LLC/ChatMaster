"""Tests for software vs non-software report topic classification."""

from app.message_intent import classify_report_topic


def test_classify_report_topic_detects_software_keywords():
    relevance, reason = classify_report_topic(
        "The login screen crashes with an API error after deploy.",
        category="error",
    )
    assert relevance == "software"
    assert "keyword" in reason.lower() or "category" in reason.lower()


def test_classify_report_topic_detects_non_software_school_report():
    relevance, reason = classify_report_topic("I need help with my school report about the civil war.")
    assert relevance == "non_software"
    assert "non-software" in reason or "pattern" in reason.lower()


def test_classify_report_topic_uses_project_hint():
    relevance, reason = classify_report_topic(
        "It breaks on the dashboard after I save settings.",
        project="ChatMaster",
    )
    assert relevance == "software"
    assert "project selected" in reason.lower()