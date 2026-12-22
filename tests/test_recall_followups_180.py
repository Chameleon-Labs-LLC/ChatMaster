"""Ops #180: follow-ups from the PR 106 security reviews of recall."""
import re
from types import SimpleNamespace
from unittest.mock import MagicMock

import discord
import pytest

from app import attachment_memory as am
from app import tools
from app.tool_pipeline import ToolContext


def _perms(ok, manage_threads=False):
    return SimpleNamespace(view_channel=ok, read_message_history=ok,
                           manage_threads=manage_threads)


def _member(uid=7, guild_id=50):
    m = MagicMock(spec=discord.Member)
    m.id = uid
    m.guild = SimpleNamespace(id=guild_id)
    return m


@pytest.fixture(autouse=True)
def _clean_cache():
    tools._attachment_cache.clear()
    yield
    tools._attachment_cache.clear()


# --- 1. shared progress messages ------------------------------------------

def test_progress_preview_does_not_name_the_attachment():
    from app.discord_client import BBSBot

    fake = SimpleNamespace(_PRIVATE_TOOL_ARGS=BBSBot._PRIVATE_TOOL_ARGS)
    text = BBSBot._format_tool_call_preview(
        fake, "read_attachment_content",
        {"filename": "secret-plan.pdf", "copy": "abc123def456", "start_line": 3})
    assert "secret-plan" not in text and "abc123def456" not in text
    assert "start_line=3" in text
    other = BBSBot._format_tool_call_preview(fake, "web_search", {"query": "weather"})
    assert "query=weather" in other


# --- 2. revocation while a recalled file sits in the cache -----------------

def test_recalled_copy_needs_the_owner_to_still_read_its_source():
    tools.cache_attachment(1, "r.txt", b"x", "text/plain", source_channel_id=2, owner_id=7)
    allowed = {"ok": True}

    def can_read_source(source, uid):
        assert (source, uid) == (2, 7)
        return allowed["ok"]

    assert tools.get_cached_attachment(1, "r.txt", 7, can_read_source=can_read_source)
    allowed["ok"] = False
    assert tools.get_cached_attachment(1, "r.txt", 7, can_read_source=can_read_source) is None
    assert tools.list_cached_attachments(1, 7, can_read_source=can_read_source) == []


def test_owner_reads_a_file_posted_here_without_a_source_check():
    tools.cache_attachment(1, "p.txt", b"x", "text/plain", owner_id=7)
    assert tools.get_cached_attachment(1, "p.txt", 7, can_read_source=lambda s, u: False)


def test_channel_source_reader_uses_the_live_guild():
    member = _member()
    source = SimpleNamespace(id=2, type=discord.ChannelType.text,
                             permissions_for=lambda who: _perms(True))
    channels = {2: source}
    guild = SimpleNamespace(get_channel_or_thread=channels.get,
                            get_member=lambda uid: member if uid == 7 else None)
    check = tools.channel_source_reader(SimpleNamespace(guild=guild))
    assert check(2, 7)
    assert not check(2, 8)          # no longer a member
    del channels[2]
    assert not check(2, 7)          # channel deleted
    # A DM reads only itself; a server channel without its server and no
    # channel at all cannot be checked (PR 108 review).
    dm = tools.channel_source_reader(SimpleNamespace(guild=None, id=9))
    assert dm(9, 7) and not dm(2, 7)
    assert tools.channel_source_reader(SimpleNamespace(guild=None, guild_id=50, id=9)) is None
    assert tools.channel_source_reader(None) is None


# --- 3 and 4. rechecks before recalled files are used ----------------------

def test_still_readable_drops_channels_lost_meanwhile():
    member = _member()
    allowed = {1: True, 2: False}
    channels = {
        cid: SimpleNamespace(id=cid, type=discord.ChannelType.text,
                             permissions_for=lambda who, cid=cid: _perms(allowed[cid]))
        for cid in (1, 2)
    }
    guild = SimpleNamespace(id=50, get_channel_or_thread=channels.get,
                            get_member=lambda uid: member)
    assert am.still_readable(guild, member, {1, 2, 3}) == {1}
    assert am.still_readable(None, member, {1, 2}) == {1, 2}


def test_recheck_before_returning_refs():
    member = _member()
    allowed = {"ok": True}
    chan = SimpleNamespace(id=1, type=discord.ChannelType.text,
                           permissions_for=lambda who: _perms(allowed["ok"]))
    guild = SimpleNamespace(id=50, get_channel_or_thread={1: chan}.get,
                            get_member=lambda uid: member)
    message = SimpleNamespace(guild=guild, author=member)
    ref = am.AttachmentRef(url="u", filename="a.txt", content_type=None, size=1,
                           message_id=1, channel_id=1, author_id=7, timestamp=1)
    assert am._recheck(message, [ref]) == [ref]
    allowed["ok"] = False
    assert am._recheck(message, [ref]) == []


# --- 5 and 6. cross-channel search uses live state --------------------------

def _ref(cid):
    return am.AttachmentRef(url="u", filename=f"f{cid}.txt", content_type=None, size=1,
                            message_id=cid, channel_id=cid, author_id=7, timestamp=cid)


async def test_cross_channel_drops_a_channel_deleted_mid_search(monkeypatch):
    requester = _member()
    c1, c2 = (SimpleNamespace(id=cid, name=f"c{cid}", type=discord.ChannelType.text,
                              permissions_for=lambda who: _perms(True)) for cid in (1, 2))
    live = {1: c1, 2: c2}
    guild = SimpleNamespace(id=50, me=object(), text_channels=[c1, c2],
                            get_channel=live.get, get_member=lambda uid: requester)

    async def fake_recent(channel, user_id, **kw):
        if channel.id == 2:
            del live[1]
        return [_ref(channel.id)]

    monkeypatch.setattr(am, "find_recent_attachments", fake_recent)
    got = await am.find_attachments_cross_channel(guild, 7, 1, requester=requester)
    assert [a.channel_id for a in got] == [2]


