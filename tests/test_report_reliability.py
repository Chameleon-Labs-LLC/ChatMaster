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


async def test_failed_link_bookkeeping_does_not_fail_a_filed_report(monkeypatch, caplog):
    """#77: the issue exists, so a failed row update is logged, not reported
    as a failure to create the report (which would invite a duplicate)."""
    monkeypatch.setattr(discord_client_module.asyncio, "sleep", AsyncMock())
    bot = _direct_bot(monkeypatch, configured=True, issue_url="https://x/1")
    bot.storage.update_report_github_url = AsyncMock(side_effect=RuntimeError("database is locked"))
    with caplog.at_level("ERROR"):
        result = await _file_directly(bot)
    assert result.startswith("✅ Created report **#7**")
    assert bot.storage.update_report_github_url.await_count == 3
    assert any("https://x/1" in r.getMessage() and "could not be stored" in r.getMessage() for r in caplog.records)


async def test_link_bookkeeping_is_retried(monkeypatch):
    monkeypatch.setattr(discord_client_module.asyncio, "sleep", AsyncMock())
    bot = make_bot()
    bot.storage.update_report_github_url = AsyncMock(side_effect=[RuntimeError("locked"), None])
    assert await bot._record_issue_url(7, "https://x/1") is True
    assert bot.storage.update_report_github_url.await_count == 2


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
    state = {"status": status}
    bot.storage = SimpleNamespace(
        get_report_draft=AsyncMock(side_effect=lambda _id: {"id": 5, "status": state["status"]}),
    )
    return bot, state


@pytest.mark.asyncio
async def test_edit_refused_during_submit_lands_when_the_draft_comes_back():
    import asyncio

    bot, state = _bot_with_draft_status("submitting")
    done = asyncio.Event()
    bot._interview_submit_events()[5] = done
    write = AsyncMock(side_effect=lambda: state["status"] == "active")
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
    done.set()
    state["status"] = "submitting"
    assert await bot._draft_write_after_submit(5, write) is False
    assert write.await_count == 1  # never offered to a draft its Submit still holds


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


# ----------------------------- #53: replays around more than one Submit press
@pytest.mark.asyncio
async def test_edit_waits_for_a_second_submit_press_that_claimed_the_draft():
    import asyncio

    bot, state = _bot_with_draft_status("submitting")
    first, second = asyncio.Event(), asyncio.Event()
    bot._interview_submit_events()[5] = first
    write = AsyncMock(side_effect=lambda: state["status"] == "active")
    task = asyncio.create_task(bot._draft_write_after_submit(5, write))
    for _ in range(5):
        await asyncio.sleep(0)
    # The first press ends, and a second press claims the draft before the retry.
    bot._interview_submit_events()[5] = second
    first.set()
    for _ in range(10):
        await asyncio.sleep(0)
    assert not task.done()
    state["status"] = "active"
    second.set()
    assert await task is True


@pytest.mark.asyncio
async def test_replayed_edit_is_dropped_when_the_draft_changed_meanwhile():
    bot = object.__new__(BBSBot)
    stored = {"id": 5, "status": "active", "title": "new title", "description": "d", "fields": {"steps": "a"}}
    bot.storage = SimpleNamespace(get_report_draft=AsyncMock(return_value=stored))
    read = {"id": 5, "title": "old title", "description": "d", "fields": {"steps": "a"}}

    write = AsyncMock(side_effect=[False, True])
    assert await bot._draft_write_after_submit(
        5, write, read_against=read, changes={"title": "mine", "fields": {}}) is False
    assert write.await_count == 1  # the later correction to the title is kept

    # An edit to something that did not change is replayed.
    write = AsyncMock(side_effect=[False, True])
    assert await bot._draft_write_after_submit(
        5, write, read_against=read, changes={"description": "more", "fields": {"steps": "b"}}) is True

    # A changed description alone does not drop it: most messages rewrite it.
    stored["description"] = "rewritten by another held message"
    write = AsyncMock(side_effect=[False, True])
    assert await bot._draft_write_after_submit(
        5, write, read_against=read, changes={"description": "more", "fields": {}}) is True

    # A changed field the edit would set also drops it.
    stored["fields"] = {"steps": "z"}
    write = AsyncMock(side_effect=[False, True])
    assert await bot._draft_write_after_submit(
        5, write, read_against=read, changes={"fields": {"steps": "b"}}) is False


