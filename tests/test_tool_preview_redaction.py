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


def test_an_at_sign_in_the_query_or_fragment_fails_safe():
    # An "@" in a query or fragment could as well be in a password, so the
    # whole URL fails closed: nothing leaks.
    for value in ("https://example.org?q=a@b.co", "https://example.org/p?q=a@b.co"):
        text = preview("web_search", {"query": value})
        assert "q=a" not in text and "b.co" not in text and "example" not in text, text
    text = preview("web_search", {"query": "https://example.org/p?q=1"})
    assert "https://example.org" in text and "q=1" not in text, text


SECRET = "hunter2pass"


def test_userinfo_that_is_not_a_github_token_is_hidden_for_any_host():
    # PR 155 security council: these fail if the userinfo patterns go.
    for value in (f"https://admin:{SECRET}@db.example.com/x",
                  f"https://{SECRET}@example.com/",
                  f"//admin:{SECRET}@db.example.com/x",
                  f"see admin:{SECRET}@db.example.com now",
                  f"{SECRET}@github.com/o/r"):
        text = preview("web_search", {"query": value})
        assert "hunter2" not in text, (value, text)


def test_every_query_value_is_hidden():
    text = preview("fetch_url", {"url": f"x.io/a?key={SECRET}&b=1"})
    assert "hunter2" not in text and text.endswith("url=x.io)"), text
    text = preview("web_search", {"query": f"a?key={SECRET}&b=1"})
    assert "hunter2" not in text and "key=***" in text, text


def test_common_token_shapes_and_bearer_values_are_hidden():
    for value in ("sk-" + "D" * 40, "sk-ant-api03-" + "E" * 40, "xoxb-" + "1" * 12 + "-" + "F" * 20,
                  "AKIA" + "G" * 16, f"Authorization: Bearer {SECRET}"):
        text = preview("web_search", {"query": f"x {value}"})
        assert not any(ch * 6 in text for ch in "DEFG") and "hunter2" not in text, (value, text)


def test_bearer_values_are_masked_before_query_values():
    # Checked on the masking step itself: the 32-character cut would hide a
    # missed value anyway.
    from app.discord_client import _mask_preview_secrets
    assert SECRET not in _mask_preview_secrets(f"Authorization: Bearer {SECRET}")
    masked = _mask_preview_secrets(f"https://x.io/a?auth=Bearer {SECRET}&b=1")
    assert SECRET not in masked and masked.startswith("https://x.io "), masked


def test_a_value_longer_than_the_scan_limit_shows_a_placeholder():
    # PR 155 CodeRabbit review: the cut can drop the "@" of a long password.
    text = preview("web_fetch", {"url": "https://u:" + "P" * 1991 + "@example.org"})
    assert "PPP" not in text and "u:" not in text, text
    assert "<long value>" in text, text
    # A repository argument too: a cut prefix can pass owner/name validation.
    text = preview("index_repository", {"repo_url": "owner/" + "P" * 1995 + "@github.com"})
    assert "PPP" not in text and "<long value>" in text, text


def test_userinfo_is_masked_before_query_values():
    from app.discord_client import _mask_preview_secrets
    # PR 155 CodeRabbit review: "&k=v" inside a password.
    for value in (
        "https://u:p4ss&k=v@example.org",
        "//u:p4ss&k=v@example.org",
        "u:p4ss&k=v@example.org",
    ):
        masked = _mask_preview_secrets(value)
        assert "p4ss" not in masked, masked


def test_a_password_with_question_mark_or_hash_is_masked():
    from app.discord_client import _mask_preview_secrets
    for value in (
        "https://u:p4?ss@example.org/x",
        "https://u:p4#ss@example.org",
        "//u:p4?ss@example.org",
        "u:p4?ss@example.org",
    ):
        masked = _mask_preview_secrets(value)
        assert "p4" not in masked and "ss@" not in masked, masked


def test_a_token_after_a_word_character_or_in_a_repo_name_is_hidden():
    # PR 155 CodeRabbit review.
    text = preview("web_search", {"query": "xghp_" + "A" * 40})
    assert "AAAA" not in text, text
    text = preview("index_repository", {"repo_url": f"https://github.com/owner/{TOKEN}"})
    assert "ghp_" not in text and "AAAA" not in text, text