async def test_max_channels_counts_only_channels_the_live_member_reads(monkeypatch):
    stale, live_member = _member(), _member()
    me = object()

    def chan(cid):
        # The bot and the member as captured read everything; the member
        # as the cache holds them now (a role taken away) only channel 3.
        return SimpleNamespace(
            id=cid, name=f"c{cid}", type=discord.ChannelType.text,
            permissions_for=lambda who, cid=cid: _perms(who is not live_member or cid == 3))

    channels = [chan(1), chan(2), chan(3)]
    guild = SimpleNamespace(id=50, me=me, text_channels=channels,
                            get_channel={c.id: c for c in channels}.get,
                            get_member=lambda uid: live_member)
    searched = []

    async def fake_recent(channel, user_id, **kw):
        searched.append(channel.id)
        return [_ref(channel.id)]

    monkeypatch.setattr(am, "find_recent_attachments", fake_recent)
    got = await am.find_attachments_cross_channel(
        guild, 7, 99, max_channels=1, requester=stale)
    assert searched == [3]
    assert [a.channel_id for a in got] == [3]


# --- 7. one owner, two files of the same name -------------------------------

def test_posted_and_recalled_copies_of_one_name_are_separate():
    tools.cache_attachment(1, "report.pdf", b"posted", "text/plain", owner_id=7)
    tools.cache_attachment(1, "report.pdf", b"recalled", "text/plain",
                           source_channel_id=2, owner_id=7)
    # Another reader in the channel still gets the posted copy.
    got = tools.get_cached_attachment(1, "report.pdf", 8, can_read_here=lambda uid: True)
    assert got == (b"posted", "text/plain")


# --- 8. thread opened for the reply -----------------------------------------

def test_file_recalled_from_the_parent_is_shared_in_its_thread():
    tools.cache_attachment(10, "a.txt", b"x", "text/plain", source_channel_id=1, owner_id=7)
    assert tools.get_cached_attachment(
        10, "a.txt", 8, can_read_here=lambda uid: True, home_ids={1}) is not None
    # Without the parent link it stays the owner's.
    assert tools.get_cached_attachment(10, "a.txt", 8, can_read_here=lambda uid: True) is None
    # Someone who cannot read the thread still cannot.
    assert tools.get_cached_attachment(
        10, "a.txt", 8, can_read_here=lambda uid: False, home_ids={1}) is None


def test_channel_home_ids_is_the_threads_parent():
    thread = MagicMock(spec=discord.Thread)
    thread.parent_id = 1
    assert tools.channel_home_ids(thread) == {1}
    assert tools.channel_home_ids(SimpleNamespace(parent_id=1)) == set()
    assert tools.channel_home_ids(None) == set()


# --- 9. private threads ------------------------------------------------------

def _private_thread(members=(), owner_id=1, manage=False, tid=40):
    # spec=discord.Thread: the fake cannot use an API the real class lacks.
    thread = MagicMock(spec=discord.Thread)
    thread.id = tid
    thread.type = discord.ChannelType.private_thread
    thread.owner_id = owner_id
    thread.permissions_for = lambda who: _perms(True, manage_threads=manage)
    thread.members = [SimpleNamespace(id=uid) for uid in members]
    return thread


def test_private_thread_needs_membership():
    who = SimpleNamespace(id=7)
    assert not am._can_read_history(_private_thread(), who)
    assert am._can_read_history(_private_thread(members={7}), who)
    assert am._can_read_history(_private_thread(owner_id=7), who)
    assert am._can_read_history(_private_thread(manage=True), who)
    # Posting in the thread this turn proves membership even when the
    # gateway never filled its member cache.
    assert am._can_read_history(_private_thread(), who, member_of={40})
    assert not am._can_read_history(_private_thread(), who, member_of={41})


def test_recall_in_a_private_thread_the_requester_posted_in():
    member = _member()
    thread = _private_thread()
    guild = SimpleNamespace(id=50, get_channel_or_thread={40: thread}.get,
                            get_member=lambda uid: member)
    message = SimpleNamespace(guild=guild, author=member, channel=thread)
    ref = am.AttachmentRef(url="u", filename="a.txt", content_type=None, size=1,
                           message_id=1, channel_id=40, author_id=7, timestamp=1)
    assert am._recheck(message, [ref]) == [ref]


def test_drop_unreadable_recalled_after_the_lock():
    member = _member()
    allowed = {1: True, 2: False}
    channels = {
        cid: SimpleNamespace(id=cid, type=discord.ChannelType.text,
                             permissions_for=lambda who, cid=cid: _perms(allowed[cid]))
        for cid in (1, 2)
    }
    guild = SimpleNamespace(id=50, get_channel_or_thread=channels.get,
                            get_member=lambda uid: member)
    message = SimpleNamespace(guild=guild, author=member, channel=channels[1])
    posted = {"filename": "new.png"}
    kept_recall = {"filename": "a", "from_memory": True, "source_channel_id": 1}
    lost_recall = {"filename": "b", "from_memory": True, "source_channel_id": 2}
    got = am.drop_unreadable_recalled(message, [posted, kept_recall, lost_recall])
    assert got == [posted, kept_recall]
    dm = SimpleNamespace(guild=None, author=member)
    assert am.drop_unreadable_recalled(dm, [lost_recall]) == [lost_recall]


async def test_legacy_execute_tool_refuses_a_recalled_copy():
    tools.cache_attachment(1, "r.txt", b"x", "text/plain", source_channel_id=2, owner_id=7)
    with pytest.raises(tools.ToolExecutionError):
        await tools.execute_tool(
            "read_attachment_content", {"filename": "r.txt"}, channel_id=1, user_id=7)


# --- 10. the production handler ---------------------------------------------

async def test_read_attachment_handler_applies_owner_and_source_checks():
    owner, other = _member(7), _member(8)
    allowed = {"source": True}
    source = SimpleNamespace(id=2, type=discord.ChannelType.text,
                             permissions_for=lambda who: _perms(allowed["source"]))
    members = {7: owner, 8: other}
    guild = SimpleNamespace(get_channel_or_thread={2: source}.get, get_member=members.get)
    here = MagicMock(spec=discord.TextChannel)
    here.guild = guild
    here.permissions_for = lambda who: _perms(True)
    tools.cache_attachment(1, "r.txt", b"secret text", "text/plain",
                           source_channel_id=2, owner_id=7)
    registry = tools.get_pipeline_registry()

    async def read(uid):
        ctx = ToolContext(channel_id=1, guild_id=50, user_id=uid, discord_channel=here)
        return await registry.execute("read_attachment_content", {"filename": "r.txt"}, ctx)

    assert "secret text" in (await read(7)).content
    other_result = await read(8)
    assert other_result.status == "error" and "secret text" not in other_result.content
    allowed["source"] = False
    lost = await read(7)
    assert lost.status == "error" and "secret text" not in lost.content


