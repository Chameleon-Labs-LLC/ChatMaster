"""Ops #179: recalled files stay with the people who may read them."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import discord
import pytest

from app import attachment_memory as am
from app import tools


def _perms(ok):
    return SimpleNamespace(view_channel=ok, read_message_history=ok)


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


def test_cache_recalled_file_is_only_for_who_recalled_it():
    tools.cache_attachment(1, "own.txt", b"here", "text/plain")
    tools.cache_attachment(1, "secret.txt", b"x", "text/plain",
                           source_channel_id=2, owner_id=7)
    # A file posted here: anyone in the channel (ops #136).
    assert tools.get_cached_attachment(1, "own.txt", reader_id=8) is not None
    assert tools.get_cached_attachment(1, "own.txt") is not None
    # Recalled from another channel: only the member who recalled it, while
    # they can still read the source (PR 108 review).
    ok = lambda s, u: True  # noqa: E731
    assert tools.get_cached_attachment(1, "secret.txt", reader_id=7, can_read_source=ok) is not None
    assert tools.get_cached_attachment(1, "secret.txt", reader_id=8) is None
    assert tools.get_cached_attachment(1, "secret.txt") is None
    # Its name is not listed to anyone else either.
    assert tools.list_cached_attachments(1, reader_id=8) == ["own.txt"]
    assert sorted(tools.list_cached_attachments(1, reader_id=7, can_read_source=ok)) == ["own.txt", "secret.txt"]


async def test_cache_read_error_does_not_name_another_members_file():
    tools.cache_attachment(1, "secret.txt", b"x", "text/plain",
                           source_channel_id=2, owner_id=7)
    with pytest.raises(tools.ToolExecutionError) as e:
        await tools.read_cached_attachment_text(1, "secret.txt", reader_id=8)
    assert "secret.txt" not in str(e.value).split("not found")[-1]
    assert "Available files" not in str(e.value)


def _guild(channels, me):
    by_id = {c.id: c for c in channels}
    return SimpleNamespace(id=50, me=me, text_channels=channels,
                           get_channel=by_id.get)


async def test_cross_channel_skips_other_private_channels(monkeypatch):
    me, requester = object(), _member()

    def chan(cid):
        return SimpleNamespace(id=cid, name=f"c{cid}", permissions_for=lambda who: _perms(True))

    current, private, other_private, public = chan(1), chan(2), chan(3), chan(4)
    searched = []

    async def fake_recent(channel, user_id, **kw):
        searched.append(channel.id)
        return []

    monkeypatch.setattr(am, "find_recent_attachments", fake_recent)
    # The current channel is private too: it stays, the other one goes.
    await am.find_attachments_cross_channel(
        _guild([current, private, other_private, public], me), 7, 1,
        requester=requester, private_channel_ids={1, 3},
    )
    assert sorted(searched) == [1, 2, 4]


async def test_cross_channel_rechecks_access_around_each_read(monkeypatch):
    me, requester = object(), _member()
    allowed = {1: True, 2: True}

    def chan(cid):
        return SimpleNamespace(
            id=cid, name=f"c{cid}",
            permissions_for=lambda who, cid=cid: _perms(who is me or allowed[cid]),
        )

    c1, c2 = chan(1), chan(2)
    ref = lambda cid: am.AttachmentRef(  # noqa: E731
        url="u", filename=f"f{cid}.txt", content_type=None, size=1,
        message_id=cid, channel_id=cid, author_id=7, timestamp=None)
    searched = []

    async def fake_recent(channel, user_id, **kw):
        searched.append(channel.id)
        if channel.id == 1:
            # A moderator removes access to both channels mid-search.
            allowed[1] = allowed[2] = False
        return [ref(channel.id)]

    monkeypatch.setattr(am, "find_recent_attachments", fake_recent)
    got = await am.find_attachments_cross_channel(
        _guild([c1, c2], me), 7, 1, requester=requester)
    # Channel 1's results are dropped, channel 2 is never read.
    assert got == []
    assert searched == [1]


async def test_private_channel_lookup_failure_fails_closed(monkeypatch):
    async def boom():
        raise RuntimeError("db down")

    assert await am._private_channel_ids(SimpleNamespace(get_all_private_channel_ids=boom)) is None
    assert await am._private_channel_ids(None) == set()


def _guild_message(author, channel, content="find that pdf in all channels"):
    return SimpleNamespace(
        content=content, attachments=[], author=author, channel=channel,
        guild=SimpleNamespace(id=50), reference=None,
    )


async def test_requester_without_history_recalls_nothing(monkeypatch):
    """A drop box channel: members post but cannot read history."""
    called = []

    async def spy(*a, **k):
        called.append(1)
        return []

    monkeypatch.setattr(am, "find_reply_target_attachments", spy)
    monkeypatch.setattr(am, "find_recent_attachments", spy)
    monkeypatch.setattr(am, "find_attachments_cross_channel", spy)
    channel = SimpleNamespace(id=1, permissions_for=lambda who: _perms(False))
    got = await am.get_referenced_attachments(
        _guild_message(_member(), channel, "summarize that file"))
    assert got == ([], False)
    # Not a guild member (a webhook or plain User): nothing either, even in a
    # channel everyone can read (council review: the check must be its own).
    open_channel = SimpleNamespace(id=1, permissions_for=lambda who: _perms(True))
    got = await am.get_referenced_attachments(
        _guild_message(MagicMock(spec=discord.User), open_channel, "summarize that file"))
    assert got == ([], False)
    assert called == []


def test_recalled_copy_does_not_replace_a_posted_file_of_the_same_name():
    tools.cache_attachment(1, "report.pdf", b"public", "application/pdf")
    tools.cache_attachment(1, "report.pdf", b"mine", "application/pdf",
                           source_channel_id=2, owner_id=7)
    ok = lambda s, u: True  # noqa: E731
    assert tools.get_cached_attachment(1, "report.pdf", reader_id=7, can_read_source=ok)[0] == b"mine"
    assert tools.get_cached_attachment(1, "report.pdf", reader_id=8)[0] == b"public"
    assert tools.list_cached_attachments(1, reader_id=7, can_read_source=ok) == ["report.pdf"]


async def test_cross_channel_under_thread_on_address_keeps_the_private_parent(monkeypatch):
    """The current channel for the private-channel rule is the one the user
    posted in, not the new thread (PR 106 review)."""
    seen = {}

    async def fake_cross(guild, user_id, current_channel_id, **kw):
        seen["current"] = current_channel_id
        return []

    monkeypatch.setattr(am, "find_attachments_cross_channel", fake_cross)

    async def no_reply(_m):
        return []

    monkeypatch.setattr(am, "find_reply_target_attachments", no_reply)
    parent = SimpleNamespace(id=1, permissions_for=lambda who: _perms(True))
    thread = SimpleNamespace(id=99, permissions_for=lambda who: _perms(True))
    original = SimpleNamespace(channel=parent)
    msg = _guild_message(_member(), thread, "find that pdf in all channels")
    msg._original = original

    async def privates():
        return {1}

    await am.get_referenced_attachments(
        msg, storage=SimpleNamespace(get_all_private_channel_ids=privates))
    assert seen["current"] == 1


async def test_cross_channel_drops_an_earlier_channel_lost_during_a_later_read(monkeypatch):
    # PR 106 council: access to channel 1 is removed while channel 2 is read;
    # channel 1's files must not be returned.
    me, requester = object(), _member()
    allowed = {1: True, 2: True}

    def chan(cid):
        return SimpleNamespace(
            id=cid, name=f"c{cid}",
            permissions_for=lambda who, cid=cid: _perms(who is me or allowed[cid]),
        )

    c1, c2 = chan(1), chan(2)
    ref = lambda cid: am.AttachmentRef(  # noqa: E731
        url="u", filename=f"f{cid}.txt", content_type=None, size=1,
        message_id=cid, channel_id=cid, author_id=7, timestamp=cid)

    async def fake_recent(channel, user_id, **kw):
        if channel.id == 2:
            allowed[1] = False
        return [ref(channel.id)]

    monkeypatch.setattr(am, "find_recent_attachments", fake_recent)
    got = await am.find_attachments_cross_channel(
        _guild([c1, c2], me), 7, 1, requester=requester)
    assert [a.channel_id for a in got] == [2]


async def test_cross_channel_checks_the_member_as_cached_now(monkeypatch):
    # A role removed after the message was seen: the live member decides.
    me, captured, live = object(), _member(), _member()
    chan = SimpleNamespace(
        id=1, name="c1",
        permissions_for=lambda who: _perms(who is me or who is captured))
    guild = SimpleNamespace(id=50, me=me, text_channels=[chan],
                            get_channel={chan.id: chan}.get,
                            get_member=lambda uid: live)

    async def fake_recent(channel, user_id, **kw):
        return [am.AttachmentRef(url="u", filename="f.txt", content_type=None, size=1,
                                 message_id=1, channel_id=1, author_id=7, timestamp=1)]

    monkeypatch.setattr(am, "find_recent_attachments", fake_recent)
    assert await am.find_attachments_cross_channel(guild, 7, 1, requester=captured) == []


def test_a_new_upload_is_not_hidden_by_an_older_recalled_copy(monkeypatch):
    # PR 106 council: recall report.pdf from another channel, then upload a
    # new report.pdf here; the reader gets the new one.
    clock = [1000.0]
    monkeypatch.setattr(tools.time, "time", lambda: clock[0])
    tools.cache_attachment(1, "report.pdf", b"old recalled", "application/pdf",
                           source_channel_id=2, owner_id=7)
    clock[0] += 10
    tools.cache_attachment(1, "report.pdf", b"new upload", "application/pdf",
                           owner_id=7)
    # The old copy stays visible to its owner, so newest-wins is what picks
    # the new upload (PR 108 review).
    ok = lambda s, u: True  # noqa: E731
    assert tools.get_cached_attachment(1, "report.pdf", reader_id=7, can_read_source=ok)[0] == b"new upload"
    # Owner-bound: another member asks through recall on their own turn.
    assert tools.get_cached_attachment(1, "report.pdf", reader_id=8) is None


def test_a_file_cached_on_ones_turn_is_not_shared_in_a_post_only_channel():
    # PR 106 council: a member without Read Message History in this channel
    # must not read or see the name of a file cached on someone else's turn,
    # even one posted in this very channel.
    tools.cache_attachment(1, "grades.pdf", b"x" * 20000, "application/pdf", owner_id=7)
    assert tools.get_cached_attachment(1, "grades.pdf", reader_id=7) is not None
    assert tools.get_cached_attachment(1, "grades.pdf", reader_id=8) is None
    assert tools.list_cached_attachments(1, reader_id=8) == []


def test_a_recalled_file_without_an_owner_is_not_cached():
    tools.cache_attachment(1, "x.pdf", b"x", "application/pdf", source_channel_id=2)
    assert tools.list_cached_attachments(1) == []
    assert tools.get_cached_attachment(1, "x.pdf") is None


async def test_cross_channel_inside_a_thread_keeps_its_private_parent(monkeypatch):
    """A follow-up turn inside a thread of a private channel: the parent is
    the current channel, so it is still searched (PR 106 council review)."""
    seen = {}

    async def fake_cross(guild, user_id, current_channel_id, **kw):
        seen["current"] = current_channel_id
        return []

    monkeypatch.setattr(am, "find_attachments_cross_channel", fake_cross)

    async def no_reply(_m):
        return []

    monkeypatch.setattr(am, "find_reply_target_attachments", no_reply)
    thread = MagicMock(spec=discord.Thread)
    thread.id, thread.parent_id = 99, 1
    thread.permissions_for = lambda who: _perms(True)
    msg = _guild_message(_member(), thread, "find that pdf in all channels")

    async def privates():
        return {1}

    await am.get_referenced_attachments(
        msg, storage=SimpleNamespace(get_all_private_channel_ids=privates))
    assert seen["current"] == 1


async def test_cross_channel_keeps_nothing_once_the_requester_left(monkeypatch):
    # PR 106 security review: the member leaves (or is kicked) while a
    # channel is read; the cache no longer has them, so nothing is kept.
    me, requester = object(), _member()
    members = {7: requester}
    chan = SimpleNamespace(id=1, name="c1", permissions_for=lambda who: _perms(True))
    guild = SimpleNamespace(id=50, me=me, text_channels=[chan],
                            get_channel={chan.id: chan}.get,
                            get_member=lambda uid: members.get(uid))

    async def fake_recent(channel, user_id, **kw):
        members.clear()
        return [am.AttachmentRef(url="u", filename="f.txt", content_type=None, size=1,
                                 message_id=1, channel_id=1, author_id=7, timestamp=1)]

    monkeypatch.setattr(am, "find_recent_attachments", fake_recent)
    assert await am.find_attachments_cross_channel(guild, 7, 1, requester=requester) == []


def test_a_file_posted_here_is_shared_with_members_who_can_read_history():
    # PR 106 security review: in a shared thread another member's follow-up
    # still reads a large file posted there; in a post-only channel a member
    # without Read Message History does not, and does not see its name.
    tools.cache_attachment(1, "spec.pdf", b"x" * 20000, "application/pdf", owner_id=7)
    readers = {8}
    can_read = lambda uid: uid in readers  # noqa: E731
    assert tools.get_cached_attachment(1, "spec.pdf", reader_id=8, can_read_here=can_read) is not None
    assert tools.list_cached_attachments(1, reader_id=8, can_read_here=can_read) == ["spec.pdf"]
    assert tools.get_cached_attachment(1, "spec.pdf", reader_id=9, can_read_here=can_read) is None
    assert tools.list_cached_attachments(1, reader_id=9, can_read_here=can_read) == []
    # A file recalled from another channel stays with its owner even for
    # members who can read this channel.
    tools.cache_attachment(1, "secret.pdf", b"s", "application/pdf",
                           source_channel_id=2, owner_id=7)
    assert tools.get_cached_attachment(1, "secret.pdf", reader_id=8, can_read_here=can_read) is None


def test_an_older_owned_copy_loses_to_a_newer_file_posted_here(monkeypatch):
    # Newest wins across different keys (council review): an owned recalled
    # copy, then an ownerless file posted here later.
    clock = [1000.0]
    monkeypatch.setattr(tools.time, "time", lambda: clock[0])
    tools.cache_attachment(1, "r.pdf", b"old", "application/pdf",
                           source_channel_id=2, owner_id=7)
    clock[0] += 5
    tools.cache_attachment(1, "r.pdf", b"new", "application/pdf")
    ok = lambda s, u: True  # noqa: E731
    assert tools.get_cached_attachment(1, "r.pdf", reader_id=7, can_read_source=ok)[0] == b"new"


def test_channel_history_reader_checks_the_live_member():
    member = MagicMock(spec=discord.Member)
    guild = SimpleNamespace(get_member=lambda uid: member if uid == 7 else None)
    ch = SimpleNamespace(guild=guild, permissions_for=lambda m: _perms(m is member))
    check = tools.channel_history_reader(ch)
    assert check(7) is True
    assert check(8) is False
    assert tools.channel_history_reader(None) is None
    assert tools.channel_history_reader(SimpleNamespace(guild=None))(5) is True


def test_channel_history_reader_fails_closed_on_an_uncheckable_channel():
    # PR 106 security review: a PartialMessageable has a guild but no
    # permissions_for; an uncached server channel has guild_id but no guild.
    partial = SimpleNamespace(guild=SimpleNamespace(get_member=lambda uid: None), guild_id=50)
    assert tools.channel_history_reader(partial) is None
    assert tools.channel_history_reader(SimpleNamespace(guild=None, guild_id=50)) is None

    def boom(m):
        raise RuntimeError("no perms")

    member = MagicMock(spec=discord.Member)
    ch = SimpleNamespace(guild=SimpleNamespace(get_member=lambda uid: member), permissions_for=boom)
    assert tools.channel_history_reader(ch)(7) is False


async def test_uncached_server_channel_recalls_nothing(monkeypatch):
    # PR 106 security review: no guild but a guild_id is a server channel
    # that cannot be checked, not a DM.
    called = []

    async def spy(*a, **k):
        called.append(1)
        return []

    monkeypatch.setattr(am, "find_reply_target_attachments", spy)
    monkeypatch.setattr(am, "find_recent_attachments", spy)
    partial = SimpleNamespace(id=5, guild_id=50)
    msg = SimpleNamespace(content="summarize that file", attachments=[],
                          author=MagicMock(spec=discord.User), channel=partial,
                          guild=None, reference=None)
    assert await am.get_referenced_attachments(msg) == ([], False)
    assert called == []


def test_can_read_history_fails_closed_on_an_uncheckable_channel():
    assert am._can_read_history(SimpleNamespace(), _member()) is False

    def boom(who):
        raise RuntimeError("no")

    assert am._can_read_history(SimpleNamespace(permissions_for=boom), _member()) is False
    assert am._can_read_history(SimpleNamespace(permissions_for=lambda w: _perms(True)), None) is False
