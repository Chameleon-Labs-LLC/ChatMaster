from datetime import datetime, timezone
from app.anti_spam import MsgRecord


def test_msgrecord_fields():
    r = MsgRecord(
        author_id=1, channel_id=2, message_id=3,
        created_at=datetime(2026, 6, 20, tzinfo=timezone.utc),
        fingerprint="free nitro", jump_url="http://j", snippet="free nitro",
    )
    assert r.author_id == 1 and r.fingerprint == "free nitro"
