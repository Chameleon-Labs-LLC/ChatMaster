"""#112 follow-up: model tools that do a slash command's job are held to that
command's server settings (create_report and /report)."""

from types import SimpleNamespace

import pytest

from app.command_access import PERM_ROLE, CommandAccessCache
from app.tool_pipeline import AgentLoop, ToolContext, ToolRegistry, ToolResult

GUILD = 1000
APP = 50
MEMBER = 7
CHAN = 900


def _registry():
    registry = ToolRegistry()
    ran = []

    for name in ("create_report", "web_search"):
        @registry.register(name=name, description=name, parameters={"type": "object", "properties": {}})
        async def _handler(*, ctx, _name=name):
            ran.append(_name)
            return ToolResult(content="ok", status="success")

    return registry, ran


def test_blocked_tool_is_left_out_of_the_schemas():
    registry, _ = _registry()
    names = [s["function"]["name"] for s in registry.get_openai_schemas(exclude=frozenset({"create_report"}))]
    assert names == ["web_search"]
    assert len(registry.get_openai_schemas()) == 2


async def test_blocked_tool_is_refused_if_called_anyway():
    registry, ran = _registry()
    ctx = ToolContext(blocked_tools=frozenset({"create_report"}))
    result = await registry.execute("create_report", {}, ctx)
    assert result.status == "error"
    assert ran == []
    assert (await registry.execute("web_search", {}, ctx)).status == "success"


async def test_agent_loop_sends_only_allowed_tools():
    registry, _ = _registry()
    calls = []

    class Client:
        async def acompletion(self, **kwargs):
            calls.append(kwargs)
            return {"choices": [{"message": {"content": "hi", "tool_calls": []}, "finish_reason": "stop"}]}

    loop = AgentLoop(registry=registry, litellm_client=Client())
    await loop.run(
        messages=[{"role": "user", "content": "file a bug"}],
        model="m",
        tool_context=ToolContext(blocked_tools=frozenset({"create_report"})),
    )
    sent = [t["function"]["name"] for t in calls[0]["tools"]]
    assert sent == ["web_search"]


# --- the bot's decision -----------------------------------------------------

def _member():
    guild = SimpleNamespace(id=GUILD)
    m = SimpleNamespace(
        id=MEMBER, guild=guild, roles=[SimpleNamespace(id=GUILD)],
        guild_permissions=SimpleNamespace(value=0, administrator=False, manage_roles=False,
                                          manage_channels=False, manage_messages=False),
    )
    guild.get_member = lambda uid: m if uid == MEMBER else None
    return m


def _bot(*, loaded=True, report_denied=False):
    from app.discord_client import BBSBot

    bot = BBSBot.__new__(BBSBot)
    cache = CommandAccessCache()
    cache.app_id = APP
    cache.set_commands([SimpleNamespace(name="report", id=71, default_member_permissions=None),
                        SimpleNamespace(name="roll", id=72, default_member_permissions=None)])
    if loaded:
        perms = []
        if report_denied:
            perms = [{"id": 71, "permissions": [{"id": GUILD, "type": PERM_ROLE, "permission": False}]}]
        cache.set_guild_permissions(GUILD, perms)
    bot.command_access = cache
    bot._command_access_loads = {GUILD}  # no background read in tests
    return bot


def test_report_allowed_when_the_server_allows_it():
    bot = _bot()
    m = _member()
    assert bot._report_block_reason(m, m.guild, SimpleNamespace(id=CHAN)) is None
    assert bot._blocked_chat_tools(m, m.guild, SimpleNamespace(id=CHAN)) == frozenset()


def test_report_limited_by_the_server():
    bot = _bot(report_denied=True)
    m = _member()
    assert bot._report_block_reason(m, m.guild, SimpleNamespace(id=CHAN)) == "limited"
    assert bot._blocked_chat_tools(m, m.guild, SimpleNamespace(id=CHAN)) == {"create_report"}


def test_report_refused_while_settings_are_unknown():
    bot = _bot(loaded=False)
    m = _member()
    assert bot._report_block_reason(m, m.guild, None) == "unknown"
    bot.command_access.set_guild_permissions(GUILD, [])
    bot.command_access.mark_failed(GUILD)
    assert bot._report_block_reason(m, m.guild, None) == "unknown"


def test_direct_messages_and_no_cache_are_not_limited():
    from app.discord_client import BBSBot

    bot = _bot(report_denied=True)
    assert bot._report_block_reason(_member(), None, None) is None
    plain = BBSBot.__new__(BBSBot)
    assert plain._report_block_reason(_member(), SimpleNamespace(id=GUILD), None) is None