# ------------- council on PR 80: comparing and writing a replay are one step
async def _real_draft(tmp_path, **kwargs):
    from app.storage import Storage

    storage = Storage(str(tmp_path / "drafts.sqlite3"))
    await storage.init()
    draft_id = await storage.create_report_draft(1, 7, title="original", **kwargs)
    return storage, draft_id


async def _set_status(storage, draft_id, status):
    async with storage.get_connection() as db:
        await db.execute("UPDATE report_drafts SET status = ? WHERE id = ?", (status, draft_id))
        await db.commit()


async def test_storage_refuses_a_draft_write_made_on_a_stale_copy(tmp_path):
    storage, draft_id = await _real_draft(tmp_path)
    copy = await storage.get_report_draft(draft_id)
    assert await storage.update_report_draft(draft_id, title="correction") is True
    assert await storage.update_report_draft(
        draft_id, title="stale", fields={"steps": "x"}, expected_updated_at=copy["updated_at"]) is False
    now = await storage.get_report_draft(draft_id)
    assert now["title"] == "correction" and not now["fields"]
    assert await storage.update_report_draft(
        draft_id, title="fresh", expected_updated_at=now["updated_at"]) is True
    assert (await storage.get_report_draft(draft_id))["title"] == "fresh"
    await storage.close_all_connections()


async def test_two_replays_held_by_one_submit_cannot_both_land(tmp_path):
    import asyncio

    storage, draft_id = await _real_draft(tmp_path)
    bot = object.__new__(BBSBot)
    bot.storage = storage
    read = await storage.get_report_draft(draft_id)
    await _set_status(storage, draft_id, "submitting")
    waiting = 0

    class _Held(asyncio.Event):
        async def wait(self):
            nonlocal waiting
            waiting += 1
            return await super().wait()

    done = _Held()
    bot._interview_submit_events()[draft_id] = done

    def edit(title):
        return bot._draft_write_after_submit(
            draft_id,
            lambda **only_if: storage.update_report_draft(draft_id, title=title, **only_if),
            read_against=read, changes={"title": title, "fields": {}},
        )

    tasks = [asyncio.create_task(edit("older")), asyncio.create_task(edit("newer"))]
    for _ in range(500):  # both were refused and now wait for the Submit
        if waiting == 2:
            break
        await asyncio.sleep(0.01)
    assert waiting == 2 and not any(t.done() for t in tasks)
    await _set_status(storage, draft_id, "active")  # the Submit filed nothing
    done.set()
    results = await asyncio.gather(*tasks)
    assert sorted(results) == [False, True]
    landed = "older" if results[0] else "newer"
    assert (await storage.get_report_draft(draft_id))["title"] == landed
    await storage.close_all_connections()


async def test_replay_is_dropped_when_a_second_submit_holds_the_corrected_draft():
    import asyncio

    # Submit 1 handed the draft back, a correction changed the title, and
    # Submit 2 claimed it before this edit looked again.
    bot = object.__new__(BBSBot)
    rows = iter([
        {"id": 5, "status": "submitting", "title": "old", "fields": {}},
        {"id": 5, "status": "submitting", "title": "corrected", "fields": {}},
    ])
    bot.storage = SimpleNamespace(get_report_draft=AsyncMock(side_effect=lambda _id: next(rows)))
    first = asyncio.Event()
    first.set()
    bot._interview_submit_events()[5] = first
    write = AsyncMock(return_value=False)
    assert await bot._draft_write_after_submit(
        5, write, read_against={"title": "old", "fields": {}},
        changes={"title": "mine", "fields": {}}) is False
    assert write.await_count == 1


