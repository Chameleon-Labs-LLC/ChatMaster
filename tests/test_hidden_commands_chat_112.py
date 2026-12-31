"""#112 follow-up: where a server turns the bot's commands off, nothing the
bot says in chat names one: fixed replies (the hush reply among them),
model replies outside the main chat path, and the model's command guidance."""

import re
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.command_access import PERM_CHANNEL, CommandAccessCache
from app.command_validator import get_command_awareness_prompt, strip_hidden_commands

GUILD = 1000
APP = 50
MEMBER = 7
CHAN = 900


def _cache(*names):
    c = CommandAccessCache()
    c.app_id = APP
    c.set_commands([SimpleNamespace(name=n, id=70 + i, default_member_permissions=None)
                    for i, n in enumerate(names)])
    c.set_guild_permissions(GUILD, [])
    return c


def _member(*, app_commands=True):
    perms = SimpleNamespace(value=0, administrator=False, use_application_commands=app_commands)
    guild = SimpleNamespace(id=GUILD)
    member = SimpleNamespace(id=MEMBER, guild=guild, roles=[SimpleNamespace(id=GUILD)],
                             guild_permissions=perms)
    guild.get_member = lambda _id: member
    return member


def _channel(app_commands=True):
    perms = SimpleNamespace(value=0, administrator=False, use_application_commands=app_commands)
    return SimpleNamespace(id=CHAN, permissions_for=lambda _m: perms)


def _bot(cache):
    from app.discord_client import BBSBot

    bot = BBSBot.__new__(BBSBot)
    bot.command_access = cache
    bot._command_access_loads = set()
    return bot


def _message(member, channel):
    return SimpleNamespace(id=1, author=member, guild=member.guild, channel=channel,
                           reply=AsyncMock(), add_reaction=AsyncMock())


# --- the text filter ----------------------------------------------------------

def test_strip_removes_command_lines_and_their_empty_lead_in():
    text = ("💾 **Draft Saved!**\n\nYour draft has been saved. You can:\n"
            "• `/report resume` - Continue\n• `/report abandon` - Delete\n\n"
            "Your draft will be kept.")
    out = strip_hidden_commands(text, {"report"})
    assert "/report" not in out and "You can:" not in out
    assert out.startswith("💾 **Draft Saved!**") and out.endswith("Your draft will be kept.")


def test_strip_keeps_a_lead_in_with_a_surviving_line():
    text = "Try these:\n• `/poll` - vote\n• `/report` - file"
    assert strip_hidden_commands(text, {"report"}) == "Try these:\n• `/poll` - vote"


def test_strip_leaves_text_alone_when_nothing_is_hidden_or_named():
    text = "Use /hush or say hush.\n\nThat's it:"
    assert strip_hidden_commands(text, set()) == text
    assert strip_hidden_commands("Just say hush.", {"hush"}) == "Just say hush."


def test_awareness_prompt_names_no_command_when_all_are_hidden():
    from app.command_validator import ADMIN_COMMANDS, MODERATOR_COMMANDS, USER_COMMANDS

    every = {c.split(" ", 1)[0] for c in ADMIN_COMMANDS | MODERATOR_COMMANDS | USER_COMMANDS}
    for kwargs in ({}, {"is_moderator": True}, {"is_admin": True}):
        text = get_command_awareness_prompt(hidden=every, **kwargs)
        assert not re.search(r"/[a-z]", text), text
        assert "No slash commands are available" in text


# --- the bot ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_hush_reply_names_no_command_where_commands_are_off():
    from app.discord_client import BBSBot

    bot = _bot(_cache("hush", "report"))
    bot._hush_user_sessions = lambda *a: []
    bot.conversation_router = SimpleNamespace(get_key=lambda m: None)
    bot._remove_chatting_role = AsyncMock()
    member = _member()
    member.guild.fetch_member = AsyncMock(return_value=member)
    msg = _message(member, _channel(app_commands=False))

    await BBSBot._handle_hush_request(bot, msg)

    text = msg.reply.await_args.args[0]
    assert "/hush" not in text and "quiet" in text


