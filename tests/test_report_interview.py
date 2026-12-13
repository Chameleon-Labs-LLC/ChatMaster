import pytest
from app.report_interview import (
    CATEGORY_TEMPLATES,
    get_missing_fields,
    get_next_prompt,
    format_draft_preview,
    format_draft_for_github,
)


def test_category_templates_exist():
    """Verify templates exist for all categories."""
    assert "error" in CATEGORY_TEMPLATES
    assert "suggestion" in CATEGORY_TEMPLATES
    assert "other" in CATEGORY_TEMPLATES


def test_error_template_has_required_fields():
    """Error reports need specific fields."""
    template = CATEGORY_TEMPLATES["error"]
    assert "steps_to_reproduce" in template["fields"]
    assert "expected_behavior" in template["fields"]
    assert "actual_behavior" in template["fields"]


def test_suggestion_template_has_required_fields():
    """Suggestion reports need specific fields."""
    template = CATEGORY_TEMPLATES["suggestion"]
    assert "user_story" in template["fields"]
    assert "use_case" in template["fields"]


def test_get_missing_fields_all_missing():
    """When draft is empty, all fields are missing."""
    draft = {
        "category": "error",
        "title": None,
        "description": None,
        "fields": {},
    }
    missing = get_missing_fields(draft)
    assert "title" in missing
    assert "steps_to_reproduce" in missing


def test_get_missing_fields_some_filled():
    """Filled fields should not be in missing list."""
    draft = {
        "category": "error",
        "title": "Login fails",
        "description": "After password reset",
        "fields": {
            "steps_to_reproduce": ["Step 1"],
            "expected_behavior": "Login works",
        },
    }
    missing = get_missing_fields(draft)
    assert "title" not in missing
    assert "steps_to_reproduce" not in missing
    assert "actual_behavior" in missing  # Still missing


def test_get_missing_fields_suggestion():
    """Suggestion category uses different fields."""
    draft = {
        "category": "suggestion",
        "title": "Add dark mode",
        "description": None,
        "fields": {},
    }
    missing = get_missing_fields(draft)
    assert "use_case" in missing  # Required for suggestions
    assert "steps_to_reproduce" not in missing  # Error-only field


def test_get_next_prompt_asks_for_title_first():
    """Title should be asked first when missing."""
    draft = {"category": "error", "title": None, "description": None, "fields": {}}
    prompt = get_next_prompt(draft)
    assert "title" in prompt.lower()


def test_get_next_prompt_returns_none_when_complete():
    """No prompt when all required fields are filled."""
    draft = {
        "category": "error",
        "title": "Bug",
        "description": "Details",
        "fields": {
            "steps_to_reproduce": ["Step 1"],
            "expected_behavior": "Works",
            "actual_behavior": "Fails",
        },
    }
    prompt = get_next_prompt(draft)
    assert prompt is None


def test_format_draft_preview_includes_title():
    """Preview should show the title."""
    draft = {
        "category": "error",
        "project": "TestProject",
        "title": "Login Bug",
        "description": "Login fails",
        "fields": {},
        "attachments": [],
    }
    preview = format_draft_preview(draft)
    assert "Login Bug" in preview
    assert "TestProject" in preview


def test_format_draft_for_github_includes_reporter():
    """GitHub format should include reporter info."""
    draft = {
        "category": "error",
        "title": "Bug",
        "description": "Description here",
        "fields": {"steps_to_reproduce": ["Step 1", "Step 2"]},
        "attachments": [],
        "contributors": [],
    }
    body = format_draft_for_github(draft, "Alice", "alice#1234")
    assert "Alice" in body
    assert "alice#1234" in body
    assert "Step 1" in body


def test_other_is_no_longer_a_report_category():
    from app.report_interview import REPORT_CATEGORIES, report_category
    from app.tools import ReportCreationRequest

    assert REPORT_CATEGORIES == ("error", "suggestion")
    assert report_category("Error ") == "error"
    for retired in ("other", "", None, "question"):
        assert report_category(retired) == "suggestion"
    assert ReportCreationRequest("P", "other", "t", "d").category == "suggestion"


def test_report_text_with_no_error_or_suggestion_word_has_no_category():
    from app.message_intent import detect_complete_report

    assert detect_complete_report("quick report for ChatMaster: other thoughts on the menu") is None