def test_ordinary_values_are_unchanged():
    assert "query=weather" in preview("web_search", {"query": "weather"})
    assert "query=a@b.com" in preview("web_search", {"query": "a@b.com"})


def test_a_url_shows_only_its_scheme_and_host():
    # Ops #194: a path, query or fragment can hold a credential no pattern
    # knows, so none of them is shown.
    from app.discord_client import _mask_preview_secrets
    cases = {
        "https://u:pw@x.io/tok/opaquesecret1?a=1": "***",
        "https://x.io/tok/opaquesecret1?a=1": "https://x.io",
        "http://[::1]:8080/opaquesecret1": "http://[::1]:8080",
        "see https://x.io/a/opaquesecret1 and //h.io/p?q=1": "see https://x.io and //h.io",
        "http://localhost:8080/opaquesecret1#frag": "http://localhost:8080",
        "https://u:p4?ss@example.org/opaquesecret1": "***",
    }
    for value, expected in cases.items():
        assert _mask_preview_secrets(value) == expected


def test_a_path_credential_does_not_reach_the_preview():
    long_userinfo = "a" * 20
    text = preview("web_search", {"query": f"https://{long_userinfo}:pw@x.io/opaquesecret1"})
    assert "opaq" not in text and long_userinfo not in text, text


def test_urls_whose_host_is_unclear_fail_closed():
    # Ops #194 security council, all rounds: each of these showed a secret,
    # a password or a path before the host allowlist. A value with an "@"
    # is hidden whole.
    from app.discord_client import _mask_preview_secrets
    cases = {
        "https://example.com?q=a@SECRETTOKEN1234": "***",
        "https://example.com#x@SECRETTOKEN1234": "***",
        "https://u:pa/ss@host.com/p": "***",
        "https://host.com\\x@SECRETTOKEN1234": "***",
        "https://u:a/b/c@host.com/p": "***",
        "https://host.com:99999999/p": "https://***",
        "https://ho_st.com/p": "https://***",
    }
    for value, expected in cases.items():
        assert _mask_preview_secrets(value) == expected, (value, expected)


def test_a_scheme_without_two_slashes_shows_no_more_than_its_name():
    from app.discord_client import _mask_preview_secrets
    cases = {
        "https:/host/SECRETPATH1234": "https:***",
        "https:\\\\host\\SECRETPATH1234": "https:***",
        "https:\\host\\SECRETPATH1234": "https:***",
        "https:host.com/SECRETPATH1234": "https:***",
        # The whole word before ":" is matched, "_" included (ops #194).
        "_https:/host.com/SECRETPATH1234": "***:***",
    }
    for value, expected in cases.items():
        assert _mask_preview_secrets(value) == expected, (value, expected)


def test_a_value_with_an_at_sign_and_a_url_is_hidden_whole():
    # Ops #194 council: a password can hold spaces, so no word of it is shown.
    from app.discord_client import _mask_preview_secrets
    for value in (
        "https://u:pa ss@host.com/p",
        "https://u:a b c@host.com",
        "SECRETTOKENabc:xyz@host",
        "user:pass@host.com",
        "see https://x.io and mail a@b.com",
    ):
        assert _mask_preview_secrets(value) == "***", value


def test_only_known_scheme_names_are_shown():
    from app.discord_client import _mask_preview_secrets
    cases = {
        "id:secret": "***:***",
        "SECRETTOKENabc:xyz": "***:***",
        "https:SECRETPATH//host.com/x": "https:***",
        "token:SECRETVALUE//x": "***:***",
        "token://host.com/x": "***",
        "mailto:someone": "mailto:***",
        "ssh://host.com:22/x": "ssh://host.com:22",
    }
    for value, expected in cases.items():
        assert _mask_preview_secrets(value) == expected, (value, expected)


def test_text_without_a_url_keeps_its_at_signs_and_colons():
    from app.discord_client import _mask_preview_secrets
    for value in ("a@b.com", "10:30 meeting", "weather today"):
        assert _mask_preview_secrets(value) == value