@pytest.mark.asyncio
async def test_hush_reply_still_offers_the_command_where_it_works():
    from app.discord_client import BBSBot

    bot = _bot(_cache("hush", "report"))
    bot._hush_user_sessions = lambda *a: []
    bot.conversation_router = SimpleNamespace(get_key=lambda m: None)
    bot._remove_chatting_role = AsyncMock()
    member = _member()
    member.guild.fetch_member = AsyncMock(return_value=member)
    msg = _message(member, _channel())

    await BBSBot._handle_hush_request(bot, msg)

    assert "/hush" in msg.reply.await_args.args[0]


def test_one_command_turned_off_in_a_channel_is_dropped_alone():
    bot = _bot(_cache("hush", "poll"))
    bot.command_access.set_guild_permissions(GUILD, [
        {"id": 70, "permissions": [{"id": CHAN, "type": PERM_CHANNEL, "permission": False}]},
    ])
    msg = _message(_member(), _channel())
    out = bot._without_hidden_commands(msg, "Use `/hush`.\nOr `/poll`.")
    assert out == "Or `/poll`."


def test_direct_messages_and_check_failures_change_nothing():
    bot = _bot(_cache("hush"))
    dm = SimpleNamespace(id=1, guild=None, author=SimpleNamespace(id=MEMBER), channel=None)
    assert bot._without_hidden_commands(dm, "Use /hush") == "Use /hush"

    def boom(*_a):
        raise RuntimeError("no")

    bot._hidden_commands = boom
    msg = _message(_member(), _channel(app_commands=False))
    assert bot._without_hidden_commands(msg, "Use /hush") == "Use /hush"


# --- PR 128 council and CodeRabbit follow-ups ---------------------------------

ALL_OFF = {"hush", "report", "*"}


def test_with_every_command_off_any_slash_command_goes():
    for line in ("Try `/ban` to remove them.", "Use /settings.", "Run /clear now",
                 "(/mute) works", "Say /hush"):
        assert strip_hidden_commands(line, ALL_OFF) == "", line


def test_with_every_command_off_paths_urls_and_words_stay():
    for line in ("see a/b", "this and/or that", "go to https://x/y today",
                 "the file /usr/bin/python", "open /notes.txt", "1/2 cup"):
        assert strip_hidden_commands(line, ALL_OFF) == line, line


def test_one_command_off_leaves_other_slash_commands():
    assert strip_hidden_commands("Use /poll.", {"hush"}) == "Use /poll."


def test_the_main_reply_filter_drops_unregistered_commands_when_all_are_off():
    from app.command_validator import filter_unauthorized_commands

    out = filter_unauthorized_commands("Try `/ban` now.\nHappy to help.", hidden=ALL_OFF)
    assert out == "Happy to help."


def test_a_lead_in_goes_when_a_blank_line_separates_its_emptied_list():
    text = "Try these:\n\n• `/report` - file\n• `/report resume` - go on\n\nThanks!"
    assert strip_hidden_commands(text, {"report"}) == "Thanks!"


def test_all_off_is_marked_only_when_every_command_is_ruled_out():
    from app.command_access import PERM_CHANNEL

    c = _cache("hush", "poll")
    assert "*" in c.hidden_roots(c.usable_for(_member(), _channel(app_commands=False)))
    c.set_guild_permissions(GUILD, [
        {"id": 70, "permissions": [{"id": CHAN, "type": PERM_CHANNEL, "permission": False}]},
    ])
    assert c.hidden_roots(c.usable_for(_member(), _channel())) == {"hush"}


ROWS = [(1, "ChatMaster", "Default", True), (2, "Pirate", "Arr", False)]


def test_the_roster_names_no_command_where_be_is_off():
    from app.prompt_tools import personality_roster_context

    for rows in (ROWS, [], None):
        text = personality_roster_context(rows, "ChatMaster", can_switch=False)
        assert "/" not in text, text
        assert "never tell them how to switch" in text
    assert '"Pirate"' in personality_roster_context(ROWS, "ChatMaster", can_switch=False)
    assert "/be" in personality_roster_context(ROWS, "ChatMaster")