async def test_report_creation_refuses_a_limited_member():
    bot = _bot(report_denied=True)
    m = _member()

    class Storage:
        async def get_report_repo(self, *a, **k):
            raise AssertionError("must not look up a repo")

    bot.storage = Storage()
    req = SimpleNamespace(project="p", category="error", title="t", details="d", extra_labels=None)
    text = await bot._execute_report_creation(req, guild=m.guild, user=m, message=None)
    assert "isn't available" in text and "/report" not in text


def test_a_refused_report_leaves_report_mode_but_keeps_images():
    from app.discord_client import BBSBot

    kept = []
    s = SimpleNamespace(
        in_report=True,
        report_start_turn={"content": "bug for IAI"},
        keep_report_images_for_retry=kept.append,
    )
    BBSBot._leave_report_mode_after_llm_failure(s, MEMBER, why="a refused report")
    assert s.in_report is False
    assert s.report_start_turn is None
    assert kept == [MEMBER]


def test_every_chat_report_path_leaves_report_mode_on_a_refusal():
    import inspect

    import app.discord_client as dc

    src = inspect.getsource(dc.BBSBot)
    calls = src.count("report_result = await self._execute_report_creation(")
    assert calls == 3
    assert src.count("elif (report_result in _REPORT_BLOCK_REPLIES.values()") == calls


def test_report_refused_when_the_report_command_is_not_registered():
    """PR 118 council: a non-empty command list without "report" reads as
    allowed in the cache, so chat fails closed instead."""
    bot = _bot()
    bot.command_access.set_commands([SimpleNamespace(name="roll", id=72, default_member_permissions=None)])
    m = _member()
    assert bot._report_block_reason(m, m.guild, SimpleNamespace(id=CHAN)) == "unknown"


def test_a_member_of_another_server_is_checked_against_this_one():
    """PR 118 council: the settings read are the member's guild's, so a
    member object from another server is swapped for this server's member,
    or chat fails closed."""
    bot = _bot(report_denied=True)
    here = _member()
    elsewhere = SimpleNamespace(**{**vars(_member()), "guild": SimpleNamespace(id=GUILD + 1)})
    guild = SimpleNamespace(id=GUILD, get_member=lambda uid: here if uid == MEMBER else None)
    assert bot._report_block_reason(elsewhere, guild, None) == "limited"
    nobody = SimpleNamespace(id=GUILD, get_member=lambda uid: None)
    assert bot._report_block_reason(elsewhere, nobody, None) == "unknown"


def test_a_blocked_member_gets_no_report_note():
    """PR 118 council: the no-tool report note says to use /report, so a
    member the server keeps from reporting gets no note at all."""
    import inspect
    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot)
    at = src.index("report_repos = await self.storage.list_report_repos(message.guild.id)")
    gate = src.index('if enabled_repos and "create_report" not in chat_blocked_tools:', at)
    assert gate < src.index("build_report_context(repo_names", at)


def test_the_current_member_is_checked_not_the_message_author():
    """PR 118 council: a message author can carry a role the member has
    since lost. The server's current member object decides."""
    bot = _bot()
    allowed_role = 555
    bot.command_access.set_guild_permissions(GUILD, [{"id": 71, "permissions": [
        {"id": GUILD, "type": PERM_ROLE, "permission": False},
        {"id": allowed_role, "type": PERM_ROLE, "permission": True},
    ]}])
    stale = _member()
    stale.roles = [SimpleNamespace(id=GUILD), SimpleNamespace(id=allowed_role)]
    current = _member()
    guild = SimpleNamespace(id=GUILD, get_member=lambda uid: current if uid == MEMBER else None)
    stale.guild = guild
    current.guild = guild
    assert bot._report_block_reason(stale, guild, None) == "limited"
    # Gone from the server (no cached member, members intent on): refused.
    alone = SimpleNamespace(id=GUILD, get_member=lambda uid: None)
    stale.guild = alone
    assert bot._report_block_reason(stale, alone, None) == "unknown"


def test_a_blocked_request_does_not_latch_report_mode():
    """PR 118 council: with create_report blocked no tool call ends report
    mode, so a blocked member's request must not enter it, and a starter who
    is blocked later leaves it."""
    import inspect
    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot)
    at = src.index("is_report_context = detect_new_report_request(content)")
    block = src.index("report_blocked = self._report_block_reason(", at)
    # The decision itself is tested directly (test_report_turn_decision_181.py);
    # here, that the turn feeds it the refusal and applies its result.
    decide = src.index("decision = decide_report_turn(", at)
    fed = src.index("blocked=report_blocked,", decide)
    leave = src.index('why="a report chat may not file"', at)
    latch = src.index("s.in_report = decision.in_report", at)
    assert block < decide < fed < leave < latch
    # The refusal holds for the whole turn.
    tools = src.index("chat_blocked_tools = self._blocked_chat_tools(", at)
    assert src.index('chat_blocked_tools = chat_blocked_tools | {"create_report"}', tools) < src.index(
        "bound_tools = bound_tool_names(", tools)


