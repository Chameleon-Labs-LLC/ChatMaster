"""Chat reporting reliability fixes (#115)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import app.discord_client as discord_client_module
from app.discord_client import BBSBot
from app.message_intent import detect_new_report_request
from app.report_interview import interview_should_capture
from app.report_notes import github_filing_note
from app.tool_pipeline import AgentLoop, ToolContext, ToolRegistry, ToolResult
from tests.test_discord_client_regressions import _guild_message, make_bot


# --------------------------------------------------------------- AgentLoop
def _resp(content=None, tool_calls=None, finish_reason="stop"):
    msg = {"role": "assistant"}
    if content is not None:
        msg["content"] = content
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"choices": [{"message": msg, "finish_reason": finish_reason}]}


def _call(name, args, call_id="c1", raw=None):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": raw if raw is not None else json.dumps(args)}}


def _report_registry(calls: list):
    reg = ToolRegistry()

    @reg.register(name="create_report", description="file",
                  parameters={"type": "object", "properties": {"title": {"type": "string"}}},
                  execution_mode="deferred")
    async def create_report(*, ctx: ToolContext, **kw) -> ToolResult:
        calls.append(kw)
        return ToolResult(content="queued", status="success", deferred_action={"report": kw})

    return reg


class _Timeout(Exception):
    pass


async def test_loop_retries_once_on_fallback_kwargs():
    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=[_Timeout("slow"), _resp(content="ok")])
    loop = AgentLoop(registry=ToolRegistry(), litellm_client=llm)
    result = await loop.run(
        messages=[{"role": "user", "content": "hi"}], model="report-model",
        fallback_llm_kwargs={"model": "main-model", "max_tokens": 9}, max_completion_tokens=5,
    )
    assert result.text == "ok"
    second = llm.acompletion.await_args_list[1].kwargs
    assert second["model"] == "main-model"
    assert second["max_tokens"] == 9 and "max_completion_tokens" not in second


async def test_loop_raises_when_fallback_also_fails():
    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=[_Timeout("a"), _Timeout("b")])
    loop = AgentLoop(registry=ToolRegistry(), litellm_client=llm)
    with pytest.raises(_Timeout):
        await loop.run(messages=[{"role": "user", "content": "hi"}], model="r",
                       fallback_llm_kwargs={"model": "m"})


async def test_loop_never_retries_a_policy_block():
    class ContentPolicyViolationError(Exception):
        pass

    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=[ContentPolicyViolationError("no")])
    loop = AgentLoop(registry=ToolRegistry(), litellm_client=llm)
    with pytest.raises(ContentPolicyViolationError):
        await loop.run(messages=[{"role": "user", "content": "x"}], model="r",
                       fallback_llm_kwargs={"model": "m"})
    assert llm.acompletion.await_count == 1


async def test_loop_keeps_queued_report_when_follow_up_call_fails():
    calls: list = []
    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=[
        _resp(tool_calls=[_call("create_report", {"title": "t"})], finish_reason="tool_calls"),
        _Timeout("follow-up failed"),
    ])
    loop = AgentLoop(registry=_report_registry(calls), litellm_client=llm)
    result = await loop.run(messages=[{"role": "user", "content": "file it"}], model="m")
    assert result.deferred_actions == [{"report": {"title": "t"}}]
    assert result.follow_up_failed is True  # the caller leaves report mode
    assert result.hit_limit is False


async def test_loop_reports_invalid_tool_arguments_instead_of_calling_with_empty():
    calls: list = []
    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=[
        _resp(tool_calls=[_call("create_report", None, raw='{"title": "cut of')],
              finish_reason="length"),
        _resp(content="retrying later"),
    ])
    loop = AgentLoop(registry=_report_registry(calls), litellm_client=llm)
    result = await loop.run(messages=[{"role": "user", "content": "file it"}], model="m")
    assert calls == []  # the handler never ran with {}
    assert result.tool_calls_made[0].result_status == "error"
    tool_msg = llm.acompletion.await_args_list[1].kwargs["messages"][-1]
    assert "not valid JSON" in tool_msg["content"]


# ------------------------------------------------------ interview capture
NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def _draft(channel_id=10, thread_id=None, age=timedelta(minutes=5)):
    return {"channel_id": str(channel_id) if channel_id else None,
            "thread_id": str(thread_id) if thread_id else None,
            "updated_at": (NOW - age).isoformat()}


def test_interview_captures_mention_in_its_channel():
    assert interview_should_capture(_draft(), channel_id=10, content="it crashes", mentioned=True, now=NOW)


def test_interview_ignores_other_channels():
    assert not interview_should_capture(_draft(), channel_id=11, content="file a bug for CM",
                                        mentioned=True, now=NOW)


def test_interview_follows_its_thread():
    d = _draft(channel_id=10, thread_id=20)
    assert interview_should_capture(d, channel_id=20, content="", mentioned=True, now=NOW)


def test_old_interview_stops_capturing():
    assert not interview_should_capture(_draft(age=timedelta(days=2)), channel_id=10,
                                        content="done", mentioned=True, now=NOW)


def test_control_words_match_whole_words_only():
    d = _draft()
    assert interview_should_capture(d, channel_id=10, content="ok, done", mentioned=False, now=NOW)
    assert interview_should_capture(d, channel_id=10, content="Cancel that", mentioned=False, now=NOW)
    for text in ("I abandoned that idea", "it was undone", "the previewed page", "submitted earlier"):
        assert not interview_should_capture(d, channel_id=10, content=text, mentioned=False, now=NOW), text


def test_draft_without_channel_keeps_old_behaviour():
    d = _draft(channel_id=None)
    assert interview_should_capture(d, channel_id=99, content="", mentioned=True, now=NOW)


# ------------------------------------------------------------- intent
@pytest.mark.parametrize("text", [
    "report ChatMaster bug at 00:19",
    "report - QS - suggestion - printing label - details",
    "please report cm: the help is wrong",
])
def test_report_followed_by_project_starts_report(text):
    assert detect_new_report_request(text)


@pytest.mark.parametrize("text", ["report this user", "my report card", "report cards are due", "reporting in"])
def test_report_without_project_is_not_a_report(text):
    assert not detect_new_report_request(text)


# --------------------------------------------------------- filing note
def test_filing_note_silent_when_not_needed():
    assert github_filing_note(wanted=False, configured=False, github_url=None, cap_notice=None) is None
    assert github_filing_note(wanted=True, configured=True, github_url="u", cap_notice=None) is None
    assert github_filing_note(wanted=True, configured=True, github_url=None, cap_notice="cap") is None


def test_filing_note_explains_missing_token_and_failure():
    assert "not set up" in github_filing_note(wanted=True, configured=False, github_url=None, cap_notice=None)
    assert "failed" in github_filing_note(wanted=True, configured=True, github_url=None, cap_notice=None)


# ------------------------------------------------------ report mode exit
def test_llm_failure_leaves_report_mode():
    marker = {"role": "user", "content": "file a bug for CM"}
    s = SimpleNamespace(in_report=True, report_start_turn=marker)
    BBSBot._leave_report_mode_after_llm_failure(s, 1)
    assert s.in_report is False
    # the marker is retired, so a stale preview's confirm/cancel no longer
    # matches it and cannot clear later ordinary chat
    assert s.report_start_turn is None
    BBSBot._leave_report_mode_after_llm_failure(None, 1)  # no session: no error


# ------------------------------------------------ synthetic relay draft
async def test_relay_draft_is_created_closed_and_filled():
    bot = object.__new__(BBSBot)
    bot.storage = SimpleNamespace(
        create_report_draft=AsyncMock(return_value=3),
        get_report_draft=AsyncMock(return_value={"id": 3}),
    )
    bot._maybe_log_and_notify_report_start = AsyncMock(side_effect=RuntimeError("relay down"))
    message = SimpleNamespace(content="file a bug for CM", channel=SimpleNamespace(id=5))
    request = SimpleNamespace(project="ChatMaster", category="error", title="t", details="d")
    with pytest.raises(RuntimeError):
        await bot._log_chat_report_notification(message, SimpleNamespace(id=1), SimpleNamespace(id=2), request)
    # Closed and filled in the one insert: no later write can be refused, and
    # a failed relay leaves no active draft behind.
    kwargs = bot.storage.create_report_draft.await_args.kwargs
    assert kwargs["closed"] is True
    assert (kwargs["title"], kwargs["description"]) == ("t", "d")


# ------------------------------------------------------ direct filing path
def _direct_bot(monkeypatch, *, configured: bool, issue_url):
    bot = make_bot()
    bot.storage.get_report_repo = AsyncMock(return_value=(1, "ChatMaster", "owner/repo", ["error"], True))
    bot.storage.create_report = AsyncMock(return_value=7)
    bot.storage.update_report_target_repo = AsyncMock()
    bot.storage.update_report_github_url = AsyncMock()
    # Every target of the guild is read in one query
    # (name, repo, enabled, categories, public, private_repo).
    bot.storage.list_report_target_rows = AsyncMock(
        return_value=[("ChatMaster", "owner/repo", True, ["error"], False, None)]
    )
    # No other server protects owner/repo, so the plain target files as before.
    bot.storage.report_repo_protected_anywhere = AsyncMock(return_value=False)
    bot.storage.set_report_visibility = AsyncMock()
    bot.decision_model = None
    bot._notify_admins_mods_report = AsyncMock()
    bot._log_chat_report_notification = AsyncMock(side_effect=RuntimeError("relay down"))

    class _Client:
        def __init__(self, repo):
            self.repo = repo
            self.is_configured = configured

    import app.github_issues as gh
    import app.report_filing as report_filing
    monkeypatch.setattr(gh, "GitHubIssueClient", _Client)
    # The chat tool files through app.report_filing.file_report_issue.
    monkeypatch.setattr(report_filing, "GitHubIssueClient", _Client)
    monkeypatch.setattr(report_filing, "create_capped_issue", AsyncMock(return_value=(issue_url, None)))
    monkeypatch.setattr(discord_client_module, "repo_is_public", AsyncMock(return_value=False))
    return bot


async def _file_directly(bot):
    return await bot._execute_report_creation(
        SimpleNamespace(project="ChatMaster", category="error", title="title", details="d"),
        guild=SimpleNamespace(id=42, name="Guild"),
        user=SimpleNamespace(id=200, name="leland", display_name="Leland", discriminator="0"),
        message=_guild_message("quick error for CM"),
        skip_confirmation=True,
    )


async def test_relay_failure_does_not_fail_a_filed_report(monkeypatch):
    bot = _direct_bot(monkeypatch, configured=True, issue_url="https://x/1")
    result = await _file_directly(bot)
    assert result.startswith("✅ Created report **#7**")
    assert "failed" not in result
    # CodeRabbit round 1 (A5): the URL was stored, and the relay was tried once.
    bot.storage.update_report_github_url.assert_awaited_once_with(7, "https://x/1")
    bot._log_chat_report_notification.assert_awaited_once()


async def test_github_failure_is_reported(monkeypatch):
    result = await _file_directly(_direct_bot(monkeypatch, configured=True, issue_url=None))
    assert "creating the GitHub issue failed" in result


async def test_missing_github_token_is_reported(monkeypatch):
    result = await _file_directly(_direct_bot(monkeypatch, configured=False, issue_url=None))
    assert "not set up" in result


# ------------------------------------------- council follow-ups (Neon)
async def test_policy_block_propagates_even_with_a_queued_report():
    class ContentPolicyViolationError(Exception):
        pass

    calls: list = []
    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=[
        _resp(tool_calls=[_call("create_report", {"title": "t"})]),
        ContentPolicyViolationError("blocked"),
    ])
    loop = AgentLoop(registry=_report_registry(calls), litellm_client=llm)
    with pytest.raises(ContentPolicyViolationError):
        await loop.run(messages=[{"role": "user", "content": "file it"}], model="m")


async def test_invalid_arguments_are_not_sent_back_verbatim():
    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=[
        _resp(tool_calls=[_call("create_report", None, raw='{"title": "cut of')],
              finish_reason="length"),
        _resp(content="ok"),
    ])
    loop = AgentLoop(registry=_report_registry([]), litellm_client=llm)
    await loop.run(messages=[{"role": "user", "content": "file it"}], model="m")
    history = llm.acompletion.await_args_list[1].kwargs["messages"]
    assistant = next(m for m in history if m.get("tool_calls"))
    assert assistant["tool_calls"][0]["function"]["arguments"] == "{}"


def test_report_project_phrasing_switches_reports():
    from app.message_intent import report_request_names_project, report_request_project, starts_new_report

    assert report_request_project("report ChatMaster bug at 00:19") == "chatmaster"
    assert report_request_project("report - QS - suggestion") is not None
    assert report_request_names_project("report the ChatMaster bug")
    assert starts_new_report("report ChatMaster bug", active_start="bug for QS")
    assert not starts_new_report("report a bug", active_start="bug for QS")


def test_interview_captures_in_thread_created_from_its_channel():
    # thread-on-address moved a mention posted in channel 10 into thread 99
    assert interview_should_capture(_draft(channel_id=10), channel_id=99, posted_channel_id=10,
                                    content="", mentioned=True, now=NOW)
    assert not interview_should_capture(_draft(channel_id=10), channel_id=99, posted_channel_id=11,
                                        content="", mentioned=True, now=NOW)


def test_interview_ignores_other_threads_under_its_channel():
    # a message posted directly in sibling thread 77 of channel 10 is chat
    assert not interview_should_capture(_draft(channel_id=10), channel_id=77,
                                        content="done", mentioned=True, now=NOW)


# ------------------------------------------ CodeRabbit follow-ups (#123)
def test_report_project_named_first_wins():
    from app.message_intent import report_request_project, starts_new_report

    assert report_request_project("report CM bug with ImageAI integration") == "chatmaster"
    assert starts_new_report("report CM bug with ImageAI integration", active_start="bug for IAI")
    assert report_request_project("bug with IAI") == "imageai"


async def test_empty_argument_string_runs_as_empty_object():
    calls: list = []
    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=[
        _resp(tool_calls=[_call("create_report", None, raw="")]),
        _resp(content="done"),
    ])
    loop = AgentLoop(registry=_report_registry(calls), litellm_client=llm)
    await loop.run(messages=[{"role": "user", "content": "x"}], model="m")
    assert calls == [{}]
    history = llm.acompletion.await_args_list[1].kwargs["messages"]
    assistant = next(m for m in history if m.get("tool_calls"))
    assert assistant["tool_calls"][0]["function"]["arguments"] == "{}"


async def test_policy_block_subclass_is_never_retried():
    class ContentPolicyViolationError(Exception):
        pass

    class ProviderRefusal(ContentPolicyViolationError):
        pass

    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=[ProviderRefusal("no")])
    loop = AgentLoop(registry=ToolRegistry(), litellm_client=llm)
    with pytest.raises(ProviderRefusal):
        await loop.run(messages=[{"role": "user", "content": "x"}], model="r",
                       fallback_llm_kwargs={"model": "m"})
    assert llm.acompletion.await_count == 1


async def test_fallback_runs_even_after_the_budget_is_spent(monkeypatch):
    import app.tool_pipeline as tp

    clock = {"t": 0.0}
    monkeypatch.setattr(tp.time, "monotonic", lambda: clock["t"])

    async def slow_then_ok(**kw):
        if kw["model"] == "report-model":
            clock["t"] += 120  # the failed call used the whole budget
            raise _Timeout("slow")
        return _resp(content="fallback ok")

    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=slow_then_ok)
    loop = AgentLoop(registry=ToolRegistry(), litellm_client=llm)
    result = await loop.run(messages=[{"role": "user", "content": "hi"}], model="report-model",
                            fallback_llm_kwargs={"model": "main-model"})
    assert result.text == "fallback ok"
    assert llm.acompletion.await_count == 2


def test_interview_handler_control_words_are_whole_words():
    from app.report_interview import has_control_word

    assert has_control_word("cancel", "cancel", "abandon")
    assert has_control_word("ok that's all", "done", "that's all")
    assert not has_control_word("the uncancelled job remains visible", "cancel", "abandon")
    assert not has_control_word("it was undone", "done")


async def test_fallback_after_a_slow_failure_still_gets_tools(monkeypatch):
    """The loop has no time budget, so however long the failed call took,
    the fallback model runs with the same tools."""
    import app.tool_pipeline as tp

    clock = {"t": 0.0}
    monkeypatch.setattr(tp.time, "monotonic", lambda: clock["t"])

    async def slow_then_ok(**kw):
        if kw["model"] == "report-model":
            clock["t"] += 3600
            raise _Timeout("slow")
        return _resp(content="answer only")

    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=slow_then_ok)
    loop = AgentLoop(registry=_report_registry([]), litellm_client=llm)
    result = await loop.run(messages=[{"role": "user", "content": "hi"}], model="report-model",
                            fallback_llm_kwargs={"model": "main-model"})
    assert result.text == "answer only"
    assert result.hit_limit is False
    assert llm.acompletion.await_args_list[1].kwargs["tools"]


def test_is_policy_block_matches_names_and_subclasses():
    from app.tool_pipeline import is_policy_block

    class ContentPolicyViolationError(Exception):
        pass

    class Refusal(ContentPolicyViolationError):
        pass

    class LLMBlockedError(Exception):
        pass

    assert is_policy_block(Refusal("x"))
    assert is_policy_block(LLMBlockedError("x"))
    assert not is_policy_block(_Timeout("x"))


# ------------------------------------- CodeRabbit full review (#123, 2999dc8)
def test_report_command_must_lead_to_name_the_project():
    from app.message_intent import report_request_project, starts_new_report

    text = "bug for CM: the report ImageAI generates is empty"
    assert report_request_project(text) == "chatmaster"
    assert not starts_new_report(text, active_start="bug for CM")
    assert report_request_project("please report ChatMaster bug at 00:19") == "chatmaster"


@pytest.mark.asyncio
async def test_thread_on_address_stores_the_new_thread_on_the_draft():
    from app.discord_client import _ChannelOverrideMessageProxy

    bot = make_bot()
    bot.storage.bind_draft_thread = AsyncMock(return_value=True)
    original = SimpleNamespace(channel=SimpleNamespace(id=10))
    proxy = _ChannelOverrideMessageProxy(original, SimpleNamespace(id=99))
    draft = _draft(channel_id=10)
    draft["id"] = 5

    await bot._adopt_interview_thread(proxy, draft)

    bot.storage.bind_draft_thread.assert_awaited_once_with(5, 99)
    # a later reply posted straight in thread 99 now reaches the interview
    assert interview_should_capture(draft, channel_id=99, content="done", mentioned=True, now=NOW)
    # sibling thread 77 under channel 10 still does not
    assert not interview_should_capture(draft, channel_id=77, content="done", mentioned=True, now=NOW)


@pytest.mark.asyncio
async def test_adopt_thread_leaves_plain_messages_and_known_threads_alone():
    from app.discord_client import _ChannelOverrideMessageProxy

    bot = make_bot()
    bot.storage.bind_draft_thread = AsyncMock(return_value=True)
    await bot._adopt_interview_thread(SimpleNamespace(channel=SimpleNamespace(id=10)), {"id": 5})
    draft = {"id": 5, "thread_id": 42}
    proxy = _ChannelOverrideMessageProxy(SimpleNamespace(channel=SimpleNamespace(id=10)), SimpleNamespace(id=99))
    await bot._adopt_interview_thread(proxy, draft)
    bot.storage.bind_draft_thread.assert_not_awaited()
    assert draft["thread_id"] == 42


# ------------------------------------------------ refused draft edit reply
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, expected, absent",
    [
        ("submitting", "being submitted right now", "already"),
        ("active", "The draft is open again", "right now"),
        ("submitted", "already submitted", "being submitted"),
        ("abandoned", "already closed", "being submitted"),
    ],
)
async def test_refused_draft_edit_reply_matches_the_draft_status(status, expected, absent):
    # A draft that Submit still holds may come back to active, so the reply
    # must not call it filed or closed.
    bot = object.__new__(BBSBot)
    bot.storage = SimpleNamespace(get_report_draft=AsyncMock(return_value={"id": 5, "status": status}))
    message = SimpleNamespace(reply=AsyncMock())
    await bot._reply_draft_edit_not_saved(message, {"id": 5})
    text = message.reply.await_args.args[0]
    assert expected in text and absent not in text
    assert "**not** added" in text
    # The reply states what happened and gives no recovery steps: none of
    # them is safe for every case (privacy, which draft is open, what it holds).
    for advice in ("/report", "/feedback", "again.", "mention me"):
        assert advice not in text.replace("open again.", "")


@pytest.mark.asyncio
async def test_refused_edit_reply_says_what_part_of_the_message_was_saved():
    bot = object.__new__(BBSBot)
    bot.storage = SimpleNamespace(get_report_draft=AsyncMock(return_value={"id": 5, "status": "submitting"}))
    message = SimpleNamespace(reply=AsyncMock())
    await bot._reply_draft_edit_not_saved(message, {"id": 5}, attachments_saved=1)
    text = message.reply.await_args.args[0]
    assert "only 1 attachment(s) of this message" in text and "rest of the message was **not** added" in text
    assert "first" not in text


# ------------------------------- #35: an edit that arrives during a Submit
def _bot_with_draft_status(status):
    bot = object.__new__(BBSBot)
    state = {"status": status, "title": "T"}
    bot.storage = SimpleNamespace(
        get_report_draft=AsyncMock(
            side_effect=lambda _id: {"id": 5, "status": state["status"], "title": state["title"]},
        ),
    )
    return bot, state


async def _settle():
    import asyncio
    for _ in range(10):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_edit_refused_during_submit_lands_when_the_draft_comes_back():
    import asyncio

    bot, state = _bot_with_draft_status("submitting")
    done = asyncio.Event()
    bot._interview_submit_events()[5] = done
    write = AsyncMock(side_effect=lambda **_: state["status"] == "active")
    task = asyncio.create_task(bot._draft_write_after_submit(5, write))
    for _ in range(5):
        await asyncio.sleep(0)
    assert not task.done() and write.await_count == 1  # waiting for the Submit
    state["status"] = "active"  # the Submit filed nothing and handed the draft back
    done.set()
    assert await task is True and write.await_count == 2


@pytest.mark.asyncio
async def test_edit_refused_during_submit_stays_refused_when_the_report_was_filed():
    import asyncio

    bot, state = _bot_with_draft_status("submitting")
    done = asyncio.Event()
    bot._interview_submit_events()[5] = done
    write = AsyncMock(return_value=False)
    task = asyncio.create_task(bot._draft_write_after_submit(5, write))
    await _settle()
    state["status"] = "submitted"  # the Submit filed it
    done.set()
    assert await task is False
    assert write.await_count == 1  # no write is tried on a filed draft


@pytest.mark.asyncio
async def test_edit_is_retried_when_the_submit_already_handed_the_draft_back():
    # The Submit ended between the refused write and the look at its event.
    bot, _ = _bot_with_draft_status("active")
    write = AsyncMock(side_effect=[False, True])
    assert await bot._draft_write_after_submit(5, write) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["abandoned", "submitted", None])
async def test_refused_edit_does_not_wait_for_a_submit_that_does_not_hold_the_draft(status):
    import asyncio

    # A Submit press is open (asking its reporter), but the draft was closed.
    bot, _ = _bot_with_draft_status(status)
    bot._interview_submit_events()[5] = asyncio.Event()  # never set
    write = AsyncMock(return_value=False)
    assert await asyncio.wait_for(bot._draft_write_after_submit(5, write), 2) is False
    assert write.await_count == 1


@pytest.mark.asyncio
async def test_refused_edit_with_no_submit_event_is_not_waited_for():
    bot, _ = _bot_with_draft_status("submitting")
    write = AsyncMock(return_value=False)
    assert await bot._draft_write_after_submit(5, write) is False
    assert write.await_count == 1


# ----------------------------- #53: replays across Submits and corrections
@pytest.mark.asyncio
async def test_refused_edit_waits_out_a_second_submit():
    import asyncio

    bot, state = _bot_with_draft_status("submitting")
    events = bot._interview_submit_events()
    first = events[5] = asyncio.Event()
    write = AsyncMock(side_effect=lambda **_: state["status"] == "active")
    task = asyncio.create_task(bot._draft_write_after_submit(5, write))
    await _settle()
    # The first Submit ends; a second press claims the draft before the retry.
    second = events[5] = asyncio.Event()
    first.set()
    await _settle()
    assert not task.done() and write.await_count == 1
    state["status"] = "active"  # the second Submit hands it back too
    second.set()
    assert await task is True and write.await_count == 2


@pytest.mark.asyncio
async def test_refused_edit_is_not_replayed_over_a_later_change():
    import asyncio

    bot, state = _bot_with_draft_status("submitting")
    done = bot._interview_submit_events()[5] = asyncio.Event()
    write = AsyncMock(side_effect=lambda **_: state["status"] == "active")
    task = asyncio.create_task(bot._draft_write_after_submit(5, write))
    await _settle()
    # Handed back, and a later message corrected the draft before this replay.
    state.update(status="active", title="Corrected later")
    done.set()
    assert await task is False and write.await_count == 1


@pytest.mark.asyncio
async def test_refused_edit_stops_waiting_after_a_few_submits():
    import asyncio

    bot, _ = _bot_with_draft_status("submitting")
    events = bot._interview_submit_events()
    write = AsyncMock(return_value=False)
    ev = events[5] = asyncio.Event()
    ev.set()  # every Submit ends at once, and another always holds the draft
    assert await asyncio.wait_for(bot._draft_write_after_submit(5, write), 2) is False
    assert write.await_count == 1


@pytest.mark.asyncio
async def test_replay_writes_only_to_the_version_it_checked():
    bot, state = _bot_with_draft_status("active")
    bot.storage.get_report_draft = AsyncMock(
        return_value={"id": 5, "status": "active", "title": "T", "updated_at": "v2"},
    )
    write = AsyncMock(side_effect=[False, True])
    assert await bot._draft_write_after_submit(5, write) is True
    assert write.await_args_list[0].kwargs == {}
    assert write.await_args_list[1].kwargs == {"if_updated_at": "v2"}


@pytest.mark.asyncio
async def test_a_submit_that_ends_between_the_reads_is_not_mistaken_for_none():
    """The event is looked up before the draft: a Submit that releases in
    between leaves an active draft, which is written."""
    import asyncio

    bot, state = _bot_with_draft_status("active")
    ev = bot._interview_submit_events()[5] = asyncio.Event()

    async def read(_id):
        bot._interview_submit_events().pop(5, None)  # the Submit ends now
        ev.set()
        return {"id": 5, "status": state["status"], "title": "T"}

    bot.storage.get_report_draft = AsyncMock(side_effect=read)
    write = AsyncMock(side_effect=[False, True])
    assert await bot._draft_write_after_submit(5, write) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["submit", "done", "pause", "preview"])
async def test_held_draft_control_words_get_the_pending_note(text):
    bot = object.__new__(BBSBot)
    message = SimpleNamespace(content=text, guild=SimpleNamespace(id=1), reply=AsyncMock())
    await bot._handle_interview_message(message, {"id": 5, "status": "submitting"})
    message.reply.assert_awaited_once_with(
        discord_client_module.INTERVIEW_SUBMIT_PENDING_NOTE, mention_author=False,
    )


def test_draft_content_ignores_status_and_stamps():
    a = {"title": "T", "fields": {"b": 1, "a": 2}, "status": "active", "updated_at": "1"}
    b = {"title": "T", "fields": {"a": 2, "b": 1}, "status": "submitting", "updated_at": "2"}
    assert discord_client_module._draft_content(a) == discord_client_module._draft_content(b)
    assert discord_client_module._draft_content(a) != discord_client_module._draft_content(dict(a, title="U"))


# ------------------------- #34: /report abandon while a suggestion is read
def test_abandon_drops_a_suggestion_that_is_still_being_read():
    bot = object.__new__(BBSBot)
    token = bot._begin_suggestion_seed(1, 7)
    assert bot._cancel_suggestion_seed(1, 7) is True
    assert bot._finish_suggestion_seed(1, 7, token) is False  # no draft is created
    assert bot._cancel_suggestion_seed(1, 7) is False  # nothing left to drop


def test_suggestion_read_that_was_not_abandoned_creates_its_draft():
    bot = object.__new__(BBSBot)
    token = bot._begin_suggestion_seed(1, 7)
    assert bot._cancel_suggestion_seed(2, 7) is False  # another guild's abandon
    assert bot._cancel_suggestion_seed(1, 8) is False  # another user's abandon
    assert bot._finish_suggestion_seed(1, 7, token) is True
    assert bot._suggestion_seeds() == {}


def test_a_second_suggestion_read_replaces_the_first():
    bot = object.__new__(BBSBot)
    first = bot._begin_suggestion_seed(1, 7)
    second = bot._begin_suggestion_seed(1, 7)
    assert bot._finish_suggestion_seed(1, 7, first) is False
    assert bot._finish_suggestion_seed(1, 7, second) is True


# ---------------------------------------------------------------------------
# A draft left in "submitting" by a restart is not routed to (#53 review)
# ---------------------------------------------------------------------------

def _routing_bot():
    from app.discord_client import BBSBot
    return object.__new__(BBSBot)


def test_held_draft_with_live_submit_is_routed():
    import asyncio
    bot = _routing_bot()
    bot._interview_submit_events()[5] = asyncio.Event()
    draft = {"id": 5, "status": "submitting"}
    assert bot._routable_draft(draft) is draft


def test_orphaned_submitting_draft_is_not_routed(caplog):
    bot = _routing_bot()
    draft = {"id": 6, "status": "submitting"}
    assert bot._routable_draft(draft) is None
    assert bot._routable_draft(draft) is None
    assert caplog.text.count("held in submitting with no Submit running") == 1


def test_active_draft_is_routed_without_a_submit():
    bot = _routing_bot()
    draft = {"id": 7, "status": "active"}
    assert bot._routable_draft(draft) is draft
    assert bot._routable_draft(None) is None