def test_the_list_symbols_tool_names_no_command():
    from app.tools import LIST_SYMBOLS_TOOL

    assert "/repo" not in LIST_SYMBOLS_TOOL["description"]


def test_the_ai_notice_names_no_command_and_keeps_privacy_where_all_are_off():
    from app.compliance.ai_disclosure import DISCLOSURE_TEMPLATES, disclosure_body

    for lang, templates in DISCLOSURE_TEMPLATES.items():
        body = disclosure_body(templates, ALL_OFF | {"help", "privacy"})
        assert "/" not in body, lang
        assert templates["privacy_ask"] in body, lang
        assert disclosure_body(templates, set()) == templates["body"]
    en = DISCLOSURE_TEMPLATES["en"]
    only_help = disclosure_body(en, {"help"})
    assert "/help" not in only_help and "/privacy info" in only_help


def test_resubmit_notes_keep_their_message_without_report():
    import app.discord_client as dc

    for note in (dc.INTERVIEW_KEPT_OPEN_NOTE, dc.INTERVIEW_DRAFT_CHANGED_NOTE,
                 dc.INTERVIEW_NOT_SUBMITTED_NOTE, dc.INTERVIEW_FILING_FAILED_NOTE,
                 dc.INTERVIEW_FILING_STOPPED_NOTE):
        out = strip_hidden_commands(note, {"report"})
        assert "/report" not in out and out == note.split("\n", 1)[0], note


def _comparison_bot(cache, reply):
    bot = _bot(cache)
    bot.storage = SimpleNamespace(list_selectable_personality_prompts=AsyncMock(
        return_value=[(1, "ChatMaster", "You are ChatMaster.")]))
    bot.llm_client = SimpleNamespace(complete=AsyncMock(return_value=reply))
    bot.get_effective_permissions = lambda *_a, **_kw: (False, False)
    bot._cost_guidance_allowed = lambda _m: False
    return bot


class _Typing:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False


def _comparison_channel(app_commands):
    sent = []
    channel = _channel(app_commands)

    async def send(content=None, embed=None, **_k):
        sent.append(content if embed is None else embed.description)
        return SimpleNamespace(delete=AsyncMock())

    channel.send = send
    channel.typing = lambda: _Typing()
    return channel, sent


@pytest.mark.asyncio
async def test_a_comparison_where_commands_are_off_names_none_anywhere():
    from app.discord_client import BBSBot

    bot = _comparison_bot(_cache("hush", "personality"), "Use `/ban` for that.\nOr ask nicely.")
    channel, sent = _comparison_channel(app_commands=False)
    msg = _message(_member(), channel)

    await BBSBot._handle_personality_comparison(bot, msg, "explain /hush please")

    assert sent and not any(re.search(r"/[a-z]", t or "") for t in sent), sent
    assert "Or ask nicely." in sent
    extras = bot.llm_client.complete.await_args.kwargs["system_extras"]
    assert any("No slash commands are available" in e for e in extras)


@pytest.mark.asyncio
async def test_a_comparison_reply_of_only_hidden_lines_says_so():
    from app.discord_client import BBSBot

    bot = _comparison_bot(_cache("hush"), "Use /hush.")
    channel, sent = _comparison_channel(app_commands=False)
    await BBSBot._handle_personality_comparison(bot, _message(_member(), channel), "how to stop?")
    assert "That command isn't available here." in sent


@pytest.mark.asyncio
async def test_a_comparison_where_commands_work_is_unchanged():
    from app.discord_client import BBSBot

    bot = _comparison_bot(_cache("hush", "personality"), "Use `/hush` to stop.")
    channel, sent = _comparison_channel(app_commands=True)
    await BBSBot._handle_personality_comparison(bot, _message(_member(), channel), "explain /hush")
    assert "Use `/hush` to stop." in sent
    assert bot.llm_client.complete.await_args.kwargs["system_extras"] is None