async def test_replay_gives_up_after_three_submit_presses():
    import asyncio

    bot, _ = _bot_with_draft_status("submitting")
    events = bot._interview_submit_events()
    waits = 0

    class _Press(asyncio.Event):
        async def wait(self):
            nonlocal waits
            waits += 1
            events[5] = _Press()  # the next press claims the draft at once
            return True

    events[5] = _Press()
    write = AsyncMock(return_value=False)
    assert await asyncio.wait_for(bot._draft_write_after_submit(5, write), 2) is False
    assert waits == 3 and write.await_count == 1


# -------------- council on PR 80: the link is logged when a cancel cuts in
async def test_link_is_logged_when_the_write_fails_after_its_caller_was_cancelled(caplog):
    import asyncio

    release = asyncio.Event()

    async def slow_failing_write(report_id, url):
        await release.wait()
        raise RuntimeError("locked")

    bot = make_bot()
    bot.storage.update_report_github_url = slow_failing_write
    task = asyncio.create_task(bot._record_issue_url(7, "https://x/issues/9"))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with caplog.at_level("ERROR", logger="app.discord_client"):
        release.set()
        for _ in range(5):
            await asyncio.sleep(0)
    assert any("https://x/issues/9" in r.getMessage() and "Report 7" in r.getMessage() for r in caplog.records)


async def test_link_write_that_finishes_after_a_cancel_logs_nothing(caplog):
    import asyncio

    release = asyncio.Event()
    stored = []

    async def slow_write(report_id, url):
        await release.wait()
        stored.append(url)

    bot = make_bot()
    bot.storage.update_report_github_url = slow_write
    task = asyncio.create_task(bot._record_issue_url(7, "https://x/issues/9"))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # The unfinished write is held strongly until it ends.
    assert len(bot._detached_issue_link_writes) == 1
    with caplog.at_level("ERROR", logger="app.discord_client"):
        release.set()
        for _ in range(5):
            await asyncio.sleep(0)
    assert stored == ["https://x/issues/9"] and not caplog.records
    assert not bot._detached_issue_link_writes


async def test_link_is_logged_when_cancelled_between_tries(caplog):
    import asyncio

    bot = make_bot()
    bot.storage.update_report_github_url = AsyncMock(side_effect=RuntimeError("locked"))
    with caplog.at_level("WARNING", logger="app.discord_client"):
        task = asyncio.create_task(bot._record_issue_url(7, "https://x/issues/9"))
        for _ in range(500):  # the first try failed; now in the pause before the next
            if any("trying again" in r.getMessage() for r in caplog.records):
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert bot.storage.update_report_github_url.await_count == 1
    errors = [r for r in caplog.records if r.levelname == "ERROR"]
    assert len(errors) == 1 and "https://x/issues/9" in errors[0].getMessage()


# ---------------------------------------------------------------------------
# A draft left in "submitting" by a restart is not routed to (#53 review)
# ---------------------------------------------------------------------------

def _routing_bot(*rows):
    """A bot whose draft lookup returns each of `rows` in turn, then the last."""
    bot = object.__new__(BBSBot)
    left = list(rows)

    async def lookup(guild_id, user_id, *, include_submitting=False):
        assert include_submitting
        return left.pop(0) if len(left) > 1 else left[0]
    bot.storage = SimpleNamespace(get_active_draft_for_user=lookup)
    return bot


async def test_held_draft_with_live_submit_is_routed():
    import asyncio
    draft = {"id": 5, "status": "submitting"}
    bot = _routing_bot(draft)
    bot._interview_submit_events()[5] = asyncio.Event()
    assert await bot._draft_for_message(1, 7) is draft


async def test_orphaned_submitting_draft_is_not_routed(caplog):
    bot = _routing_bot({"id": 6, "status": "submitting"})
    assert await bot._draft_for_message(1, 7) is None
    assert await bot._draft_for_message(1, 7) is None
    assert caplog.text.count("held in submitting with no Submit running") == 1