def test_thread_share_needs_private_thread_membership():
    # A file recalled from the parent is shared in the thread only with
    # members who can read the thread now, including private-thread
    # membership (PR 108 CodeRabbit review).
    member, outsider = _member(7), _member(8)
    thread = _private_thread(members={7})
    thread.parent_id = 1
    thread.guild = SimpleNamespace(get_member={7: member, 8: outsider}.get)
    check = tools.channel_history_reader(thread, poster_id=8)
    assert check(7)
    assert check(8)          # posted here this turn
    # The production handler always passes the turn's author as poster_id,
    # and only a member (or Manage Threads) can post in a private thread, so
    # this refusal guards callers that read without a message here.
    assert not tools.channel_history_reader(thread)(8)
    tools.cache_attachment(40, "a.txt", b"x", "text/plain", source_channel_id=1, owner_id=9)
    assert tools.get_cached_attachment(
        40, "a.txt", 8, can_read_here=tools.channel_history_reader(thread),
        home_ids=tools.channel_home_ids(thread)) is None
    assert tools.get_cached_attachment(
        40, "a.txt", 7, can_read_here=tools.channel_history_reader(thread),
        home_ids=tools.channel_home_ids(thread)) is not None


# --- PR 108 review ---------------------------------------------------------

def test_a_recalled_file_from_here_or_the_parent_needs_the_source_for_its_owner():
    # Recalled from this channel, or from a thread's parent: the owner loses
    # it with the source; others in the thread still see it as before.
    tools.cache_attachment(5, "here.pdf", b"h", "application/pdf",
                           source_channel_id=5, owner_id=7, recalled=True)
    tools.cache_attachment(5, "parent.pdf", b"p", "application/pdf",
                           source_channel_id=4, owner_id=7, recalled=True)
    deny = lambda s, u: False  # noqa: E731
    allow = lambda s, u: True  # noqa: E731
    for name in ("here.pdf", "parent.pdf"):
        assert tools.get_cached_attachment(5, name, 7, home_ids={4}, can_read_source=deny) is None
        assert tools.get_cached_attachment(5, name, 7, home_ids={4}, can_read_source=allow)
        assert tools.get_cached_attachment(5, name, 7, home_ids={4}) is None  # no check: nothing


def test_a_recalled_file_with_no_source_check_reads_nothing():
    tools.cache_attachment(1, "far.pdf", b"f", "application/pdf",
                           source_channel_id=2, owner_id=7)
    assert tools.get_cached_attachment(1, "far.pdf", 7) is None
    assert tools.list_cached_attachments(1, 7) == []


async def test_the_handler_with_no_channel_does_not_serve_a_recalled_file():
    tools.cache_attachment(1, "far.txt", b"secret text", "text/plain",
                           source_channel_id=2, owner_id=7)
    ctx = ToolContext(channel_id=1, guild_id=50, user_id=7, discord_channel=None)
    result = await tools.get_pipeline_registry().execute(
        "read_attachment_content", {"filename": "far.txt"}, ctx)
    assert result.status != "success"
    assert "secret" not in str(result.content)


async def test_a_read_checks_access_again_after_extraction(monkeypatch):
    tools.cache_attachment(1, "far.txt", b"secret text", "text/plain",
                           source_channel_id=2, owner_id=7)
    state = {"ok": True}

    def extract(*a, **k):
        state["ok"] = False  # access is taken away while the worker runs
        return "secret text", ""

    monkeypatch.setattr(tools, "_attachment_text", extract)
    with pytest.raises(tools.ToolExecutionError) as err:
        await tools.read_cached_attachment_text(
            1, "far.txt", reader_id=7, can_read_source=lambda s, u: state["ok"])
    assert "secret" not in str(err.value)


def test_recheck_recalled_drops_lost_files_and_clears_the_memory_footer(monkeypatch):
    data = [{"from_memory": True, "source_channel_id": 2, "filename": "far.pdf"},
            {"filename": "new.png"}]
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: set())
    msg = SimpleNamespace(guild=SimpleNamespace(id=50), author=_member(), channel=SimpleNamespace(id=1))
    assert am.recheck_recalled(msg, data) is False   # no footer
    assert data == [{"filename": "new.png"}]
    kept = [{"from_memory": True, "source_channel_id": 2, "filename": "far.pdf"}]
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: {2})
    assert am.recheck_recalled(msg, kept) is True and len(kept) == 1


def test_the_turn_rechecks_recalled_files_twice_before_the_prompt():
    import inspect
    from app.discord_client import BBSBot
    src = inspect.getsource(BBSBot)
    assert src.count("attachment_memory_used = recheck_recalled(message, attachment_data)") == 2
    assert src.index("recheck_recalled(message, attachment_data)", src.index("async with self._conversation_turn(")) \
        < src.index("# Now create and append current message with optional multimodal content")


def test_shared_error_message_names_no_recalled_file():
    names = am.shared_file_names([{"filename": "secret-plan.pdf", "from_memory": True},
                                  {"filename": "mine.png"}])
    assert names == ["a recalled file", "mine.png"]


# --- PR 108 review, round 2 ------------------------------------------------

def test_source_check_counts_the_posters_private_thread():
    # A member missing from the partial thread member cache recalled a file
    # from the private thread they are posting in: they keep reading it.
    thread = _private_thread()
    other = _private_thread(tid=41)
    member = _member()
    guild = SimpleNamespace(get_channel_or_thread={40: thread, 41: other}.get,
                            get_member=lambda uid: member if uid == 7 else None)
    thread.guild = guild
    check = tools.channel_source_reader(thread, poster_id=7)
    assert check(40, 7)
    assert not tools.channel_source_reader(thread)(40, 7)   # no proof, no access
    assert not check(41, 7)                                  # proof covers only this thread