@pytest.mark.asyncio
async def test_multi_model_rounds_filter_each_reply_before_the_next_speaker(monkeypatch):
    from app.multi_llm_pool import MultiLLMPool
    import app.multi_llm_pool as pool_mod

    async def no_sleep(_s):
        return None

    monkeypatch.setattr(pool_mod.asyncio, "sleep", no_sleep)
    pool = MultiLLMPool.__new__(MultiLLMPool)
    pool.settings = SimpleNamespace(context_compression_threshold=99)
    seen, extras_seen = [], []

    async def get_response(personality, messages, user_id, username, channel_name,
                           system_extras=None):
        seen.append([m["content"] for m in messages])
        extras_seen.append(system_extras)
        return "Use /ban on them.\nI agree."

    pool.get_response = get_response
    people = [SimpleNamespace(name="A"), SimpleNamespace(name="B")]
    sent = []

    async def on_response(name, text):
        if name is not None:
            sent.append(text)

    out = await MultiLLMPool.orchestrate_conversation_round(
        pool, 1, people, [{"role": "user", "content": "Bob: hi"}], 7, "Bob", "chan",
        on_response=on_response, system_extras=["NO COMMANDS"],
        reply_filter=lambda t: strip_hidden_commands(t, ALL_OFF))

    assert sent == ["I agree.", "I agree."]
    assert [r for _n, r in out] == ["I agree.", "I agree."]
    assert seen[1][-1] == "A: I agree."
    assert extras_seen == [["NO COMMANDS"], ["NO COMMANDS"]]


def test_the_closing_notice_keeps_the_restart_hint_without_multi_llm():
    import inspect
    import app.multi_llm_pool as pool_mod

    src = inspect.getsource(pool_mod.ConversationOrchestrator._conversation_loop)
    start = src.index("💬 **Conversation Complete**")
    notice = src[start:src.index(")", src.index("chat_export", start))]
    # The notice's lines, as sent: the restart hint is its own line.
    lines = [seg for seg in notice.split("\\n")]
    assert any("mention the personalities again" in seg and "/multi_llm" not in seg
               for seg in lines), notice


@pytest.mark.asyncio
async def test_interview_follow_ups_get_the_command_note(monkeypatch):
    import app.report_interview as ri

    client = SimpleNamespace(chat_simple=AsyncMock(return_value="What happened?"))
    await ri.generate_follow_up({"category": "bug", "title": None}, "Proj", client,
                                command_note="NO COMMANDS HERE")
    assert client.chat_simple.await_args.kwargs["system_prompt"].endswith("NO COMMANDS HERE")


# --- second council round ------------------------------------------------------

def test_with_every_command_off_code_tags_and_paths_stay():
    for line in ("Close it with `</div>`.", "</p>", "C++/Python", "C#/Java", "~/projects",
                 "https://app.example.com/#/settings", "x=/y"):
        assert strip_hidden_commands(line, ALL_OFF) == line, line


def test_with_every_command_off_marked_up_commands_go():
    for line in ('"/mute" it', "**/hush** now", "[/ban](x)", "{/clear}", "_/settings_"):
        assert strip_hidden_commands(line, ALL_OFF) == "", line


def test_the_hallucination_filter_leaves_paths_alone():
    from app.command_validator import filter_hallucinated_commands

    for text in ("The file is /usr/bin/python", "Open /notes.txt", "see /foo-bar"):
        assert filter_hallucinated_commands(text) == text, text
    assert filter_hallucinated_commands("Use /settings now") == "Use settings now"


def _helper_bot(*names, app_commands=False, per_command=None):
    bot = _bot(_cache(*names))
    if per_command:
        bot.command_access.set_guild_permissions(GUILD, per_command)
    return bot, _message(_member(), _channel(app_commands))


def test_model_replies_lose_invented_commands_before_they_lose_a_slash():
    bot, msg = _helper_bot("hush", "personality")
    helper = bot._model_reply_without_hidden_commands
    assert helper(msg, "Use /ban on them.\nI agree.") == "I agree."
    assert helper(msg, "Run /clear now") == ""
    assert helper(msg, "Run /clear now", empty="gone") == "gone"


