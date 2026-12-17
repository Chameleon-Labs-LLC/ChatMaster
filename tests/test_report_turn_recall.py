"""A report turn never recalls earlier channel messages (#44).

The recall reads the channel's latest stored messages, whoever wrote them,
and a confirmed chat report's draft may be posted publicly.
"""
from __future__ import annotations

import pytest

from app.discord_client import history_recall_request


@pytest.mark.parametrize("content", [
    "error for Proj: this worked before the update",
    "remember what Bob said? file a bug for Proj",
    "more",
])
def test_report_turn_never_recalls(content):
    assert history_recall_request(content, report_turn=True) == (False, False)


def test_ordinary_turn_still_recalls():
    assert history_recall_request("what did we talk about earlier?", report_turn=False) == (True, False)
    assert history_recall_request("show more", report_turn=False) == (False, True)
    assert history_recall_request("hello there", report_turn=False) == (False, False)


def test_more_needs_a_short_message():
    long = "please continue explaining the thing in a lot more detail than that, thanks"
    assert history_recall_request(long, report_turn=False) == (False, False)