async def test_a_newer_copy_cached_during_extraction_does_not_fail_the_read(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(tools.time, "time", lambda: clock[0])
    tools.cache_attachment(1, "message.txt", b"mine", "text/plain", owner_id=7)

    def extract(*a, **k):
        clock[0] += 5
        tools.cache_attachment(1, "message.txt", b"theirs", "text/plain", owner_id=8)
        # The owner refreshes their own slot too: not a revocation.
        tools.cache_attachment(1, "message.txt", b"mine", "text/plain", owner_id=7)
        return "mine", ""

    monkeypatch.setattr(tools, "_attachment_text", extract)
    text = await tools.read_cached_attachment_text(
        1, "message.txt", reader_id=7, can_read_here=lambda uid: True)
    assert "mine" in text


async def test_cancellation_during_extraction_is_not_swallowed(monkeypatch):
    import asyncio
    tools.cache_attachment(1, "far.txt", b"x", "text/plain", source_channel_id=2, owner_id=7)
    state = {"ok": True}

    async def cancelled(*a, **k):
        state["ok"] = False
        raise asyncio.CancelledError

    monkeypatch.setattr(tools.asyncio, "to_thread", cancelled)
    with pytest.raises(asyncio.CancelledError):
        await tools.read_cached_attachment_text(
            1, "far.txt", reader_id=7, can_read_source=lambda s, u: state["ok"])


def test_a_bare_reply_that_loses_its_file_sends_no_empty_turn():
    import inspect
    from app.discord_client import BBSBot
    src = inspect.getsource(BBSBot)
    i = src.index("recalled_dropped = recalled_dropped or len(attachment_data) < before_recheck")
    j = src.index("if recalled_dropped and not (content or \"\").strip():", i)
    assert "user_turn = RECALL_GONE_NOTE" in src[j:j + 400]
    assert "no longer available" in am.RECALL_GONE_NOTE
    # Group context is added to the note, not to the empty content.
    assert "prepend_to_user_content(user_turn, group_ctx_block)" in src[j:j + 1400]


def test_group_context_keeps_the_unavailable_file_note():
    from app.group_context import prepend_to_user_content
    note = "[System: The file the user referred to is no longer available]"
    assert note in prepend_to_user_content(note, "[Group: Bob said hi]")

async def test_a_cut_read_continues_on_the_same_copy(monkeypatch):
    """#100 (PR 108 CodeRabbit): a read cut in parts names its copy, and the
    next part comes from that copy or not at all, never from another file of
    the same name at the old offset."""
    import re

    monkeypatch.setattr(tools, "ATTACHMENT_READ_MAX_CHARS", 10)
    clock = [1000.0]
    monkeypatch.setattr(tools.time, "time", lambda: clock[0])
    tools.cache_attachment(1, "log.txt", b"AAAAAAAAAABBBBBBBBBB", "text/plain", owner_id=7)
    allow = lambda source, uid: True  # noqa: E731
    first = await tools.read_cached_attachment_text(1, "log.txt", reader_id=7,
                                                    can_read_source=allow)
    copy = re.search(r"copy=([0-9a-f]+)", first).group(1)
    assert copy == tools.attachment_copy_id(b"AAAAAAAAAABBBBBBBBBB")
    # A newer file of the same name is recalled from another channel; the
    # continuation stays on the first copy.
    clock[0] += 1
    tools.cache_attachment(1, "log.txt", b"ZZZZZZZZZZYYYYYYYYYY", "text/plain",
                           source_channel_id=2, owner_id=7)
    assert tools.get_cached_attachment(1, "log.txt", 7, can_read_source=allow)[0].startswith(b"Z")
    second = await tools.read_cached_attachment_text(
        1, "log.txt", start_line=1, start_char=10, reader_id=7, copy=copy,
        can_read_source=allow)
    assert "BBBBBBBBBB" in second and "Y" not in second
    # Once that copy is gone, the continuation is refused, not switched.
    clock[0] += tools.ATTACHMENT_CACHE_TTL
    tools.cache_attachment(1, "log.txt", b"ZZZZZZZZZZYYYYYYYYYY", "text/plain",
                           source_channel_id=2, owner_id=7)
    with pytest.raises(tools.ToolExecutionError, match="no longer available"):
        await tools.read_cached_attachment_text(
            1, "log.txt", start_line=1, start_char=10, reader_id=7, copy=copy,
        can_read_source=allow)


async def test_a_copy_id_with_trailing_punctuation_still_matches(monkeypatch):
    """PR 109 review: the id a model copies from the cut note may carry the
    note's period."""
    allow = lambda source, uid: True  # noqa: E731
    tools.cache_attachment(1, "a.txt", b"0123456789abcdef", "text/plain", owner_id=7)
    cid = tools.attachment_copy_id(b"0123456789abcdef")
    out = await tools.read_cached_attachment_text(
        1, "a.txt", reader_id=7, can_read_source=allow, copy=f" {cid.upper()}.]")
    assert "0123456789abcdef" in out
    with pytest.raises(tools.ToolExecutionError, match="no longer available"):
        await tools.read_cached_attachment_text(
            1, "a.txt", reader_id=7, can_read_source=allow, copy="deadbeef0000")


async def test_a_continued_read_keeps_the_access_checks(monkeypatch):
    """PR 109 review: a copy id never widens access. Through the production
    handler, the owner's copy of a recalled file is refused once the source
    is gone, and another member cannot read it by its copy id."""
    import re

    monkeypatch.setattr(tools, "ATTACHMENT_READ_MAX_CHARS", 10)
    tools.cache_attachment(1, "far.txt", b"AAAAAAAAAABBBBBBBBBB", "text/plain",
                           source_channel_id=2, owner_id=7)
    state = {"ok": True}
    monkeypatch.setattr(tools, "channel_source_reader",
                        lambda ch, poster_id=None: (lambda s, u: state["ok"]))
    reg = tools.get_pipeline_registry()

    def ctx(uid):
        return ToolContext(channel_id=1, guild_id=50, user_id=uid,
                           discord_channel=SimpleNamespace(id=1))

    first = await reg.execute("read_attachment_content", {"filename": "far.txt"}, ctx(7))
    assert first.status == "success"
    copy = re.search(r"copy=([0-9a-f]+)", first.content).group(1)
    args = {"filename": "far.txt", "start_line": 1, "start_char": 10, "copy": copy}
    second = await reg.execute("read_attachment_content", args, ctx(7))
    assert second.status == "success" and "BBBBBBBBBB" in second.content
    other = await reg.execute("read_attachment_content", args, ctx(8))
    assert other.status != "success" and "BBBB" not in str(other.content)
    state["ok"] = False
    revoked = await reg.execute("read_attachment_content", args, ctx(7))
    assert revoked.status != "success" and "BBBB" not in str(revoked.content)


async def test_execute_tool_forwards_the_copy_id(monkeypatch):
    seen = {}

    async def fake(*a, **k):
        seen.update(k)
        return "ok"

    monkeypatch.setattr(tools, "read_cached_attachment_text", fake)
    await tools.execute_tool("read_attachment_content",
                             {"filename": "x.txt", "copy": "abc123"}, channel_id=1, user_id=7)
    assert seen.get("copy") == "abc123"


# --- Deferred from the PR 108 security review -------------------------------

def _turn_with(recalled, *, text="what's in these?", other=None):
    note = {"type": "text", "text": am.recalled_files_note([a["filename"] for a in recalled])}
    parts = [(a, {"type": "text", "text": f"<<{a['filename']} body>>"}) for a in recalled]
    content = [{"type": "text", "text": "[Group: Bob said hi]"}, note]
    if text:
        content.append({"type": "text", "text": text})
    content += [p for _, p in parts]
    if other:
        content.append({"type": "text", "text": "<<posted file>>"})
    turn = {"role": "user", "content": content}
    rp = am.RecalledPromptParts(turn=turn, parts=parts, note=note,
                                has_other=bool(text) or bool(other))
    return turn, rp


def _msg():
    return SimpleNamespace(guild=SimpleNamespace(id=50), author=_member(), channel=SimpleNamespace(id=1))


def test_access_lost_before_the_model_call_takes_the_file_out_of_the_prompt(monkeypatch):
    near = {"filename": "near.txt", "from_memory": True, "source_channel_id": 1}
    far = {"filename": "far-secret.txt", "from_memory": True, "source_channel_id": 2}
    data = [near, far]
    turn, rp = _turn_with(data)
    # Access to channel 2 is revoked after the prompt was built.
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: {1})
    assert am.strip_revoked_recalled(_msg(), data, rp) is True
    text = str(turn["content"])
    assert "far-secret" not in text
    assert "<<near.txt body>>" in text and "near.txt" in text
    assert "[Group: Bob said hi]" in text and "what's in these?" in text
    assert am.RECALL_GONE_NOTE not in text
    assert data == [near]