def test_model_replies_lose_a_bare_group_command_that_is_hidden():
    from app.command_access import PERM_CHANNEL

    bot, msg = _helper_bot("hush", "personality", app_commands=True, per_command=[
        {"id": 71, "permissions": [{"id": CHAN, "type": PERM_CHANNEL, "permission": False}]},
    ])
    helper = bot._model_reply_without_hidden_commands
    assert helper(msg, "Use /personality <name> to switch!\nOk.") == "Ok."
    assert helper(msg, "The file is /usr/bin/python") == "The file is /usr/bin/python"


def test_model_replies_are_untouched_where_nothing_is_hidden():
    bot, msg = _helper_bot("hush", app_commands=True)
    helper = bot._model_reply_without_hidden_commands
    for text in ("Use /hush.", "Open /notes.txt", "", "  "):
        assert helper(msg, text, empty="gone") == text


@pytest.mark.asyncio
async def test_an_empty_comparison_reply_where_commands_work_is_not_called_hidden():
    from app.discord_client import BBSBot

    bot = _comparison_bot(_cache("hush"), "")
    channel, sent = _comparison_channel(app_commands=True)
    await BBSBot._handle_personality_comparison(bot, _message(_member(), channel), "hi")
    assert "That command isn't available here." not in sent


def test_the_main_reply_filters_hidden_commands_before_invented_ones():
    import inspect
    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot)
    hidden_at = src.index("reply = filter_unauthorized_commands(")
    invented_at = src.index("reply = filter_hallucinated_commands(reply)")
    assert hidden_at < invented_at


def test_the_suggestion_preview_buttons_filter_hidden_commands():
    import inspect
    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot)
    view = src[src.index("class SuggestSubmitView"):src.index('label="Cancel"', src.index("class SuggestSubmitView"))]
    assert "_self._interaction_text(itx, result.message)" in view
    assert "\\nOr use `/report preview`." in view and "_self._interaction_text(" in view.split("edit_btn", 1)[1]


# --- third council round -------------------------------------------------------

def test_with_every_command_off_curly_quoted_and_spoilered_commands_go():
    for line in ("Try \u201c/ban\u201d to remove them.", "Try \u2018/ban\u2019 now",
                 "Try ||/ban|| to remove them.", "Try ~~/ban~~ now", "\u00ab/ban\u00bb"):
        assert strip_hidden_commands(line, ALL_OFF) == "", line


def test_a_hidden_name_inside_a_path_tag_or_url_is_not_the_command():
    for line in ("~/report", "https://app.example.com/#/report", "</report>", "C++/report",
                 "x=/report", "Open /report.txt", "The file is /report/summary.md",
                 "Open `/report.txt`"):
        assert strip_hidden_commands(line, ALL_OFF) == line, line
    assert strip_hidden_commands("The file is /repo/main.py", {"repo"}) == "The file is /repo/main.py"
    assert strip_hidden_commands("Call `time.sleep(1)`", {"time"}) == "Call `time.sleep(1)`"
    # The command itself still goes.
    for line in ("Use /report.", "Use `/report resume`.", "Use `report`."):
        assert strip_hidden_commands(line, {"report"}) == "", line


def test_suggest_replies_put_report_hints_on_their_own_filtered_line():
    import inspect
    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot)
    assert src.count("Finish or drop it, then send your suggestion again.") == 2
    # The notice holds the member's own draft title, so only the hint is
    # left out, never the notice (fourth council round).
    assert src.count('if not command_hidden("report", self._interaction_hidden(interaction)):') == 2
    assert '"That draft was already submitted or closed.\\n"' in src
    assert "_bot._interaction_text(\n                                    btn_interaction," in src


# --- last council round -------------------------------------------------------

def test_markdown_wrapped_hidden_commands_go():
    for line in ("Use _/report_ to file.", "Use __/report__ to file."):
        assert strip_hidden_commands(line, {"report"}) == "", line
    for line in ("Use /report_admin add", "see /foo_.txt"):
        assert strip_hidden_commands(line, {"report", "foo"}) == line, line


def test_discord_command_mentions_go():
    assert strip_hidden_commands("Use </report resume:123456789012345678> now.", {"report"}) == ""
    assert strip_hidden_commands("Use </ban:1>.", ALL_OFF) == ""
    assert strip_hidden_commands("Close with </div>.", ALL_OFF) == "Close with </div>."


