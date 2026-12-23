"""Ops #181: the report interview and the chat Confirm are held to the
server's /report settings, like the chat report paths of PR 118."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import app.discord_client as dc
from app.tools import ReportCreationRequest
from tests.test_report_interview_visibility import (  # noqa: F401  (env fixture)
    DETAILS,
    GUILD_OBJ,
    PROJECT,
    TITLE,
    add_target,
    chat_message,
    chat_user,
    env,
    make_draft,
    report_rows,
    show_preview,
)
from tests.test_report_project_visibility import make_interaction

LIMITED = dc._REPORT_BLOCK_REPLIES["limited"]
UNKNOWN = dc._REPORT_BLOCK_REPLIES["unknown"]


def _block(env, monkeypatch, state):
    """Make the /report check answer ``state["reason"]`` (None allows)."""
    monkeypatch.setattr(env.bot, "_report_block_reason", lambda *a, **k: state["reason"], raising=False)


async def _chat_preview(env):
    user = chat_user()
    message = chat_message(user)
    result = await env.bot._execute_report_creation(
        ReportCreationRequest(PROJECT, "error", TITLE, DETAILS), GUILD_OBJ, user, message=message,
        shared_context=False,
    )
    assert result == ""
    view = message.reply.await_args.kwargs["view"]
    confirm = next(item for item in view.children if getattr(item, "label", None) == "Confirm")
    interaction = make_interaction()
    interaction.response.edit_message = AsyncMock()
    interaction.edit_original_response = AsyncMock()
    return view, confirm, interaction


async def test_confirm_refuses_when_access_was_removed_after_the_preview(env, monkeypatch):
    await add_target(env.store, public=False)
    state = {"reason": None}
    _block(env, monkeypatch, state)
    view, confirm, interaction = await _chat_preview(env)
    state["reason"] = "limited"
    await confirm.callback(interaction)
    assert env.issue_calls == [] and await report_rows(env.store) == []
    assert interaction.followup.send.await_args.args[0] == LIMITED
    assert view.is_finished()


async def test_confirm_while_settings_are_unknown_can_be_pressed_again(env, monkeypatch):
    await add_target(env.store, public=False)
    state = {"reason": None}
    _block(env, monkeypatch, state)
    view, confirm, interaction = await _chat_preview(env)
    state["reason"] = "unknown"
    await confirm.callback(interaction)
    assert env.issue_calls == [] and await report_rows(env.store) == []
    assert interaction.followup.send.await_args.args[0] == UNKNOWN
    assert not view.is_finished() and not view.busy
    assert all(not item.disabled for item in view.children)
    # Settings readable again: the same preview files.
    state["reason"] = None
    await confirm.callback(interaction)
    assert len(await report_rows(env.store)) == 1


async def test_interview_submit_refuses_a_limited_member(env, monkeypatch):
    await add_target(env.store, public=False)
    _block(env, monkeypatch, {"reason": "limited"})
    draft = await make_draft(env.store)
    view = await show_preview(env, draft)
    interaction = make_interaction()
    submit = next(item for item in view.children if getattr(item, "label", None) == "Submit")
    await submit.callback(interaction)
    interaction.response.send_message.assert_awaited_once_with(LIMITED, ephemeral=True)
    interaction.response.defer.assert_not_awaited()
    assert env.issue_calls == [] and await report_rows(env.store) == []


async def test_interview_offer_start_refuses_a_limited_member(env, monkeypatch):
    _block(env, monkeypatch, {"reason": "limited"})
    message = SimpleNamespace(reply=AsyncMock())
    await env.bot._offer_interview_mode(message)
    view = message.reply.await_args.kwargs["view"]
    start = next(item for item in view.children if getattr(item, "label", None) == "Start Interview")
    interaction = make_interaction()
    interaction.channel_id = 1
    env.store.create_report_draft = AsyncMock()
    await start.callback(interaction)
    interaction.response.send_message.assert_awaited_once_with(LIMITED, ephemeral=True)
    env.store.create_report_draft.assert_not_awaited()


def test_chat_entry_points_check_report_access():
    """The chat interview's routing and its offer ask the /report check
    first (they run deep in on_message)."""
    import inspect

    src = inspect.getsource(dc.BBSBot.on_message)
    route = src.index("await self._handle_interview_message(message, active_draft)")
    assert "_draft_block_reason" in src[route - 900:route]
    offer = src.index("await self._offer_interview_mode(message)")
    assert "_report_block_reason" in src[offer - 600:offer]


def test_a_suggestion_draft_may_go_on_under_suggest(env, monkeypatch):
    """PR 119 review: /suggest has its own settings and can start a draft;
    its draft is not refused for lacking /report."""
    answers = {"report": "limited", "suggest": None}
    monkeypatch.setattr(env.bot, "_report_block_reason",
                        lambda m, g, c, command="report": answers[command], raising=False)
    bot = env.bot
    assert dc.BBSBot._draft_block_reason(bot, None, None, None, {"category": "suggestion"}) is None
    assert dc.BBSBot._draft_block_reason(bot, None, None, None, {"category": "bug"}) == "limited"
    answers["suggest"] = "limited"
    assert dc.BBSBot._draft_block_reason(bot, None, None, None, {"category": "suggestion"}) == "limited"


def test_the_suggestion_preview_submit_checks_access():
    """PR 119 council: the /suggest and /report suggest preview's Submit is
    checked again like the interview's Submit."""
    import inspect

    src = inspect.getsource(dc.BBSBot)
    view = src.index("class SuggestSubmitView(discord.ui.View):")
    submit = src.index("result = await _self._submit_interview_with_consent(itx, self.draft)", view)
    assert "_self._draft_block_reason(itx.user, itx.guild, itx.channel, self.draft)" in src[view:submit]


def test_a_blocked_draft_lets_cancel_through_and_does_not_hold_chat():
    """PR 119 council: a member kept from /report can still drop their
    draft by chat, and their other messages go to ordinary chat (which
    refuses report filing) instead of a refusal on every message."""
    import inspect

    src = inspect.getsource(dc.BBSBot.on_message)
    at = src.index("blocked = self._draft_block_reason(")
    block = src[at:at + 1600]
    assert '"cancel", "abandon", max_len=25' in block
    assert "active_draft = None" in block
    assert "_REPORT_BLOCK_REPLIES[blocked]" not in block
