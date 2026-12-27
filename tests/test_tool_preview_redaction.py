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


def test_the_whole_userinfo_is_hidden_when_the_password_holds_an_at_sign():
    text = preview("web_search", {"query": "https://u:p@SECRETPART@example.com"})
    assert "SECRET" not in text and "p@" not in text, text


def test_credentials_after_a_slash_or_word_character_are_hidden():
    # PR 155 review: a scheme-relative URL, a path before the token, and a
    # word character right before the scheme.
    for value in (f"//{TOKEN}@github.com/o/r", f"foo/{TOKEN}@github.com",
                  f"_https://{TOKEN}@github.com/o/r", f"1https://{TOKEN}@example.com/"):
        text = preview("web_search", {"query": value})
        assert "ghp_" not in text and "AAAA" not in text, (value, text)


def test_github_token_shapes_are_hidden_anywhere():
    for token in (TOKEN, "github_pat_" + "B" * 30, "gho_" + "C" * 30):
        text = preview("web_search", {"query": f"token {token}"})
        assert token[:8] not in text, text


def test_an_at_sign_in_the_query_or_fragment_is_not_userinfo():
    assert "example.org?q=a@b" in preview("web_search", {"query": "https://example.org?q=a@b.co"})
    assert "example.org#a@b" in preview("web_search", {"query": "https://example.org#a@b.co"})


def test_a_token_after_a_word_character_or_in_a_repo_name_is_hidden():
    # PR 155 CodeRabbit review.
    text = preview("web_search", {"query": "xghp_" + "A" * 40})
    assert "AAAA" not in text, text
    text = preview("index_repository", {"repo_url": f"https://github.com/owner/{TOKEN}"})
    assert "ghp_" not in text and "AAAA" not in text, text


def test_ordinary_values_are_unchanged():
    assert "query=weather" in preview("web_search", {"query": "weather"})
    assert "query=a@b.com" in preview("web_search", {"query": "a@b.com"})