def test_interaction_hidden_is_empty_outside_a_server():
    bot = _bot(_cache("report"))
    itx = SimpleNamespace(guild=None, user=SimpleNamespace(id=MEMBER), channel=None)
    assert bot._interaction_hidden(itx) == set()
    assert bot._interaction_text(itx, "Use /report.") == "Use /report."


# --- CL PR Reviewer and Greptile on 3f439ae ----------------------------------

def test_all_off_keeps_paths_code_and_tone_tags():
    keep = ["cd /tmp && make", "logs go to /tmp", 'fetch("/api")', '"path": "/users"',
            "that was a joke /s", "see /usr/bin/env"]
    for line in keep:
        assert strip_hidden_commands(line, ALL_OFF) == line, line
    code = "```\ncd /tmp\nmkdir /build\nfetch('/search-index')\n```"
    assert strip_hidden_commands(code, ALL_OFF) == code


def test_all_off_still_drops_commands_in_and_out_of_code():
    for line in ("Try `/ban` now.", '"/mute" them', "Use /hush.", "Use </ban:1>."):
        assert strip_hidden_commands(line, ALL_OFF) == "", line
    # In a code block only the bot's own commands go: an invented one there
    # is shown as code, not offered.
    out = strip_hidden_commands("```\ncd /tmp\n/report start\n```\nUse /mute", ALL_OFF)
    assert out == "```\ncd /tmp\n```"


def test_main_reply_filter_keeps_code_where_every_command_is_off():
    from app.command_validator import filter_unauthorized_commands

    text = "Run this:\n```\nmkdir /build\n```\nThen use /hush.\nDone."
    assert filter_unauthorized_commands(text, is_admin=True, hidden=ALL_OFF) == (
        "Run this:\n```\nmkdir /build\n```\nDone.")


async def test_draft_saved_keeps_the_members_own_preview(monkeypatch):
    import app.report_interview as ri
    from app.discord_client import BBSBot

    monkeypatch.setattr(ri, "format_draft_preview",
                        lambda d: "**Title:** /hush crashes\nIt logs to /tmp")
    bot = _bot(_cache("report", "hush"))
    bot._without_hidden_commands = lambda m, t: BBSBot._without_hidden_commands(bot, m, t)
    bot._hidden_commands_for_message = lambda m: set(ALL_OFF)
    replies = []

    async def reply(text, **_k):
        replies.append(text)

    msg = SimpleNamespace(id=1, content="pause", attachments=[], guild=None,
                          author=SimpleNamespace(id=MEMBER), reply=reply)
    await BBSBot._handle_interview_message(bot, msg, {"id": 4, "status": "active"})
    assert len(replies) == 1
    out = replies[0]
    assert "**Title:** /hush crashes\nIt logs to /tmp" in out
    assert "/report" not in out and "You can:" not in out
    assert out.startswith("💾 **Draft Saved!**")


def test_outgoing_filtered_text_is_sanitized():
    from app.discord_client import BBSBot

    bad = "ok \ud800 there"
    bot = _bot(_cache("report"))
    channel = _channel(app_commands=False)
    msg = _message(_member(), channel)
    assert BBSBot._model_reply_without_hidden_commands(bot, msg, bad) == "ok  there"
    assert BBSBot._without_hidden_commands(bot, msg, bad) == "ok  there"
    dm = SimpleNamespace(id=2, author=SimpleNamespace(id=MEMBER), guild=None, channel=None)
    assert BBSBot._model_reply_without_hidden_commands(bot, dm, bad) == "ok  there"
    itx = SimpleNamespace(guild=None, user=SimpleNamespace(id=MEMBER), channel=None)
    assert BBSBot._interaction_text(bot, itx, bad) == "ok  there"


def test_one_line_code_blocks_do_not_shelter_later_commands():
    text = "Run ```make``` first.\nThen use /hush."
    assert strip_hidden_commands(text, ALL_OFF) == "Run ```make``` first."
    text = "```\ncd /tmp```\nUse /mute now."
    assert strip_hidden_commands(text, ALL_OFF) == "```\ncd /tmp```"


