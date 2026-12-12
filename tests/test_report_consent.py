"""Tests for the reporter consent view (app/report_consent.py)."""
from unittest.mock import AsyncMock, MagicMock

from app.report_consent import (
    DISCORD_MESSAGE_LIMIT,
    ReportConsentView,
    build_consent_message,
    public_report_title,
)

WARNING = "This report will be posted PUBLICLY on GitHub, where anyone can read it."


def _interaction(user_id: int) -> MagicMock:
    interaction = MagicMock()
    interaction.user.id = user_id
    interaction.response.send_message = AsyncMock()
    interaction.response.edit_message = AsyncMock()
    return interaction


async def _press(view, button, user_id=1):
    """Run the view's check, then the button, as discord.py would."""
    interaction = _interaction(user_id)
    if await view.interaction_check(interaction):
        await button.callback(interaction)
    return interaction


def test_short_message_has_no_file():
    body = "x" * 300
    text, file = build_consent_message(title="T", category="Error", public_body=body)
    assert file is None
    assert body in text


def test_long_message_attaches_full_text():
    body = "é" * 5000
    text, file = build_consent_message(title="T", category="Error", public_body=body)
    assert len(text) <= DISCORD_MESSAGE_LIMIT
    assert file is not None and file.filename == "public-report.md"
    assert file.fp.read() == body.encode("utf-8")
    assert "T" in text and "Error" in text


def test_message_starts_with_public_warning():
    text, _ = build_consent_message(title="T", category="Error", public_body="b")
    lines = text.split("\n")
    assert lines[0] == WARNING
    assert lines[1] == "Your Discord name and this server's name are not included."


def test_fences_neutralised_and_surrogates_stripped():
    text, _ = build_consent_message(
        title="T", category="C", public_body="a ``` b \ud800 c"
    )
    assert text.count("```") == 2  # only our own opening and closing fence
    assert "\ud800" not in text


def test_fence_escaping_counts_toward_limit():
    # Escaping grows the text (each fence gains two characters); 1,950 chars of
    # fences would fit raw but must spill to the file once escaped.
    body = "```" * 650
    text, file = build_consent_message(title="T", category="C", public_body=body)
    assert len(text) <= DISCORD_MESSAGE_LIMIT
    assert file is not None
    assert file.fp.read() == body.encode("utf-8")


async def test_first_press_wins():
    view = ReportConsentView(owner_id=1)
    await _press(view, view.public_btn)
    second = await _press(view, view.private_btn)
    assert view.choice == "public"
    assert await view.wait_for_choice() == "public"
    second.response.send_message.assert_awaited_once()
    assert second.response.send_message.await_args.kwargs["ephemeral"] is True


async def test_other_user_cannot_press():
    view = ReportConsentView(owner_id=1)
    interaction = await _press(view, view.public_btn, user_id=2)
    assert view.choice is None
    interaction.response.send_message.assert_awaited_once()
    assert interaction.response.send_message.await_args.kwargs["ephemeral"] is True


async def test_timeout_gives_timeout():
    view = ReportConsentView(owner_id=1)
    await view.on_timeout()
    assert await view.wait_for_choice() == "timeout"


async def test_timeout_after_choice_keeps_choice():
    view = ReportConsentView(owner_id=1)
    await _press(view, view.cancel_btn)
    await view.on_timeout()
    assert await view.wait_for_choice() == "cancel"


async def test_buttons_disabled_after_choice():
    view = ReportConsentView(owner_id=1)
    interaction = await _press(view, view.private_btn)
    assert view.choice == "private"
    assert all(child.disabled for child in view.children)
    interaction.response.edit_message.assert_awaited_once_with(view=view)


async def test_button_order_and_labels():
    view = ReportConsentView(owner_id=1)
    assert [c.label for c in view.children] == ["Post publicly", "File privately", "Cancel"]


def test_public_report_title_is_one_capped_line():
    assert public_report_title("a\nb\r\nc") == "a b  c"
    assert public_report_title("x" * 250) == "x" * 200


def test_public_report_title_blank_after_normalising_is_untitled():
    for blank in (None, "", "   ", "\n", " \r\n \n "):
        assert public_report_title(blank) == "Untitled Report"


def test_consent_message_treats_carriage_returns_as_line_breaks():
    # Adversarial pass (R): the title and category are one line each.
    text, _ = build_consent_message(title="Crash\ron\r\nsave", category="Err\ror", public_body="b")
    assert "\r" not in text
    assert "Crash on" in text and "save" in text


# --- CodeRabbit round 1 ---------------------------------------------------------


import pytest  # noqa: E402


@pytest.mark.parametrize("run", [3, 5, 8])
def test_every_backtick_run_is_broken(run):
    body = "a " + "`" * run + " b"
    text, file = build_consent_message(title="T", category="C", public_body=body)
    assert file is None
    inner = text.split("```\n", 1)[1].rsplit("\n```", 1)[0]
    assert "``" not in inner  # no two (so no three) adjacent backticks remain
    assert inner.replace("\u200b", "") == body


def test_long_backtick_run_attachment_is_unchanged():
    body = "`" * 8 + "x" * 2100
    _, file = build_consent_message(title="T", category="C", public_body=body)
    assert file is not None and file.fp.read() == body.encode("utf-8")


def test_unnumbered_preview_says_the_number_is_added():
    from app.report_visibility import build_public_body

    _, _ = build_consent_message(title="T", category="C", public_body="b")
    text, _ = build_consent_message(
        title="T", category="C", public_body=build_public_body(report_id=None, category="error", details="d"),
    )
    assert "report number" in text
    numbered, _ = build_consent_message(
        title="T", category="C", public_body=build_public_body(report_id=7, category="error", details="d"),
    )
    assert "report number" not in numbered