async def test_active_draft_is_routed_without_a_submit():
    draft = {"id": 7, "status": "active"}
    assert await _routing_bot(draft)._draft_for_message(1, 7) is draft
    assert await _routing_bot(None)._draft_for_message(1, 7) is None


async def test_draft_handed_back_during_the_lookup_is_routed(caplog):
    """The read saw "submitting", but the Submit ended before it was checked."""
    back = {"id": 5, "status": "active"}
    bot = _routing_bot({"id": 5, "status": "submitting"}, back)
    assert await bot._draft_for_message(1, 7) is back
    assert "no Submit running" not in caplog.text


@pytest.mark.parametrize("ends_as,follow_up", [("active", True), ("submitted", False)])
async def test_message_with_nothing_to_save_waits_for_the_submit(monkeypatch, ends_as, follow_up):
    import asyncio
    import app.report_interview as ri

    bot, state = _bot_with_draft_status("submitting")
    bot._maybe_log_and_notify_report_start = AsyncMock()
    bot.llm_client = None
    monkeypatch.setattr(ri, "extract_from_message", AsyncMock(return_value={}))
    ask = AsyncMock(return_value="What happened next?")
    monkeypatch.setattr(ri, "generate_follow_up", ask)
    done = bot._interview_submit_events()[5] = asyncio.Event()
    message = SimpleNamespace(content="thanks", guild=SimpleNamespace(id=1), attachments=[],
                              reply=AsyncMock())
    task = asyncio.create_task(
        bot._handle_interview_message(message, {"id": 5, "status": "submitting"}))
    for _ in range(20):
        await asyncio.sleep(0)
    assert not task.done()
    ask.assert_not_awaited()
    state["status"] = ends_as
    done.set()
    await task
    assert ask.await_count == (1 if follow_up else 0)
    bot._maybe_log_and_notify_report_start.assert_not_awaited()
    reply = message.reply.await_args.args[0]
    if not follow_up:
        # Nothing was lost: a plain note, not a warning (#82).
        assert reply == "✅ Draft #5 has been filed." and "⚠️" not in reply


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["submit", "done", "pause", "preview"])
async def test_held_draft_control_words_get_the_pending_note(text):
    bot = object.__new__(BBSBot)
    message = SimpleNamespace(content=text, guild=SimpleNamespace(id=1), reply=AsyncMock())
    await bot._handle_interview_message(message, {"id": 5, "status": "submitting"})
    message.reply.assert_awaited_once_with(
        discord_client_module.INTERVIEW_SUBMIT_PENDING_NOTE, mention_author=False,
    )


# ---------------------------------------------------------------------------
# #82: control words, the soft note, known orphans
# ---------------------------------------------------------------------------

def test_only_a_short_message_is_an_interview_command():
    from app.report_interview import is_interview_command

    assert is_interview_command("submit", "done", "submit")
    assert is_interview_command("ok I'm done, submit it please", "done", "submit")
    assert not is_interview_command("the submit button does nothing on Safari", "done", "submit")
    assert not is_interview_command("I tried to cancel the order and it hung", "cancel", "abandon",
                                    max_len=25)
    assert not is_interview_command("submitted", "submit")


@pytest.mark.asyncio
async def test_long_message_with_a_control_word_on_a_held_draft_is_kept(monkeypatch):
    """It is a detail for the draft, not a command: it waits for the Submit
    and lands once the draft is handed back."""
    import asyncio
    import app.report_interview as ri

    bot, state = _bot_with_draft_status("submitting")
    bot._maybe_log_and_notify_report_start = AsyncMock()
    bot.llm_client = None
    text = "the submit button does nothing on Safari, I clicked it twice"
    monkeypatch.setattr(ri, "extract_from_message",
                        AsyncMock(return_value={"description": text}))
    monkeypatch.setattr(ri, "generate_follow_up", AsyncMock(return_value="Which version?"))

    async def update(draft_id, **kw):
        return state["status"] == "active"
    bot.storage.update_report_draft = AsyncMock(side_effect=update)
    done = bot._interview_submit_events()[5] = asyncio.Event()
    message = SimpleNamespace(content=text, guild=SimpleNamespace(id=1), attachments=[],
                              reply=AsyncMock())
    task = asyncio.create_task(
        bot._handle_interview_message(message, {"id": 5, "status": "submitting"}))
    for _ in range(20):
        await asyncio.sleep(0)
    assert not task.done()  # waiting, not answered with the pending note
    message.reply.assert_not_awaited()
    state["status"] = "active"
    done.set()
    await task
    assert bot.storage.update_report_draft.await_count == 2
    assert message.reply.await_args.args[0] == "Which version?"


