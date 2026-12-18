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
])
def test_names_urls_and_aliases_are_found(text):
    assert NAMES.found_in(text)


@pytest.mark.parametrize("text", [
    "The api returns 500",          # a short bare name alone is not matched
    "ib is lower case here",         # an alias counts only in capitals
    "internal-billing-v2 is public", # a longer name is another repository
    "my-internal-billing tool",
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
        text="plain", posted_text=("About acme/internal-billing",), reporter_choice=None,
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