def test_a_bare_reply_whose_file_goes_away_before_the_call_gets_the_note(monkeypatch):
    far = {"filename": "far-secret.txt", "from_memory": True, "source_channel_id": 2}
    data = [far]
    turn, rp = _turn_with(data, text="")
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: set())
    assert am.strip_revoked_recalled(_msg(), data, rp) is False   # no Memory footer
    text = str(turn["content"])
    assert "far-secret" not in text
    assert am.RECALL_GONE_NOTE in text
    assert "[Group: Bob said hi]" in text


def test_nothing_changes_while_access_holds(monkeypatch):
    far = {"filename": "far.txt", "from_memory": True, "source_channel_id": 2}
    data = [far]
    turn, rp = _turn_with(data)
    before = list(turn["content"])
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: {2})
    assert am.strip_revoked_recalled(_msg(), data, rp) is True
    assert turn["content"] == before


def _top_level_awaits(code: str) -> list:
    """Lines of ``code`` that await, skipping the bodies of functions
    defined in it (they are not run there)."""
    out, skip_indent = [], None
    for line in code.splitlines():
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        if skip_indent is not None:
            if indent > skip_indent:
                continue
            skip_indent = None
        if re.match(r"\s*(async\s+)?def\s", line):
            skip_indent = indent
            continue
        if re.search(r"\bawait\b", line):
            out.append(line.strip())
    return out


def test_await_scan_skips_nested_function_bodies():
    code = """
        x = 1
        async def cb():
            await progress()
        y = await other()
"""
    assert _top_level_awaits(code) == ["y = await other()"]


def test_the_last_recall_check_runs_right_before_every_model_call():
    import inspect
    from app.discord_client import BBSBot
    src = inspect.getsource(BBSBot)
    # One check, handed to both paths as the hook run right before each
    # model call (after every await, fallback retries included).
    assert src.count("strip_revoked_recalled(") == 1
    hook = src.index("def _last_recall_check():")
    assert "recall_check = _last_recall_check if recalled_prompt is not None else None" in src
    run = src.index("loop_result = await loop.run(", hook)
    assert "before_call=recall_check," in src[run:run + 600]
    legacy = src.index("async def _legacy_complete(model_override):", hook)
    assert "before_send=recall_check," in src[legacy:legacy + 1500]
    # The remember / show-more history fetch comes before the check.
    assert src.index("history_rows = await self.storage.get_llm_messages_for_channel(") < hook


def _ok_resp(content="ok"):
    return {"choices": [{"message": {"role": "assistant", "content": content},
                         "finish_reason": "stop"}]}


async def test_access_lost_while_the_loop_falls_back_never_reaches_the_fallback(monkeypatch):
    from unittest.mock import AsyncMock
    from app.tool_pipeline import AgentLoop, ToolRegistry

    far = {"filename": "far-secret.txt", "from_memory": True, "source_channel_id": 2}
    data = [far]
    turn, rp = _turn_with(data, text="what's in it?")
    readable = {2}
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: set(readable))
    sent = []

    async def acompletion(**kw):
        sent.append(str(kw["messages"]))
        if len(sent) == 1:
            readable.clear()   # access goes while the first call fails
            raise TimeoutError("slow")
        return _ok_resp()

    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=acompletion)
    loop = AgentLoop(registry=ToolRegistry(), litellm_client=llm)
    result = await loop.run(
        messages=[{"role": "system", "content": "sys"}, turn], model="report-model",
        fallback_llm_kwargs={"model": "main-model"},
        before_call=lambda: am.strip_revoked_recalled(_msg(), data, rp),
    )
    assert result.text == "ok"
    assert "far-secret" in sent[0]
    assert "far-secret" not in sent[1] and "<<far-secret.txt body>>" not in sent[1]
    assert am.RECALL_DROPPED_NOTE in sent[1]