def test_report_repo_helpers_accept_a_non_string_stored_value():
    from app.discord_client import _public_target_note, _valid_report_repo
    assert _valid_report_repo(123) is False and _valid_report_repo(None) is False
    note = _public_target_note(123)
    assert "not in owner/name format" in note and "123" not in note


def test_a_key_with_underscores_or_digits_before_a_colon_is_hidden_whole():
    # The word before ":" may start with "_" or a digit: none of it is shown
    # (ops #194).
    from app.discord_client import _mask_preview_secrets
    cases = {
        "AbCd_EfGh1234_xyz:secret": "***:***",
        "SECRET_TOKEN_abc:https://host.com": "***:***",
        "1SECRETTOKEN:xyz": "***:***",
        "AbCd_EfGh://host.com/x": "***:***",
        "10:30https://u:pw@host.com": "***",
    }
    for value, expected in cases.items():
        shown = _mask_preview_secrets(value)
        assert shown == expected, (value, shown)
    for value in ("10:30 meeting", "v1.2.3", "3:2 ratio"):
        assert _mask_preview_secrets(value) == value


def test_a_host_with_no_scheme_shows_without_its_path():
    # Ops #194, Greptile on PR 157.
    from app.discord_client import _mask_preview_secrets
    cases = {
        "example.com/tok/SECRETPATH1234": "example.com",
        "look at github.com/owner/repo?x=1 please": "look at github.com please",
        "api.example.co.uk:8443/v1#SECRET": "***:***",
        "see example.com and v1.2/notes": "see example.com and v1.2/notes",
        "a/b/c": "a/b/c",
    }
    for value, expected in cases.items():
        assert _mask_preview_secrets(value) == expected, (value, expected)


def test_a_bare_host_of_any_shape_shows_without_its_path():
    # User name, underscore, trailing dot, IPv4, localhost and IPv6 hosts
    # (ops #194).
    from app.discord_client import _mask_preview_secrets
    cases = {
        "example.com?token=SECRETTOKEN1234": "example.com",
        "user@example.com/SECRETPATH1234": "***",
        "_dmarc.example.com/SECRETPATH1234": "_dmarc.example.com",
        "example.com./SECRETPATH1234": "example.com.",
        "1.2.3.4/SECRETPATH1234": "1.2.3.4",
        "localhost/SECRETPATH1234": "localhost",
        "[::1]/SECRETPATH1234": "[::1]",
        "x.xn--p1ai/SECRETPATH1234": "x.xn--p1ai",
        "a :example.com/SECRETPATH1234": "a :example.com",
        "example.com#SECRETFRAG1234": "example.com",
        "example.com\\SECRETPATH1234": "example.com",
        # An "@" after the host: the "host" may be login details.
        "Synthetic.Key?piece@github.com": "***@github.com",
        "Synthetic.Key/piece@github.com": "***",
        "Synthetic.Key/part one@github.com": "***",
        "glpat-FAKEnotreal1234@gitlab.com/org/repo": "***",
        # Any case, a root dot, an IPv6 zone or odd port, a UNC path, an IDN.
        "LOCALHOST/SECRETPATH1234": "LOCALHOST",
        "x.XN--p1ai#SECRETFRAG1234": "x.XN--p1ai",
        "localhost./SECRETPATH1234": "localhost.",
        "[::1%eth0]/SECRETPATH1234": "[::1%eth0]",
        "[::1]:SECRETPORT/SECRETPATH1234": "[::1]:***",
        "[::1]:8080/SECRETPATH1234": "[::1]:8080",
        "\\\\files.example.com\\share\\SECRETPATH1234": "\\\\files.example.com",
        "m\u00fcnchen.de/SECRETPATH1234": "m\u00fcnchen.de",
        "\\\\files\\share\\SECRETPATH1234": "\\\\files",
    }
    for value, expected in cases.items():
        assert _mask_preview_secrets(value) == expected, (value, expected)
    for value in ("what is 3.14/2?", "v1.2.3.4/notes", "e.g./x", "a@b.com", "a/b/c", "a\\b\\c"):
        assert _mask_preview_secrets(value) == value
