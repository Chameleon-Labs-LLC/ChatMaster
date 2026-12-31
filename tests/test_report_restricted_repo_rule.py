"""Ops #166: a report that names a restricted indexed repository is never
filed publicly, and a report turn's prompt carries no repository list."""
from __future__ import annotations

import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.report_visibility import (
    CONTENT_PRIVATE_REASONS, ReportTarget, RestrictedNames, decide_report_visibility,
    restricted_repo_names,
)

ROWS = [{"repo_owner": "acme", "repo_name": "internal-billing",
         "repo_url": "https://github.com/acme/internal-billing"},
        {"repo_owner": "acme", "repo_name": "api", "repo_url": "https://github.com/acme/api"}]
NAMES = restricted_repo_names(ROWS, aliases=["IB"])


@pytest.mark.parametrize("text", [
    "Crash in internal-billing when saving",
    "see acme/internal-billing#12",
    "https://github.com/acme/internal-billing/issues",
    "github.com/acme/API is slow",
    "IB fails on startup",
    "INTERNAL-BILLING breaks",
    "https://github.com/acme/internal-billing.git",
    "git clone git@github.com:acme/internal-billing.git",
    "http://github.com/acme/internal-billing",
    "www.github.com/acme/internal-billing",
    "https://raw.githubusercontent.com/acme/internal-billing/main/x.py",
    "https://api.github.com/repos/acme/internal-billing",
    "cd internal-billing.git",
    'File "/home/dev/internal-billing/app/main.py", line 12, in run',
    "~/code/internal-billing",
    "cd /srv/internal-billing",
])
def test_names_urls_and_aliases_are_found(text):
    assert NAMES.found_in(text)


@pytest.mark.parametrize("text", [
    "The api returns 500",          # a short bare name alone is not matched
    "ib is lower case here",         # an alias counts only in capitals
    "internal-billing-v2 is public", # a longer name is another repository
    "my-internal-billing tool",
    "notacme/internal-billing-x",
    "see other.internal-billing.example",
    "nothing to see",
])
def test_ordinary_words_are_not_found(text):
    assert not NAMES.found_in(text)


def test_unavailable_list_fails_closed():
    assert RestrictedNames(unavailable=True).found_in("anything")


async def _decide(text, restricted):
    model = SimpleNamespace(decide=AsyncMock(return_value={}))
    return await decide_report_visibility(
        target=ReportTarget(repo="acme/public", public=True, private_repo="acme/private"),
        text=text, reporter_choice=None, labels=[], has_attachment=False,
        from_dm=False, from_thread=False, can_ask_consent=True,
        decision_model=model, restricted_names=restricted,
    )


async def test_decision_is_private_with_restricted_repo_reason():
    decision = await _decide("Crash in internal-billing", NAMES)
    assert (decision.visibility, decision.reason) == ("private", "restricted_repo")
    assert "restricted_repo" in CONTENT_PRIVATE_REASONS


async def test_posted_title_is_checked_too():
    model = SimpleNamespace(decide=AsyncMock(side_effect=AssertionError("not reached")))
    decision = await decide_report_visibility(
        target=ReportTarget(repo="acme/public", public=True, private_repo="acme/private"),
        text="plain", posted_title="About acme/internal-billing", reporter_choice=None,
        labels=[], has_attachment=False, from_dm=False, from_thread=False,
        can_ask_consent=True, decision_model=model, restricted_names=NAMES,
    )
    assert decision.reason == "restricted_repo"


async def test_bot_lists_every_restricted_row_and_alias():
    from app.discord_client import BBSBot

    guild_rows = [
        {"repo_owner": "acme", "repo_name": "internal-billing", "is_private": True,
         "access_level": "private_filtered", "repo_url": "https://github.com/acme/internal-billing"},
        {"repo_owner": "acme", "repo_name": "open-docs", "is_private": False,
         "access_level": "public", "repo_url": "https://github.com/acme/open-docs"},
    ]
    global_rows = [
        {"repo_owner": "corp", "repo_name": "secret-sauce", "is_private": True,
         "access_level": "private", "repo_url": "https://github.com/corp/secret-sauce"},
    ]
    bot = object.__new__(BBSBot)
    bot.storage = SimpleNamespace(list_indexed_repositories=AsyncMock(
        side_effect=lambda gid: guild_rows if gid else global_rows))
    names = await BBSBot._restricted_report_names(bot, SimpleNamespace(id=1))
    assert names.found_in("acme/internal-billing") and names.found_in("secret-sauce")
    assert names.found_in("IB broke")
    assert not names.found_in("open-docs")

    bot.storage = SimpleNamespace(list_indexed_repositories=AsyncMock(side_effect=RuntimeError))
    assert (await BBSBot._restricted_report_names(bot, SimpleNamespace(id=1))).unavailable


