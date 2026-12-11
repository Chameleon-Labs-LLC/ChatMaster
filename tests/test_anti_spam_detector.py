from datetime import datetime, timezone, timedelta
from app.anti_spam import (
    MessageBuffer, MsgRecord, SpamDetector, DetectorConfig,
)

BASE = datetime(2026, 6, 20, 12, 0, 0, tzinfo=timezone.utc)
CFG = DetectorConfig(
    window_seconds=1, cross_channel_min_channels=3,
    single_channel_min_messages=5, similarity_threshold=0.9,
    coordination_window_seconds=10, cross_channel_window_seconds=1,
)


def rec(author, channel, mid, secs, fp="free nitro"):
    return MsgRecord(author, channel, mid, BASE + timedelta(seconds=secs), fp,
                     f"http://j/{mid}", fp)


def make(exempt=()):
    buf = MessageBuffer(retention_minutes=10)
    det = SpamDetector(buf, CFG, is_exempt=lambda uid: uid in exempt)
    return buf, det


def feed(buf, det, r):
    buf.add(1, r)
    return det.evaluate(1, r)


def test_cross_channel_triggers_at_three():
    buf, det = make()
    assert feed(buf, det, rec(7, 100, 1, 0.0)) is None
    assert feed(buf, det, rec(7, 101, 2, 0.3)) is None
    d = feed(buf, det, rec(7, 102, 3, 0.6))
    assert d is not None and d.trigger_type == "cross_channel"
    assert 7 in d.accounts and len(d.accounts[7]) == 3


def test_single_channel_triggers_at_five():
    buf, det = make()
    for i in range(4):
        assert feed(buf, det, rec(7, 100, i + 1, i * 0.1)) is None
    d = feed(buf, det, rec(7, 100, 5, 0.4))
    assert d is not None and d.trigger_type == "single_channel"


def test_window_excludes_old_messages():
    buf, det = make()
    feed(buf, det, rec(7, 100, 1, 0.0))
    feed(buf, det, rec(7, 101, 2, 0.3))
    # third message is >1s after the first -> only 2 in window -> no trigger
    assert feed(buf, det, rec(7, 102, 3, 2.0)) is None


def test_paced_cross_channel_raid_triggers():
    """Regression: a raid paced slower than the tight single-channel window must
    still trip cross-channel detection via the wider cross-channel window.

    Mirrors the real 2026-06-21 raid: same message dripped across many channels
    ~2-6s apart, which never put 3 channels inside a 1s window.
    """
    buf = MessageBuffer(retention_minutes=10)
    cfg = DetectorConfig(
        window_seconds=1, cross_channel_min_channels=3,
        single_channel_min_messages=5, similarity_threshold=0.9,
        coordination_window_seconds=30, cross_channel_window_seconds=30,
    )
    det = SpamDetector(buf, cfg, is_exempt=lambda uid: False)
    assert feed(buf, det, rec(7, 100, 1, 0.0)) is None
    assert feed(buf, det, rec(7, 101, 2, 5.0)) is None   # 5s later, outside 1s window
    d = feed(buf, det, rec(7, 102, 3, 11.0))             # 11s span total
    assert d is not None and d.trigger_type == "cross_channel"
    assert len(d.accounts[7]) == 3


def test_paced_single_channel_does_not_trigger():
    """A user repeating themselves in ONE channel, spaced out, must not trip:
    single-channel detection stays on the tight window to avoid false positives."""
    buf = MessageBuffer(retention_minutes=10)
    cfg = DetectorConfig(
        window_seconds=1, cross_channel_min_channels=3,
        single_channel_min_messages=5, similarity_threshold=0.9,
        coordination_window_seconds=30, cross_channel_window_seconds=30,
    )
    det = SpamDetector(buf, cfg, is_exempt=lambda uid: False)
    for i in range(5):
        # 5 near-identical posts in one channel, 3s apart -> spans 12s, never
        # 5 within the tight 1s single-channel window
        assert feed(buf, det, rec(7, 100, i + 1, i * 3.0)) is None


