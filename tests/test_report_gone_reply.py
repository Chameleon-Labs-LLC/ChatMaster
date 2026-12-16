"""/report project support: a removed report hands the typed comment back (#33)."""
from app.discord_client import _report_gone_reply


def test_comment_is_returned_verbatim_in_a_fence():
    text = _report_gone_reply(7, "It crashes when I press Save.")
    assert text.startswith("Report #7 is no longer available")
    assert "```\nIt crashes when I press Save.\n```" in text


def test_embedded_fence_cannot_close_the_block():
    text = _report_gone_reply(7, "see ```code``` here")
    assert text.count("```") == 2  # only the reply's own fence


def test_surrogates_are_stripped():
    text = _report_gone_reply(7, "bad \ud800 char")
    assert "\ud800" not in text and "bad" in text


def test_no_comment_gives_the_plain_sentence():
    assert _report_gone_reply(7, "") == _report_gone_reply(7, None)
    assert "```" not in _report_gone_reply(7, "")


def test_comment_is_capped():
    text = _report_gone_reply(7, "x" * 900)
    assert "x" * 500 in text and "x" * 501 not in text


def test_long_backtick_runs_cannot_close_the_block():
    text = _report_gone_reply(7, "a ```` b ````` c")
    assert text.count("```") == 2