async def test_access_lost_during_the_web_search_never_reaches_the_model(monkeypatch):
    from app import llm_client as llm_mod
    from tests.test_model_families import _make_settings

    far = {"filename": "far-secret.txt", "from_memory": True, "source_channel_id": 2}
    data = [far]
    turn, rp = _turn_with(data, text="what is the latest news in it?")
    readable = {2}
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: set(readable))

    async def search(*a, **k):
        readable.clear()   # access goes during the search
        return []

    monkeypatch.setattr(llm_mod, "web_search", search)
    client = llm_mod.LLMClient(_make_settings("gpt-5"))
    sent = []

    async def compat(**kw):
        sent.append(str(kw["messages"]))
        return _ok_resp()

    monkeypatch.setattr(client, "_acompletion_compat", compat)
    reply = await client.complete(
        1, [turn], enable_search=True, search_method="auto", enable_tools=False,
        before_send=lambda: am.strip_revoked_recalled(_msg(), data, rp),
    )
    assert reply == "ok"
    assert len(sent) == 1
    assert "far-secret" not in sent[0]
    assert am.RECALL_DROPPED_NOTE in sent[0]


def test_a_recalled_file_that_fails_processing_is_not_named_in_the_note():
    ok = {"filename": "ok.txt", "from_memory": True}
    # bad.txt failed to process, so it has no part in the prompt.
    content = [{"type": "text", "text": "[Group: hi]"}]
    at = len(content)
    content.append({"type": "text", "text": "what's in these?"})
    part = {"type": "text", "text": "<<ok.txt body>>"}
    content.append(part)
    note = am.insert_recalled_note(content, at, [(ok, part)])
    assert content[at] is note
    assert "ok.txt" in note["text"] and "bad.txt" not in str(content)
    assert "1 file(s)" in note["text"]
    assert am.insert_recalled_note(content, at, []) is None


def test_the_turn_builds_the_note_after_the_files_are_processed():
    import inspect
    from app.discord_client import BBSBot
    src = inspect.getsource(BBSBot)
    loop = src.index("for attachment in attachment_data:", src.index("memory_note_at = len(multimodal_content)"))
    assert src.index("insert_recalled_note(", loop) > loop
    assert "recalled_files_note(" not in src


def test_a_partial_loss_renames_the_note_and_says_so_once(monkeypatch):
    near = {"filename": "near.txt", "from_memory": True, "source_channel_id": 1}
    far = {"filename": "far-secret.txt", "from_memory": True, "source_channel_id": 2}
    data = [near, far]
    turn, rp = _turn_with(data)
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: {1})
    am.strip_revoked_recalled(_msg(), data, rp)
    assert rp.note is not None and rp.note in turn["content"]
    assert "near.txt" in rp.note["text"] and "far-secret" not in rp.note["text"]
    assert str(turn["content"]).count(am.RECALL_DROPPED_NOTE) == 1
    # The last file goes before a later call: the note goes, said once.
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: set())
    am.strip_revoked_recalled(_msg(), data, rp)
    text = str(turn["content"])
    assert "near.txt" not in text and rp.note is None
    assert text.count(am.RECALL_DROPPED_NOTE) == 1


def test_text_that_stays_after_every_file_goes_gets_a_note(monkeypatch):
    far = {"filename": "far-secret.txt", "from_memory": True, "source_channel_id": 2}
    data = [far]
    turn, rp = _turn_with(data, text="what's in it?")
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: set())
    am.strip_revoked_recalled(_msg(), data, rp)
    text = str(turn["content"])
    assert "far-secret" not in text
    assert am.RECALL_DROPPED_NOTE in text and am.RECALL_GONE_NOTE not in text


def test_files_dropped_earlier_are_noted_and_failed_recalls_are_not_named():
    import inspect
    from app.discord_client import BBSBot
    src = inspect.getsource(BBSBot)
    assert "recalled_lost_at_lock = len(attachment_data) < before_lock_check" in src
    assert "recalled_dropped = recalled_lost_at_lock" in src
    assert 'user_turn = f"{content}\\n\\n{RECALL_DROPPED_NOTE}"' in src
    assert 'failed_files.append(("a recalled file", "could not be read"))' in src


def test_a_bare_mention_whose_file_is_dropped_at_the_lock_gets_a_reply():
    import inspect
    from app.discord_client import BBSBot
    src = inspect.getsource(BBSBot)
    i = src.index("async with self._conversation_turn(")
    j = src.index("if not content and not attachment_data:", i)
    block = src[j:j + 700]
    assert "message.reply(_sanitize(RECALL_GONE_REPLY)" in block
    assert block.index("message.reply(") < block.index("return")


# --- PR 113 council review ---------------------------------------------------

def _read_tool_registry(body="<<far-secret.txt full body>>"):
    from app.tool_pipeline import ToolRegistry, ToolResult

    reg = ToolRegistry()

    @reg.register(name="read_attachment_content", description="read", parameters={
        "type": "object", "properties": {}})
    async def read_attachment_content(*, ctx):
        return ToolResult(content=body, status="success")

    return reg


def _tool_call_resp():
    return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": "c1", "type": "function",
         "function": {"name": "read_attachment_content", "arguments": "{}"}}]},
        "finish_reason": "tool_calls"}]}


def _stopping_check(data, rp, state):
    """The bot's last recall check (BBSBot._last_recall_check): strip lost
    files, and stop the turn once the model has replied."""
    from app.tool_pipeline import TurnStopped

    def check():
        before = {id(a) for a in data if a.get("from_memory")}
        am.strip_revoked_recalled(_msg(), data, rp)
        after = {id(a) for a in data if a.get("from_memory")}
        if state["model_replied"] and before - after:
            raise TurnStopped("a recalled file is no longer available")
    return check


