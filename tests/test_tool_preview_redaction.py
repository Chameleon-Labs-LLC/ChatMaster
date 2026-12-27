"""ops #193: the shared tool progress message never shows URL credentials."""
from types import SimpleNamespace

from app.discord_client import BBSBot

TOKEN = "ghp_" + "A" * 36


def preview(tool, args):
    fake = SimpleNamespace(_PRIVATE_TOOL_ARGS=BBSBot._PRIVATE_TOOL_ARGS)
    return BBSBot._format_tool_call_preview(fake, tool, args)


def test_repo_url_with_a_token_is_not_shown():
    text = preview("index_repository", {"repo_url": f"https://{TOKEN}@github.com/o/r"})
    assert "ghp_" not in text and "@" not in text
    assert "repo_url=<invalid repo>" in text


def test_a_plain_repo_url_shows_its_owner_and_name():
    assert "repo_url=owner/repo" in preview("index_repository", {"repo_url": "owner/repo"})
    assert "repo_url=owner/repo" in preview(
        "index_repository", {"repo_url": "https://github.com/owner/repo"})


def test_userinfo_in_other_values_is_hidden_before_the_cut():
    # The "@" falls past the 29-character cut: redaction must come first.
    for value in (f"https://user:{TOKEN}@example.com/x", f"see {TOKEN}@github.com/o/r"):
        text = preview("web_search", {"query": value})
        assert "ghp_" not in text and "AAAA" not in text, text


def test_ordinary_values_are_unchanged():
    assert "query=weather" in preview("web_search", {"query": "weather"})
    assert "query=a@b.com" in preview("web_search", {"query": "a@b.com"})
