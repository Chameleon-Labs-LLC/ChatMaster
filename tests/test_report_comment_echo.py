"""Issue #33: a comment typed for a report that was removed meanwhile is
given back in the reply, quoted so it can be copied."""
from app.discord_client import _quoted_for_copy


def test_every_line_is_quoted():
    assert _quoted_for_copy("first\nsecond") == "> first\n> second"


def test_markdown_cannot_leave_the_quote_or_render():
    out = _quoted_for_copy("```\n**bold** @everyone\n> nested")
    assert all(line.startswith("> ") for line in out.splitlines())
    assert "```" not in out and "**bold**" not in out


def test_empty_text_is_one_empty_quote_line():
    assert _quoted_for_copy("") == "> "