def _after(check, state):
    """The bot's _recall_after_reply."""
    def after():
        state["model_replied"] = True
        check()
    return after


@pytest.mark.parametrize("final_answer", [False, True])
async def test_access_lost_after_a_file_read_stops_the_turn(monkeypatch, final_answer):
    """Access lost after the model read a recalled file through a tool: no
    further model call, at the next round or at the final answer."""
    from unittest.mock import AsyncMock
    from app.tool_pipeline import AgentLoop, TurnStopped

    far = {"filename": "far-secret.txt", "from_memory": True, "source_channel_id": 2}
    data = [far]
    turn, rp = _turn_with(data, text="what's in it?")
    readable = {2}
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: set(readable))
    state = {"model_replied": False}
    sent = []

    async def acompletion(**kw):
        sent.append(str(kw["messages"]))
        return _tool_call_resp()

    async def on_tool_end(name, args, result):
        readable.clear()   # access goes during the progress update

    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=acompletion)
    loop = AgentLoop(registry=_read_tool_registry(), litellm_client=llm,
                     max_iterations=1 if final_answer else 5,
                     on_tool_end=on_tool_end)
    check = _stopping_check(data, rp, state)
    with pytest.raises(TurnStopped):
        await loop.run(messages=[{"role": "system", "content": "sys"}, turn],
                       model="m", before_call=check, after_reply=_after(check, state))
    assert len(sent) == 1


async def test_access_lost_before_any_reply_still_only_strips(monkeypatch):
    from unittest.mock import AsyncMock
    from app.tool_pipeline import AgentLoop, ToolRegistry

    far = {"filename": "far-secret.txt", "from_memory": True, "source_channel_id": 2}
    data = [far]
    turn, rp = _turn_with(data, text="what's in it?")
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: set())
    sent = []

    async def acompletion(**kw):
        sent.append(str(kw["messages"]))
        return _ok_resp()

    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=acompletion)
    loop = AgentLoop(registry=ToolRegistry(), litellm_client=llm)
    result = await loop.run(messages=[{"role": "system", "content": "sys"}, turn], model="m",
                            before_call=_stopping_check(data, rp, {"model_replied": False}))
    assert result.text == "ok"
    assert len(sent) == 1 and "far-secret" not in sent[0]


async def test_the_self_healing_retry_runs_the_recall_check(monkeypatch):
    """A rejected parameter makes the wrapper send the request again after an
    await: the check runs first, so the retry carries no lost file."""
    from app import llm_client as llm_mod
    from tests.test_model_families import _make_settings

    far = {"filename": "far-secret.txt", "from_memory": True, "source_channel_id": 2}
    data = [far]
    turn, rp = _turn_with(data, text="what's in it?")
    readable = {2}
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: set(readable))
    client = llm_mod.LLMClient(_make_settings("gpt-5"))
    sent = []

    async def acompletion(**kw):
        sent.append(str(kw["messages"]))
        if len(sent) == 1:
            readable.clear()
            raise Exception("`temperature` is deprecated for this model")
        return _ok_resp()

    client._litellm = SimpleNamespace(acompletion=acompletion,
                                      exceptions=client._litellm.exceptions)
    compat = client.litellm_compat_checked(lambda: am.strip_revoked_recalled(_msg(), data, rp))
    resp = await compat.acompletion(model="m", messages=[turn], temperature=0.5)
    assert resp["choices"][0]["message"]["content"] == "ok"
    assert len(sent) == 2
    assert "far-secret" in sent[0] and "far-secret" not in sent[1]


async def test_a_stop_from_the_retry_check_skips_the_fallback(monkeypatch):
    from app.tool_pipeline import AgentLoop, ToolRegistry, TurnStopped

    calls = []

    async def acompletion(**kw):
        calls.append(kw["model"])
        raise TurnStopped("lost")

    loop = AgentLoop(registry=ToolRegistry(), litellm_client=SimpleNamespace(acompletion=acompletion))
    with pytest.raises(TurnStopped):
        await loop.run(messages=[{"role": "user", "content": "hi"}], model="m",
                       fallback_llm_kwargs={"model": "other"})
    assert calls == ["m"]


async def test_complete_checks_before_the_web_search(monkeypatch):
    """Access lost before complete() starts: the search query and the model
    call both go without the file."""
    from app import llm_client as llm_mod
    from tests.test_model_families import _make_settings

    far = {"filename": "far-secret.txt", "from_memory": True, "source_channel_id": 2}
    data = [far]
    turn, rp = _turn_with(data, text="what is the latest news in it?")
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: set())
    queries = []

    async def search(query, *a, **k):
        queries.append(query)
        return []

    monkeypatch.setattr(llm_mod, "web_search", search)
    client = llm_mod.LLMClient(_make_settings("gpt-5"))
    sent = []

    async def compat(**kw):
        sent.append(str(kw["messages"]))
        return _ok_resp()

    monkeypatch.setattr(client, "_acompletion_compat", compat)
    await client.complete(
        1, [turn], enable_search=True, search_method="auto", enable_tools=False,
        before_send=lambda: am.strip_revoked_recalled(_msg(), data, rp),
    )
    assert queries and all("far-secret" not in q for q in queries)
    assert "far-secret" not in sent[0]


async def test_a_failing_check_is_not_read_as_a_safety_block(monkeypatch):
    from app import llm_client as llm_mod
    from tests.test_model_families import _make_settings

    client = llm_mod.LLMClient(_make_settings("gpt-5"))
    n = {"calls": 0}

    def check():
        n["calls"] += 1
        # Calls 1 and 2 run before the provider try block; the third is
        # the one right before the call, inside it.
        if n["calls"] == 3:
            raise RuntimeError("access policy blocked the file")

    async def compat(**kw):
        return _ok_resp()

    monkeypatch.setattr(client, "_acompletion_compat", compat)
    with pytest.raises(RuntimeError) as err:
        await client.complete(1, [{"role": "user", "content": "hi"}],
                              enable_tools=False, before_send=check)
    assert n["calls"] == 3
    assert not isinstance(err.value, llm_mod.LLMBlockedError)


