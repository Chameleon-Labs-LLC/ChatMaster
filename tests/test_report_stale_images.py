"""Images staged earlier in a chat go on a new report only when the report
request points back at one (private tracker issue 162; issue #39 kept)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.discord_client as dc
from app.attachment_memory import (
    report_excludes_attachment, report_offers_attachment, report_references_attachment,
)

ME, OTHER = 200, 201


def _att(i, name="shot.png"):
    return SimpleNamespace(id=i, filename=name, content_type="image/png", size=10,
                           url=f"https://cdn.example/{i}/{name}")


@pytest.mark.parametrize("request_text", [
    "I want to report a bug in ChatMaster: the /ping reply is slow.",
    "file a bug: help text has a typo",
    "report an error, the bot crashed",
    "Please submit a suggestion for dark mode",
    # Council review: a bug about images, or an explicit exclusion, is not a
    # reference to earlier images.
    "report a bug in ChatMaster: images do not load",
    "the image doesn't load in the preview",
    "report a bug in ChatMaster: do not include screenshots",
    "report it without the screenshot",
    "",
])
def test_unrelated_request_does_not_point_back(request_text):
    assert report_references_attachment(request_text) is False


@pytest.mark.parametrize("request_text", [
    "can you file this as a bug?",          # issue #39
    "please report it",
    "file that for me",
    "file a bug about it",
    "report a bug, see the screenshot above",
    "my picture shows the crash, file a bug",
    "bug: the image I sent shows the error",
    "attach these to a bug report",
])
def test_request_that_points_back(request_text):
    assert report_references_attachment(request_text) is True


NOW = 10_000.0
UNRELATED = "I want to report a bug in ChatMaster: the /ping reply is slow."


def _session(**kw):
    s = dc._Session(channel_id=100)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def _ids(atts):
    return [a.id for a in atts]


def test_quick_report_leaves_an_unrelated_earlier_screenshot_off():
    # Outside report mode ("quick error for CM ..."): the report begins now.
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60)
    assert s.report_images(ME, UNRELATED, now=NOW) == []


def test_report_mode_leaves_an_unrelated_earlier_screenshot_off():
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60)
    s.add_report_attachments([_att(2)], author_id=ME, now=NOW - 20)  # during it
    assert _ids(s.report_images(ME, UNRELATED, now=NOW)) == [2]


def test_text_pointing_back_brings_earlier_images():
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60)
    text = UNRELATED + "\n\nsee the screenshot above"
    assert _ids(s.report_images(ME, text, now=NOW)) == [1]


def test_offered_image_survives_a_later_report_start():
    # Council review: "can you file this?" with a screenshot is not a report
    # start; the clarification that follows is. The screenshot stays.
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60,
                             offered=report_offers_attachment("can you file this as a bug?"))
    s.in_report, s.report_started_at = True, NOW - 30
    assert _ids(s.report_images(ME, "bug for CM: the Save button crashes", now=NOW)) == [1]


def test_window_and_author_still_apply():
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME,
                             now=NOW - dc.REPORT_ATTACHMENT_WINDOW_SECONDS - 1, offered=True)
    s.add_report_attachments([_att(2)], author_id=OTHER, now=NOW - 10, offered=True)
    assert s.report_images(ME, "file this", now=NOW) == []
    assert _ids(s.report_images(OTHER, "file this", now=NOW)) == [2]


def test_dropping_images_forgets_their_offer():
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME, offered=True)
    s.add_report_attachments([_att(2)], author_id=OTHER, offered=True)
    s.end_report(ME)
    assert s.report_offered == {2}
    s.drop_report_attachments()
    assert s.report_offered == set() and s.report_attachments == []


def test_end_report_still_drops_only_that_author():
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME)
    s.add_report_attachments([_att(2)], author_id=OTHER)
    s.in_report = True
    s.end_report(ME)
    assert s.in_report is False
    assert _ids(s.staged_report_attachments(OTHER)) == [2]
    assert s.staged_report_attachments(ME) == []


# ------------------------------------------------ council review, round 2


@pytest.mark.parametrize("text, offered", [
    ("can you file this as a bug?", True),
    ("report these please", True),
    ("attach this to the report", True),
    ("What does this screenshot say?", False),   # a reference, not an offer
    ("Can you explain this image?", False),
    ("add this to my shopping list", False),
    ("file this, but don't include the screenshot", False),
])
def test_offer_needs_a_filing_request(text, offered):
    assert report_offers_attachment(text) is offered


def test_image_discussed_in_chat_stays_off_a_later_report():
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60,
                             offered=report_offers_attachment("What does this screenshot say?"))
    assert s.report_images(ME, UNRELATED, now=NOW) == []


@pytest.mark.parametrize("text", [
    "actually don't include the screenshot, file it",
    "report a bug for CM without images: /ping is slow",
])
def test_exclusion_wins_over_every_rule(text):
    s = _session(in_report=True, report_started_at=NOW - 30)
    s.add_report_attachments([_att(1)], author_id=ME, now=NOW - 60, offered=True)
    s.add_report_attachments([_att(2)], author_id=ME, now=NOW - 10)   # during it
    assert report_excludes_attachment(text)
    assert s.report_images(ME, text, now=NOW) == []


def test_exclusion_also_leaves_out_the_requests_own_images():
    s = _session()
    message = SimpleNamespace(guild=None, author=SimpleNamespace(id=ME, name="me"))
    args = dc._report_image_args(s, message, "file a bug without images: it crashes")
    assert args == {"session_attachments": [], "message_attachments": False}
    args = dc._report_image_args(s, message, "file a bug: it crashes")
    assert args["message_attachments"] is True


def test_clearing_offers_is_per_author():
    s = _session()
    s.add_report_attachments([_att(1)], author_id=ME, offered=True)
    s.add_report_attachments([_att(2)], author_id=OTHER, offered=True)
    s.clear_report_offers(ME)
    assert s.report_offered == {2}
    # The image stays staged; it just no longer rides along on its own.
    assert _ids(s.staged_report_attachments(ME)) == [1]
