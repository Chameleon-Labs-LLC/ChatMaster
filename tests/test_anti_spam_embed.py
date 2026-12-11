from datetime import datetime, timezone
from app.anti_spam import (
    build_proposal_payload, Detection, MsgRecord,
    pick_representative, build_trigger_summary,
)


def _rec(author_id=7, channel_id=100, message_id=200):
    return MsgRecord(author_id=author_id, channel_id=channel_id, message_id=message_id,
                     created_at=datetime(2026, 6, 25, tzinfo=timezone.utc),
                     fingerprint="h:abc", jump_url="http://j", snippet="")


def test_pick_representative_returns_first_nonempty_account():
    r = _rec(message_id=201)
    det = Detection("cross_channel", "h:abc", {7: [r], 8: [_rec(author_id=8, message_id=202)]})
    assert pick_representative(det) is r


def test_pick_representative_skips_empty_accounts():
    r = _rec(author_id=9, message_id=203)
    det = Detection("cross_channel", "h:abc", {7: [], 9: [r]})
    assert pick_representative(det) is r


def test_pick_representative_none_when_all_empty():
    det = Detection("cross_channel", "h:abc", {7: [], 8: []})
    assert pick_representative(det) is None


def test_trigger_summary_cross_channel():
    s = build_trigger_summary("cross_channel", 3, 3, 30, 1)
    assert "Cross-channel" in s and "3 channel" in s and "30s" in s


def test_trigger_summary_single_channel():
    s = build_trigger_summary("single_channel", 1, 5, 30, 1)
    assert "Single-channel" in s and "5 message" in s and "1s" in s


def test_payload_lists_other_messages_before_footer():
    det = Detection(trigger_type="cross_channel", fingerprint="free nitro",
                    accounts={7: [], 8: []})
    meta = {
        7: {"mention": "<@7>", "created_display": "<t:1:R>", "channels_hit": 3, "deleted_count": 3},
        8: {"mention": "<@8>", "created_display": "<t:1:R>", "channels_hit": 3, "deleted_count": 3},
    }
    other = {7: [{"channel_name": "general", "jump_url": "http://j/1", "snippet": "hi"}], 8: []}
    payload = build_proposal_payload(
        det, meta, other,
        timeout_expires_at=datetime(2026, 6, 27, 12, 0, tzinfo=timezone.utc),
        sanitize=lambda s: s,
    )
    assert "2 account" in payload["title"]
    blob = "\n".join(payload["lines"])
    assert "<@7>" in blob and "<@8>" in blob
    assert "[#general · hi](http://j/1)" in blob          # jump link present
    assert "Timeout expires" in payload["footer"]
    assert "<t:" in payload["footer"]                      # discord timestamp


def test_payload_truncates_other_messages():
    det = Detection("single_channel", "x", {7: []})
    meta = {7: {"mention": "<@7>", "created_display": "x", "channels_hit": 1, "deleted_count": 5}}
    other = {7: [{"channel_name": "c", "jump_url": f"http://j/{i}", "snippet": "s"} for i in range(15)]}
    payload = build_proposal_payload(det, meta, other,
                                     timeout_expires_at=datetime(2026, 6, 27, tzinfo=timezone.utc),
                                     sanitize=lambda s: s)
    blob = "\n".join(payload["lines"])
    assert blob.count("http://j/") == 10        # capped at 10
    assert "more" in blob                        # truncation noted


def test_payload_includes_channel_names():
    det = Detection("cross_channel", "h:abc", {7: []})
    meta = {7: {"mention": "<@7>", "created_display": "x", "channels_hit": 2,
                "channel_names": ["genXeral", "inXtro"], "deleted_count": 2}}
    payload = build_proposal_payload(det, meta, {7: []},
                                     timeout_expires_at=datetime(2026, 6, 27, tzinfo=timezone.utc),
                                     sanitize=lambda s: s.replace("X", ""))
    blob = "\n".join(payload["lines"])
    assert "#general" in blob and "#intro" in blob   # sanitize applied to channel names


def test_payload_includes_trigger_summary_as_first_line():
    det = Detection("cross_channel", "h:abc", {7: []})
    meta = {7: {"mention": "<@7>", "created_display": "x", "channels_hit": 1, "deleted_count": 1}}
    payload = build_proposal_payload(det, meta, {7: []},
                                     timeout_expires_at=datetime(2026, 6, 27, tzinfo=timezone.utc),
                                     sanitize=lambda s: s,
                                     trigger_summary="Cross-channel raid: identical content across 3 channel(s) within 30s")
    assert payload["lines"][0].startswith("Cross-channel raid")


def test_payload_includes_sample_caption():
    det = Detection("cross_channel", "h:abc", {7: []})
    meta = {7: {"mention": "<@7>", "created_display": "x", "channels_hit": 1, "deleted_count": 1}}
    caption = "↑ Forwarded sample of the deleted content shown above."
    payload = build_proposal_payload(det, meta, {7: []},
                                     timeout_expires_at=datetime(2026, 6, 27, tzinfo=timezone.utc),
                                     sanitize=lambda s: s,
                                     sample_caption=caption)
    assert payload["lines"][-1] == caption


def test_payload_never_surfaces_hash():
    det = Detection("cross_channel", "h:fd09c375deadbeef", {7: []})
    meta = {7: {"mention": "<@7>", "created_display": "x", "channels_hit": 1, "deleted_count": 1}}
    payload = build_proposal_payload(det, meta, {7: []},
                                     timeout_expires_at=datetime(2026, 6, 27, tzinfo=timezone.utc),
                                     sanitize=lambda s: s,
                                     trigger_summary="Cross-channel raid: identical content across 1 channel(s) within 30s")
    whole = payload["title"] + "\n".join(payload["lines"]) + payload["footer"]
    assert "fd09c375" not in whole