def test_a_removed_surrogate_cannot_join_a_command_back_together():
    from app.discord_client import BBSBot

    bot = _bot(_cache("report", "hush"))
    msg = _message(_member(), _channel(app_commands=False))
    for fn in (BBSBot._model_reply_without_hidden_commands, BBSBot._without_hidden_commands):
        out = fn(bot, msg, "Use /h\ud800ush.\nOk.")
        assert "/hush" not in out and out.endswith("Ok."), out


# --- #129: edge cases left from the PR 128 review ---------------------------

def test_a_single_pipe_is_a_table_cell_not_a_spoiler():
    for text in ("|Route|/health|", "sed 's|old|/new|'", "foo|/bar"):
        assert strip_hidden_commands(text, ALL_OFF) == text, text
    assert strip_hidden_commands("||/report||", ALL_OFF) == ""
    assert strip_hidden_commands("||/report||", ["report"]) == ""


def test_a_compact_table_cell_still_names_the_bots_own_commands():
    # One pipe is a boundary for the bot's own command names only: the
    # compact cell "|/report|" is a command, "|Route|/health|" is a path.
    for text in ("|/report|", "|Run|/hush|", "a|/report b"):
        assert strip_hidden_commands(text, ["report", "hush"]) == "", text
        assert strip_hidden_commands(text, ALL_OFF) == "", text
    assert strip_hidden_commands("|/report|", ["hush"]) == "|/report|"
    assert strip_hidden_commands("|Route|/health|", ALL_OFF) == "|Route|/health|"


def test_a_shorter_fence_inside_a_longer_block_does_not_close_it():
    # A ``` line inside a ```` block is content; the block ends on ```` (#129).
    from app.command_validator import filter_hallucinated_commands
    text = "````\n```\nx\n````\nUse /mute"
    assert filter_hallucinated_commands(text).endswith("\nUse mute")
    assert strip_hidden_commands(text, ALL_OFF) == "````\n```\nx\n````"
    inner = "````\n```\ncd /tmp\n```\n````"
    assert filter_hallucinated_commands(inner) == inner


# A line counts as code only where both CommonMark and Discord (which
# closes a block on the first ```, whatever its length or place) would show
# it as code. Anywhere they disagree it is filtered as prose (PR 130 review).

def test_six_backticks_quoted_inside_a_block_do_not_close_it():
    from app.command_validator import filter_hallucinated_commands
    text = '```sh\necho "``````"\nmkdir /build\n```'
    assert filter_hallucinated_commands(text) == text
    assert strip_hidden_commands(text, ALL_OFF) == text


def test_a_backtick_run_followed_by_text_does_not_close_a_block():
    from app.command_validator import filter_hallucinated_commands
    # Inside a block, ```not-a-close is content for CommonMark but closes
    # the block for Discord, so what follows is prose under one of them.
    text = "```\nx\n```not-a-close\nUse /mute\n```"
    assert "Use mute" in filter_hallucinated_commands(text)
    assert "/mute" not in strip_hidden_commands(text, ALL_OFF)


def test_a_backtick_run_mid_line_in_prose_opens_no_block():
    from app.command_validator import filter_hallucinated_commands
    text = "Type ``` to start code.\nThen use /mute"
    assert filter_hallucinated_commands(text).endswith("Then use mute")
    assert strip_hidden_commands(text, ALL_OFF) == "Type ``` to start code."


def test_an_unclosed_block_is_prose():
    # Discord shows an unclosed ``` as text, so its lines are filtered.
    assert strip_hidden_commands("```\nUse /mute", ALL_OFF) == "```"


def test_a_four_backtick_block_holding_a_three_backtick_line():
    # Discord ends the block at the ``` line, so "x /mute" after it is prose.
    from app.command_validator import filter_hallucinated_commands
    text = "````\n```\nx /mute\n````"
    assert "x mute" in filter_hallucinated_commands(text)
    assert strip_hidden_commands(text, ALL_OFF) == "````\n```\n````"