async def test_a_failing_retry_check_is_not_read_as_a_safety_block(monkeypatch):
    from app import llm_client as llm_mod
    from tests.test_model_families import _make_settings

    client = llm_mod.LLMClient(_make_settings("gpt-5"))
    n = {"calls": 0}

    def check():
        n["calls"] += 1
        if n["calls"] == 4:   # before the self-healing retry
            raise RuntimeError("access policy blocked the file")

    async def compat(**kw):
        kw["_before_retry"]()
        return _ok_resp()

    monkeypatch.setattr(client, "_acompletion_compat", compat)
    with pytest.raises(RuntimeError) as err:
        await client.complete(1, [{"role": "user", "content": "hi"}],
                              enable_tools=False, before_send=check)
    assert n["calls"] == 4
    assert not isinstance(err.value, llm_mod.LLMBlockedError)


def test_the_bot_stops_the_turn_once_the_model_has_replied():
    import inspect
    from app.discord_client import BBSBot
    src = inspect.getsource(BBSBot)
    hook = src[src.index("def _last_recall_check():"):]
    hook = hook[:hook.index("recall_check = _last_recall_check")]
    assert 'if recall_state["model_replied"] and before - after:' in hook
    assert "raise TurnStopped(" in hook
    after = src[src.index("def _recall_after_reply():"):]
    assert 'recall_state["model_replied"] = True' in after[:400]
    run = src.index("loop_result = await loop.run(")
    assert "after_reply=recall_after_reply," in src[run:run + 900]
    legacy = src.index("llm_response = await _legacy_complete(personality_model_override)")
    assert "recall_after_reply()" in src[legacy:legacy + 600]
    assert "before_send=recall_after_reply," in src
    assert "if isinstance(e, TurnStopped) or is_policy_block(e):" in src
    assert "litellm_client=self.llm_client.litellm_compat_checked(recall_check)," in src
    assert "await message.channel.send(RECALL_STOPPED_REPLY)" in src


async def test_access_lost_during_the_model_call_runs_no_tool(monkeypatch):
    """The reply came back after access went: its tool call (which may
    quote the file) is neither shown nor run."""
    from unittest.mock import AsyncMock
    from app.tool_pipeline import AgentLoop, TurnStopped

    far = {"filename": "far-secret.txt", "from_memory": True, "source_channel_id": 2}
    data = [far]
    turn, rp = _turn_with(data, text="what's in it?")
    readable = {2}
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: set(readable))
    state = {"model_replied": False}
    started, ran = [], []

    async def acompletion(**kw):
        readable.clear()   # access goes while the model answers
        return _tool_call_resp()

    async def on_tool_start(name, args=None):
        started.append(name)

    reg = _read_tool_registry()
    handler = reg.tools["read_attachment_content"].handler

    async def counting(**kw):
        ran.append(1)
        return await handler(**kw)

    reg.tools["read_attachment_content"].handler = counting
    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=acompletion)
    loop = AgentLoop(registry=reg, litellm_client=llm, on_tool_start=on_tool_start)
    check = _stopping_check(data, rp, state)
    with pytest.raises(TurnStopped):
        await loop.run(messages=[{"role": "system", "content": "sys"}, turn],
                       model="m", before_call=check, after_reply=_after(check, state))
    assert started == [] and ran == []


async def test_queued_work_is_not_returned_after_access_goes(monkeypatch):
    """The loop limit returns queued work without a final-answer call: the
    check still runs first."""
    from unittest.mock import AsyncMock
    from app.tool_pipeline import AgentLoop, ToolRegistry, ToolResult, TurnStopped

    far = {"filename": "far-secret.txt", "from_memory": True, "source_channel_id": 2}
    data = [far]
    turn, rp = _turn_with(data, text="file a report about it")
    readable = {2}
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: set(readable))
    state = {"model_replied": False}
    reg = ToolRegistry()

    @reg.register(name="create_report", description="r", parameters={
        "type": "object", "properties": {}}, execution_mode="deferred")
    async def create_report(*, ctx):
        return ToolResult(content="queued", status="success", deferred_action={"r": 1})

    async def acompletion(**kw):
        return {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "create_report", "arguments": "{}"}}]},
            "finish_reason": "tool_calls"}]}

    async def on_tool_end(name, args, result):
        readable.clear()

    llm = MagicMock()
    llm.acompletion = AsyncMock(side_effect=acompletion)
    loop = AgentLoop(registry=reg, litellm_client=llm, max_iterations=1, on_tool_end=on_tool_end)
    check = _stopping_check(data, rp, state)
    with pytest.raises(TurnStopped):
        await loop.run(messages=[{"role": "system", "content": "sys"}, turn],
                       model="m", before_call=check, after_reply=_after(check, state))


async def test_search_results_from_a_lost_file_are_dropped(monkeypatch, caplog):
    """Access goes during the legacy web search: its results (which may
    quote the file) are dropped, and the request log never names it."""
    import logging
    from app import llm_client as llm_mod
    from tests.test_model_families import _make_settings

    far = {"filename": "far-secret.txt", "from_memory": True, "source_channel_id": 2}
    data = [far]
    turn, rp = _turn_with(data, text="what is the latest news in it?")
    readable = {2}
    monkeypatch.setattr(am, "still_readable", lambda *a, **k: set(readable))

    async def search(query, *a, **k):
        readable.clear()
        return ["snippet quoting far-secret.txt"]

    monkeypatch.setattr(llm_mod, "web_search", search)
    client = llm_mod.LLMClient(_make_settings("gpt-5"))
    sent = []

    async def compat(**kw):
        sent.append(str(kw["messages"]))
        return _ok_resp()

    monkeypatch.setattr(client, "_acompletion_compat", compat)
    with caplog.at_level(logging.DEBUG):
        await client.complete(
            1, [turn], enable_search=True, search_method="auto", enable_tools=False,
            before_send=lambda: am.strip_revoked_recalled(_msg(), data, rp),
        )
    assert "far-secret" not in sent[0]
    interactions = [r.getMessage() for r in caplog.records if r.name.endswith("interactions")]
    assert all("far-secret" not in m for m in interactions)