def test_report_turns_skip_the_indexed_repository_block():
    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot)
    at = src.index("await self._get_indexed_repos_context(")
    guard = src.rfind("if message.guild", 0, at)
    assert "not is_report_context" in src[guard:at]


def test_url_stored_with_git_suffix_matches_plain_url():
    names = restricted_repo_names([{"repo_owner": "", "repo_name": "",
                                    "repo_url": "https://github.com/acme/internal-billing.git"}])
    assert names.found_in("https://github.com/acme/internal-billing")


async def test_target_repo_and_shared_acronyms():
    from app.discord_client import BBSBot

    rows = [
        {"repo_owner": "acme", "repo_name": "public-site", "is_private": False,
         "access_level": "unverified", "repo_url": "https://github.com/acme/public-site"},
        {"repo_owner": "acme", "repo_name": "secret-sauce", "is_private": True,
         "access_level": "private", "repo_url": "https://github.com/acme/secret-sauce"},
        {"repo_owner": "acme", "repo_name": "silver-spoon", "is_private": True,
         "access_level": "private", "repo_url": "https://github.com/acme/silver-spoon"},
    ]
    bot = object.__new__(BBSBot)
    bot.storage = SimpleNamespace(list_indexed_repositories=AsyncMock(
        side_effect=lambda gid: rows if gid else []))
    target = ReportTarget(repo="acme/public-site", public=True, private_repo="acme/private")
    names = await BBSBot._restricted_report_names(bot, SimpleNamespace(id=1), target)
    # The public target is where reports go, so its name stays allowed.
    assert not names.found_in("acme/public-site has a typo")
    # Two restricted repositories share SS: chat drops it, screening keeps it.
    assert names.found_in("SS crashed")


async def test_restricted_after_consent_keeps_the_report_private(monkeypatch):
    """A repository restricted during the consent wait still keeps the report
    private: the list is read again once the reporter says public."""
    import app.discord_client as dc
    from app.report_visibility import VisibilityDecision

    bot = object.__new__(dc.BBSBot)
    bot.cfg = SimpleNamespace(github_issues=None)
    bot.decision_model = None
    reads = iter([RestrictedNames(), NAMES])
    bot._restricted_report_names = AsyncMock(side_effect=lambda *a: next(reads))
    bot._ask_report_consent = AsyncMock(return_value="public")
    monkeypatch.setattr(dc, "decide_report_visibility",
                        AsyncMock(return_value=VisibilityDecision("public", "model", {})))
    interaction = SimpleNamespace(user=SimpleNamespace(name="u", display_name="u", global_name="u"),
                                  guild=SimpleNamespace(id=1))
    visibility, reason, _ = await dc.BBSBot._decide_report(
        bot, interaction,
        target=ReportTarget(repo="acme/public", public=True, private_repo="acme/private"),
        text="Crash in internal-billing", title="Crash", category="bug", public_body="Crash",
        extra_labels=None, reporter_choice=None, has_attachment=False, from_dm=False, ref="r1",
        reporter=interaction.user, guild_id=interaction.guild.id,
    )
    assert (visibility, reason) == ("private", "restricted_repo")
    assert bot._restricted_report_names.await_count == 2