def test_inline_or_escaped_triple_backticks_open_no_block():
    # `` ``` `` and \``` show backticks; they don't open a block, so the
    # blocks after them keep their real edges (PR 130 council).
    for text in ("Wrap code in `` ``` ``:\n````\n```\nUse /mute\n````",
                 "Type \\``` to show backticks:\n```\nx\n```not-a-close\nUse /mute\n```"):
        assert "/mute" not in strip_hidden_commands(text, ALL_OFF), text


def test_a_fenced_block_inside_a_list_item_is_code():
    from app.command_validator import filter_hallucinated_commands
    text = "1. Build the project:\n\n    ```sh\n    mkdir /build\n    ```"
    assert filter_hallucinated_commands(text) == text
    assert strip_hidden_commands(text, ALL_OFF) == text


def test_a_colon_inside_a_url_is_not_a_command_boundary():
    # "Help:/report" names the command; a URL's query that holds
    # "path:/report" does not (#129).
    for text in ("See https://example.com/search?q=path:/report",
                 "<https://example.com/a:/report>"):
        assert strip_hidden_commands(text, ["report"]) == text, text
        assert strip_hidden_commands(text, ALL_OFF) == text, text
    for text in ("Help:/report", "Try this:/report resume", "Go to https://x.com then Help:/report"):
        assert strip_hidden_commands(text, ["report"]) == "", text


def test_a_url_next_to_a_command_does_not_hide_the_command():
    # Only the URL itself is blanked, so a command glued to one by a table
    # pipe, comma, quote or backtick is still caught (PR 130 council).
    for text in ("|/report|https://example.com|", "|https://example.com|/report|",
                 "| /report|https://example.com |", "Use `/report`:https://example.com",
                 "Use /report,https://example.com", "Use `/report`,https://example.com",
                 '{"url":"https://example.com","cmd":"/report"}',
                 "See https://example.com||/report||"):
        assert strip_hidden_commands(text, ["report"]) == "", text
        assert strip_hidden_commands(text, ALL_OFF) == "", text


def test_an_underscore_inside_a_name_is_not_an_italic_mark():
    assert strip_hidden_commands("/foo_/bar", ALL_OFF) == "/foo_/bar"
    for text in ("_/report_", "__/report__", "x __/report"):
        assert strip_hidden_commands(text, ["report"]) == "", text


def test_a_command_right_after_a_colon_goes_but_drive_paths_and_urls_stay():
    assert strip_hidden_commands("Try this:/report resume", ["report"]) == ""
    assert strip_hidden_commands("Try this:/report resume", ALL_OFF) == ""
    for text in ("C:/x", "copy to D:/report", "https://example.com/report"):
        assert strip_hidden_commands(text, ["report"]) == text, text


def test_the_hallucination_filter_leaves_code_path_words_and_tone_tags():
    from app.command_validator import filter_hallucinated_commands

    text = "cd /tmp && make\n```\ncd /mute\n```\nthat was a joke /j\nLogs go to /var"
    assert filter_hallucinated_commands(text) == text
    assert filter_hallucinated_commands("```\nx\n```\nuse /mute") == "```\nx\n```\nuse mute"


def test_a_button_reply_that_loses_every_line_says_why():
    bot = _bot(_cache("report"))
    itx = SimpleNamespace(guild=SimpleNamespace(id=GUILD), user=SimpleNamespace(id=MEMBER),
                          channel=None)
    bot._interaction_hidden = lambda _itx: {"report"}
    out = bot._interaction_text(itx, "Use /report.")
    assert "/report" not in out and "aren't available to you in this channel" in out
    assert not out.startswith("Done")  # the text may have reported a failure


def test_slash_help_says_commands_are_off_instead_of_refresh():
    bot, msg = _helper_bot("hush", "admin_resync_commands")
    text = bot._slash_help_text(msg)
    # Only this member's access is known, not the server's setting (#129).
    assert "aren't available to you" in text and "server" not in text.lower()
    assert "Ctrl+R" not in text and not re.search(r"/[a-z]", text)


def test_slash_help_still_offers_refresh_where_commands_work():
    bot, msg = _helper_bot("hush", app_commands=True)
    assert "Ctrl+R" in bot._slash_help_text(msg)
