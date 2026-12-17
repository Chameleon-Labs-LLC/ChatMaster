"""Images staged earlier in a chat go on a new report only when the report
request points back at one (private tracker issue 162; issue #39 kept)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.discord_client as dc
from app.attachment_memory import report_references_attachment

ME, OTHER = 200, 201


def _att(i, name="shot.png"):
    return SimpleNamespace(id=i, filename=name, content_type="image/png", size=10,
                           url=f"https://cdn.example/{i}/{name}")


@pytest.mark.parametrize("request_text", [
    "I want to report a bug in ChatMaster: the /ping reply is slow.",
    "file a bug: help text has a typo",
    "report an error, the bot crashed",
    "Please submit a suggestion for dark mode",
])
def test_unrelated_request_does_not_point_back(request_text):
    assert report_references_attachment(request_text) is False


@pytest.mark.parametrize("request_text", [
    "can you file this as a bug?",          # issue #39
    "please report it",
    "file that for me",
    "report a bug, see the screenshot above",
    "my picture shows the crash, file a bug",
    "bug: the image I sent shows the error",
    "attach these to a bug report",
])
def test_request_that_points_back(request_text):
    assert report_references_attachment(request_text) is True


def _session():
    s = dc._Session(channel_id=100)
    s.add_report_attachments([_att(1)], author_id=ME)
    s.add_report_attachments([_att(2)], author_id=OTHER)
    return s


def test_unrelated_new_report_drops_earlier_images():
    s = _session()
    s.start_report_images(ME, "I want to report a bug in ChatMaster: the /ping reply is slow.")
    assert s.staged_report_attachments(ME) == []
    # A shared thread keeps the other member's images for their own report.
    assert [a.id for a in s.staged_report_attachments(OTHER)] == [2]


def test_new_report_pointing_back_keeps_earlier_images():
    s = _session()
    s.start_report_images(ME, "can you file this as a bug?")
    assert [a.id for a in s.staged_report_attachments(ME)] == [1]


def test_images_on_the_request_itself_still_count():
    # The handler stages the request's own images after start_report_images.
    s = _session()
    s.start_report_images(ME, "report a bug: the /ping reply is slow")
    s.add_report_attachments([_att(3)], author_id=ME)
    assert [a.id for a in s.staged_report_attachments(ME)] == [3]


def test_images_posted_during_the_report_count():
    s = dc._Session(channel_id=100)
    s.start_report_images(ME, "report a bug: the /ping reply is slow")
    s.add_report_attachments([_att(4)], author_id=ME)  # a later report turn
    assert [a.id for a in s.staged_report_attachments(ME)] == [4]


def test_drop_without_author_clears_all():
    s = _session()
    s.drop_report_attachments()
    assert s.report_attachments == []


def test_end_report_still_drops_only_that_author():
    s = _session()
    s.in_report = True
    s.end_report(ME)
    assert s.in_report is False
    assert [a.id for a in s.staged_report_attachments(OTHER)] == [2]
    assert s.staged_report_attachments(ME) == []