@pytest.mark.asyncio
async def test_a_sentence_mentioning_cancel_does_not_abandon_the_draft(monkeypatch):
    import app.report_interview as ri

    bot, _state = _bot_with_draft_status("active")
    bot._maybe_log_and_notify_report_start = AsyncMock()
    bot.llm_client = None
    bot.storage.transition_draft_status = AsyncMock(return_value=True)
    monkeypatch.setattr(ri, "extract_from_message", AsyncMock(return_value={}))
    monkeypatch.setattr(ri, "generate_follow_up", AsyncMock(return_value="And then?"))
    message = SimpleNamespace(content="I tried to cancel my order and the page just hung",
                              guild=SimpleNamespace(id=1), attachments=[], reply=AsyncMock())
    await bot._handle_interview_message(message, {"id": 5, "status": "active"})
    bot.storage.transition_draft_status.assert_not_awaited()
    assert message.reply.await_args.args[0] == "And then?"


async def test_a_known_orphan_costs_one_read():
    calls = []
    bot = object.__new__(BBSBot)

    async def lookup(guild_id, user_id, *, include_submitting=False):
        calls.append(1)
        return {"id": 6, "status": "submitting"}
    bot.storage = SimpleNamespace(get_active_draft_for_user=lookup)
    assert await bot._draft_for_message(1, 7) is None
    assert len(calls) == 3
    calls.clear()
    assert await bot._draft_for_message(1, 7) is None
    assert len(calls) == 1


async def test_a_known_orphan_is_routed_again_once_claimed():
    import asyncio
    draft = {"id": 6, "status": "submitting"}
    bot = _routing_bot(draft)
    assert await bot._draft_for_message(1, 7) is None
    bot._interview_submit_events()[6] = asyncio.Event()  # a new Submit claims it
    assert await bot._draft_for_message(1, 7) is draft
    assert 6 not in bot._orphan_drafts_warned()


@pytest.mark.asyncio
async def test_adopt_thread_binds_a_held_draft():
    from app.discord_client import _ChannelOverrideMessageProxy

    bot = make_bot()
    bot.storage.bind_draft_thread = AsyncMock(return_value=True)
    draft = {"id": 5, "status": "submitting"}
    proxy = _ChannelOverrideMessageProxy(SimpleNamespace(channel=SimpleNamespace(id=10)), SimpleNamespace(id=99))
    await bot._adopt_interview_thread(proxy, draft)
    bot.storage.bind_draft_thread.assert_awaited_once_with(5, 99)
    assert draft["thread_id"] == 99


def test_a_mention_does_not_count_toward_a_commands_length():
    """PR 99 council, item 5: "@bot cancel" is still a command."""
    from app.report_interview import is_interview_command

    assert is_interview_command("<@123456789012345678> cancel", "cancel", max_len=25)
    assert is_interview_command("<@!123456789012345678> that's all", "that's all")
    assert not is_interview_command("<@123> I tried to cancel my order and it hung", "cancel")


def test_unmentioned_long_chat_is_not_captured():
    """PR 99 council, item 6: a sentence that mentions a control word is not
    captured into a draft unless the user mentioned the bot."""
    d = _draft()
    assert not interview_should_capture(
        d, channel_id=10, content="I tried to cancel my order and the page just hung",
        mentioned=False, now=NOW)
    assert interview_should_capture(d, channel_id=10, content="cancel", mentioned=False, now=NOW)