async def test_bot_footer_and_template_text_never_trip_the_rule():
    """A restricted repository named like the bot ("ChatMaster") or a template
    word must not send every report private through the fixed body text."""
    from app.report_visibility import build_public_body, build_public_body_for_draft

    names = restricted_repo_names([
        {"repo_owner": "someone", "repo_name": "ChatMaster",
         "repo_url": "https://github.com/someone/ChatMaster"},
        {"repo_owner": "someone", "repo_name": "Details", "repo_url": ""},
        {"repo_owner": "someone", "repo_name": "Category", "repo_url": ""},
    ])
    model = SimpleNamespace(decide=AsyncMock(return_value={}))
    bodies = [
        build_public_body(report_id=7, category="error", details="It crashes"),
        build_public_body_for_draft(report_id=None, draft={
            "category": "error", "description": "It crashes",
            "fields": {"steps_to_reproduce": ["open it"]}}),
    ]
    for body in bodies:
        assert "ChatMaster" in body
        decision = await decide_report_visibility(
            target=ReportTarget(repo="acme/public", public=True, private_repo="acme/private"),
            text="It crashes", posted_title="Crash", posted_text=("Crash", body),
            reporter_choice=None, labels=[], has_attachment=False, from_dm=False,
            from_thread=False, can_ask_consent=True, decision_model=model,
            restricted_names=names,
        )
        assert decision.reason != "restricted_repo"


async def test_bridged_public_report_rechecks_the_list(monkeypatch):
    import app.discord_client as dc
    from app.report_visibility import VisibilityDecision

    bot = object.__new__(dc.BBSBot)
    bot.cfg = SimpleNamespace(github_issues=None)
    bot.decision_model = None
    reads = iter([RestrictedNames(), NAMES])
    bot._restricted_report_names = AsyncMock(side_effect=lambda *a: next(reads))
    bot._ask_report_consent = AsyncMock(side_effect=AssertionError("no consent on the bridge"))
    monkeypatch.setattr(dc, "decide_report_visibility",
                        AsyncMock(return_value=VisibilityDecision("public", "model", {})))
    monkeypatch.setattr(dc, "_bridge_bot_reports_as_itself", lambda i: True)
    interaction = SimpleNamespace(user=SimpleNamespace(name="b", display_name="b", global_name="b"),
                                  guild=SimpleNamespace(id=1), _bridge_invocation=True)
    visibility, reason, _ = await dc.BBSBot._decide_report(
        bot, interaction,
        target=ReportTarget(repo="acme/public", public=True, private_repo="acme/private"),
        text="Crash in internal-billing", title="Crash", category="bug", public_body="Crash",
        extra_labels=None, reporter_choice="public", has_attachment=False, from_dm=False, ref="r2",
        reporter=interaction.user, guild_id=interaction.guild.id,
    )
    assert (visibility, reason) == ("private", "restricted_repo")


async def test_a_server_missing_from_the_cache_is_still_checked_by_id(monkeypatch):
    # The interaction names the server by id even when the server object is
    # not cached: its restricted repositories still count.
    import app.discord_client as dc
    from app.report_visibility import VisibilityDecision

    bot = object.__new__(dc.BBSBot)
    bot.cfg = SimpleNamespace(github_issues=None)
    bot.decision_model = None
    bot._restricted_report_names = AsyncMock(return_value=RestrictedNames())
    monkeypatch.setattr(dc, "decide_report_visibility",
                        AsyncMock(return_value=VisibilityDecision("private", "no_consent", {})))
    interaction = SimpleNamespace(user=SimpleNamespace(name="u", display_name="u", global_name="u"),
                                  guild=None, guild_id=77)
    await dc.BBSBot._decide_report(
        bot, interaction,
        target=ReportTarget(repo="acme/public", public=True, private_repo="acme/private"),
        text="x", title="x", category="bug", public_body="x",
        extra_labels=None, reporter_choice=None, has_attachment=False, from_dm=False, ref="r3",
        reporter=None, guild_id=None,
    )
    assert bot._restricted_report_names.await_args.args[0] == 77


async def test_the_restricted_names_read_takes_a_server_id():
    from app.discord_client import BBSBot

    bot = SimpleNamespace(storage=SimpleNamespace(list_indexed_repositories=AsyncMock(return_value=[])))
    await BBSBot._restricted_report_names(bot, 77)
    assert [c.args for c in bot.storage.list_indexed_repositories.await_args_list] == [("77",), (None,)]