def test_a_refusal_leaves_report_mode_only_for_its_starter():
    """PR 118 council: in a shared thread, another member's refused report
    must not end the starter's report (all three chat paths)."""
    import inspect
    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot)
    assert src.count('why="a refused report"') == 3
    assert src.count("and s.report_starter_id == message.author.id):") == 3


async def test_a_turn_refusal_holds_even_once_the_settings_allow_it():
    """PR 118 council: refused at the start of the turn (settings unread),
    the legacy and JSON paths stay refused after the read succeeds."""
    bot = _bot()  # settings now read and allowing
    m = _member()

    class Storage:
        async def get_report_repo(self, *a, **k):
            raise AssertionError("must not look up a repo")

    bot.storage = Storage()
    req = SimpleNamespace(project="p", category="error", title="t", details="d", extra_labels=None)
    text = await bot._execute_report_creation(req, guild=m.guild, user=m, message=None,
                                              turn_blocked="unknown")
    assert "try again" in text and "/report" not in text


def test_every_chat_report_path_passes_the_turn_refusal():
    import inspect
    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot)
    assert src.count("report_result = await self._execute_report_creation(") == 3
    assert src.count("turn_blocked=report_blocked,") == 3


def test_a_refused_report_turn_tells_the_model_no_report_was_filed():
    import inspect
    import app.discord_client as dc

    assert set(dc._REPORT_REFUSED_NOTES) == set(dc._REPORT_BLOCK_REPLIES)
    for note in dc._REPORT_REFUSED_NOTES.values():
        assert "/" not in note and "no report was filed" in note
    assert "try again" in dc._REPORT_REFUSED_NOTES["unknown"]
    src = inspect.getsource(dc.BBSBot)
    assert "extras.append(_REPORT_REFUSED_NOTES[report_blocked])" in src
    # The turn's decision comes from the pure helper (ops #181 item 4,
    # tested in test_report_turn_decision_181.py).
    at = src.index("decision = decide_report_turn(")
    assert at < src.index("report_refused_turn = decision.report_refused_turn", at)
    assert src.index("if decision.leave_report:", at) < src.index('why="a report chat may not file"', at)


def _scoped_bot(*, report_denied=False, home=GUILD):
    """Commands registered for one server only (command_scope: guild)."""
    bot = _bot(report_denied=report_denied)
    bot.command_access.set_commands([
        SimpleNamespace(name="report", id=71, default_member_permissions=None, guild_id=home),
        SimpleNamespace(name="roll", id=72, default_member_permissions=None, guild_id=home),
    ])
    return bot


def test_home_server_with_guild_scoped_commands_follows_its_settings():
    m = _member()
    assert _scoped_bot()._report_block_reason(m, m.guild, None) is None
    assert _scoped_bot(report_denied=True)._report_block_reason(m, m.guild, None) == "limited"


def test_a_server_without_the_report_command_keeps_chat_reports():
    """PR 118 review (Greptile P1): with guild-scoped commands, another
    server has no /report and no setting for it, so chat reports work there
    as on main, even with nothing read for that server."""
    bot = _scoped_bot(report_denied=True)
    other = SimpleNamespace(id=GUILD + 1, get_member=lambda uid: None)
    member = SimpleNamespace(id=MEMBER, guild=other, roles=[])
    assert bot._report_block_reason(member, other, None) is None
    assert bot._blocked_chat_tools(member, other, None) == frozenset()


def test_an_unknown_command_list_refuses():
    bot = _scoped_bot()
    bot.command_access.set_commands([])
    m = _member()
    assert bot._report_block_reason(m, m.guild, None) == "unknown"


def test_registration_scopes():
    cache = CommandAccessCache()
    assert cache.registered_in("report", GUILD) is None
    cache.set_commands([SimpleNamespace(name="report", id=1, default_member_permissions=None)])
    assert cache.registered_in("report", GUILD) is True  # global
    cache.set_commands([SimpleNamespace(name="report", id=1, default_member_permissions=None, guild_id=GUILD)])
    assert cache.registered_in("report", GUILD) is True
    assert cache.registered_in("report", GUILD + 1) is False
    assert cache.registered_in("roll", GUILD) is False


def test_the_turn_refusal_is_decided_for_every_server_turn():
    """PR 118 review (Greptile P2): a request the report patterns miss still
    gets the start-of-turn refusal on the legacy and JSON paths."""
    import inspect
    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot)
    at = src.index("report_blocked = None")
    assert src.index("if message.guild:\n                    report_blocked = self._report_block_reason(", at) < at + 400
