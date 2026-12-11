"""/search shows times in each reader's own time zone (#46)."""
from datetime import datetime, timezone

from app.channel_search import ChannelSearchManager, SearchResult
from app.discord_client import _chunk
from app.time_utils import parse_stored_timestamp, to_discord_timestamp


def _result(ts):
    return SearchResult(
        message_id=1, channel_id=2, channel_name="general", author_id=3, author_name="nick",
        content="hello", timestamp=ts, jump_url="", score=1.0, source="discord",
    )


def test_naive_time_is_taken_as_utc():
    naive = datetime(2026, 12, 5, 22, 0)
    aware = naive.replace(tzinfo=timezone.utc)
    assert to_discord_timestamp(naive) == to_discord_timestamp(aware)


def test_results_no_longer_print_utc_clock_time():
    svc = object.__new__(ChannelSearchManager)
    ts = datetime(2026, 12, 5, 22, 0, tzinfo=timezone.utc)
    text = svc.format_results([_result(ts)], "hello", 1)
    assert f"<t:{int(ts.timestamp())}:f>" in text
    assert "2026-12-05 22:00" not in text


def test_embed_puts_markup_in_the_field_value():
    svc = object.__new__(ChannelSearchManager)
    ts = datetime(2026, 12, 5, 22, 0, tzinfo=timezone.utc)
    embed = svc.format_results_embed([_result(ts)], "hello", 1)
    field = embed.fields[0]
    assert "<t:" not in field.name
    assert f"<t:{int(ts.timestamp())}:f>" in field.value


def test_chunks_split_on_lines_and_keep_markup_whole():
    line = "1. <t:1796508000:f> #general — @nick: " + "x" * 60
    text = "\n".join([line] * 50)
    chunks = _chunk(text, 300)
    assert all(len(c) <= 300 for c in chunks)
    assert all(c.count("<t:") == c.count(":f>") for c in chunks)
    assert sum(c.count("<t:") for c in chunks) == 50


def test_legacy_stored_times_parse_as_aware_utc():
    legacy = parse_stored_timestamp("2026-12-05 22:00:00")
    modern = parse_stored_timestamp("2026-12-05T22:00:00+00:00")
    assert legacy.tzinfo is not None and legacy == modern
    # aware results from both sources sort without TypeError
    sorted([legacy, datetime(2026, 1, 1, tzinfo=timezone.utc)])


def test_channel_search_module_adds_no_time_helpers():
    """channel_search.py is deprecated; time handling stays in time_utils."""
    import app.channel_search as cs

    for name in ("discord_timestamp", "_stored_time", "chunk_lines"):
        assert not hasattr(cs, name)
