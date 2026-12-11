from datetime import datetime, timezone, timedelta
from app.anti_spam import MessageBuffer, MsgRecord

BASE = datetime(2026, 6, 20, 12, 0, 0, tzinfo=timezone.utc)


def rec(author, channel, mid, secs, fp="free nitro"):
    return MsgRecord(author, channel, mid, BASE + timedelta(seconds=secs), fp,
                     f"http://j/{mid}", fp)


def test_add_and_recent():
    buf = MessageBuffer(retention_minutes=10)
    buf.add(1, rec(7, 100, 1, 0))
    buf.add(1, rec(7, 101, 2, 0.5))
    assert [r.message_id for r in buf.recent(1, 7)] == [1, 2]


def test_prunes_old_by_newest_seen():
    buf = MessageBuffer(retention_minutes=10)
    buf.add(1, rec(7, 100, 1, 0))
    buf.add(1, rec(7, 100, 2, 60 * 11))  # 11 min later -> first pruned
    ids = [r.message_id for r in buf.recent(1, 7)]
    assert ids == [2]


def test_guild_isolation():
    buf = MessageBuffer(retention_minutes=10)
    buf.add(1, rec(7, 100, 1, 0))
    buf.add(2, rec(7, 100, 2, 0))
    assert [r.message_id for r in buf.recent(1, 7)] == [1]
    assert [r.message_id for r in buf.recent(2, 7)] == [2]
    assert buf.authors(1) == [7]