def test_dissimilar_text_does_not_group():
    buf, det = make()
    feed(buf, det, rec(7, 100, 1, 0.0, fp="hello everyone"))
    feed(buf, det, rec(7, 101, 2, 0.2, fp="completely different"))
    assert feed(buf, det, rec(7, 102, 3, 0.4, fp="yet another thing")) is None


def test_exempt_author_never_triggers():
    buf, det = make(exempt={7})
    feed(buf, det, rec(7, 100, 1, 0.0))
    feed(buf, det, rec(7, 101, 2, 0.3))
    assert feed(buf, det, rec(7, 102, 3, 0.6)) is None


def test_dedup_only_fires_once_per_burst():
    buf, det = make()
    feed(buf, det, rec(7, 100, 1, 0.0))
    feed(buf, det, rec(7, 101, 2, 0.3))
    assert feed(buf, det, rec(7, 102, 3, 0.6)) is not None
    # another matching message in the same burst -> no second detection
    assert feed(buf, det, rec(7, 103, 4, 0.7)) is None


def test_coordinated_grouping_includes_other_accounts():
    buf, det = make()
    # account 7 trips first across 3 channels
    feed(buf, det, rec(7, 100, 1, 0.0))
    feed(buf, det, rec(7, 101, 2, 0.1))
    d7 = feed(buf, det, rec(7, 102, 3, 0.2))  # account 7 trips here
    assert d7 is not None
    assert set(d7.accounts.keys()) == {7}
    # account 8 also posts the same fp across 3 channels within coordination window
    # but after author 7 tripped (so coordination check skips already-active author 7)
    feed(buf, det, rec(8, 100, 10, 0.3))
    feed(buf, det, rec(8, 101, 11, 0.4))
    d8 = feed(buf, det, rec(8, 102, 12, 0.5))  # account 8 trips
    assert d8 is not None
    assert set(d8.accounts.keys()) == {8}  # no coordination: author 7 already active


def test_coordinated_does_not_double_report_active_author():
    """Test that already-active coordinated authors aren't duplicated.

    Regression test for bug where if author 8 trips first (and is marked active),
    then author 7 trips, author 8 was incorrectly re-included in the
    coordination grouping for author 7's Detection.
    """
    buf, det = make()
    # author 8 trips FIRST across 3 channels
    feed(buf, det, rec(8, 100, 10, 0.0))
    feed(buf, det, rec(8, 101, 11, 0.2))
    d8 = feed(buf, det, rec(8, 102, 12, 0.4))
    assert d8 is not None
    assert set(d8.accounts.keys()) == {8}

    # author 7 trips SECOND across 3 channels (same fingerprint, within coord window)
    feed(buf, det, rec(7, 100, 1, 0.1))
    feed(buf, det, rec(7, 101, 2, 0.3))
    d7 = feed(buf, det, rec(7, 102, 3, 0.5))
    assert d7 is not None
    # author 7's Detection should NOT include author 8 (already active)
    assert set(d7.accounts.keys()) == {7}
    assert 8 not in d7.accounts


def test_clear_allows_redetection():
    """Regression test for FIX 1: clear() must restore re-detectability.

    Without clear(), a second burst from the same (guild, author, fingerprint)
    returns None (dedup). After clear() it must fire a new Detection.
    """
    buf, det = make()
    # Trigger a cross-channel detection for author 7
    feed(buf, det, rec(7, 100, 1, 0.0))
    feed(buf, det, rec(7, 101, 2, 0.3))
    d1 = feed(buf, det, rec(7, 102, 3, 0.6))
    assert d1 is not None and d1.trigger_type == "cross_channel"

    # Without clear, another matching message returns None (dedup)
    assert feed(buf, det, rec(7, 103, 4, 0.7)) is None

    # After clear, re-detection must fire for a fresh burst (use timestamps well
    # outside the 1s window so old messages don't bleed into the new window)
    det.clear(1, 7, "free nitro")
    feed(buf, det, rec(7, 100, 10, 60.0))
    feed(buf, det, rec(7, 101, 11, 60.3))
    d2 = feed(buf, det, rec(7, 102, 12, 60.6))
    assert d2 is not None and d2.trigger_type == "cross_channel"
