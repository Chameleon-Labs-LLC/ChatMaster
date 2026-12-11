"""Tests for channel guide collection, markdown, and embed chunking."""
from types import SimpleNamespace

import pytest

from app.channel_guide import (
    GuideCategory, GuideChannel, build_cache_payload, build_html,
    build_markdown, build_summary_prompt, chunk_for_embeds, collect_channels,
    delete_html, html_url, parse_summary_response, summarize_channels,
    write_html,
)


def fake_channel(id, name, topic="", kind="text", visible=True):
    return SimpleNamespace(
        id=id, name=name, topic=topic,
        type=SimpleNamespace(name=kind),
        permissions_for=lambda role, _v=visible: SimpleNamespace(view_channel=_v),
    )


def fake_guild(pairs, name="Test Guild"):
    return SimpleNamespace(name=name, default_role=object(), by_category=lambda: pairs)


def test_collect_filters_private_and_voice():
    guild = fake_guild([
        (None, [fake_channel(1, "general", "Chat here"),
                fake_channel(2, "staff", "Secrets", visible=False),
                fake_channel(3, "lounge-vc", kind="voice")]),
        (SimpleNamespace(name="Projects"), [fake_channel(4, "dev", "Dev talk", kind="forum"),
                                            fake_channel(5, "news", "Updates", kind="news")]),
    ])
    cats = collect_channels(guild)
    assert [c.name for c in cats] == ["General", "Projects"]
    assert [ch.id for ch in cats[0].channels] == [1]
    assert [ch.id for ch in cats[1].channels] == [4, 5]
    assert cats[1].channels[0].kind == "forum"


def test_collect_strips_surrogates_and_skips_empty_categories():
    guild = fake_guild([
        (SimpleNamespace(name="Hidden"), [fake_channel(1, "x", visible=False)]),
        (None, [fake_channel(2, "ok", "bad\ud83dsurrogate")]),
    ])
    cats = collect_channels(guild)
    assert len(cats) == 1
    assert "\ud83d" not in cats[0].channels[0].topic
    assert "badsurrogate" == cats[0].channels[0].topic


def test_build_markdown_format():
    cats = [GuideCategory(name="General", channels=[
        GuideChannel(id=1, name="general", topic="Chat", kind="text", summary="Daily chat"),
        GuideChannel(id=2, name="empty", topic="", kind="text", summary=""),
    ])]
    md = build_markdown("My Server", cats, "2026-08-05 15:00 UTC")
    assert md.startswith("# My Server — Channel Guide\n_Generated 2026-08-05 15:00 UTC_\n")
    assert "## General" in md
    assert "- **#general** — Daily chat" in md
    assert "- **#empty** — —" in md          # empty summary AND topic → em dash


def test_markdown_falls_back_to_topic_when_no_summary():
    cats = [GuideCategory(name="G", channels=[
        GuideChannel(id=1, name="a", topic="Raw topic", kind="text", summary="")])]
    assert "- **#a** — Raw topic" in build_markdown("S", cats, "now")


def test_chunk_small_guide_single_chunk_with_link():
    chunks = chunk_for_embeds("# T\n\n## A\n- **#x** — y", "https://docs.example/g.html")
    assert len(chunks) == 1
    assert chunks[0].endswith("[Full interactive guide](https://docs.example/g.html)")


def test_chunk_splits_and_respects_limits():
    sections = "\n\n".join(f"## Cat{i}\n" + "\n".join(f"- **#c{i}-{j}** — desc" for j in range(60))
                           for i in range(8))
    chunks = chunk_for_embeds(f"# T\n\n{sections}", "https://docs.example/g.html")
    assert all(len(c) <= 4096 for c in chunks)
    assert sum(len(c) for c in chunks) <= 6000
    assert "truncated" in chunks[-1] or "Full interactive guide" in chunks[-1]


def test_chunk_link_never_overflows_embed_cap_at_boundary():
    # A single ~3999-char block used to get the link appended AFTER budget
    # accounting, blowing Discord's 4096 embed-description cap.
    url = "https://docs.chameleonlabs.ai/channel-guide-1234567890123456789.html"
    block = "\n".join("x" * 99 for _ in range(40))  # 40*100-1 = 3999 chars
    chunks = chunk_for_embeds(block, url)
    assert all(len(c) <= 4096 for c in chunks)
    assert "Full interactive guide" in chunks[-1]


def test_chunk_truncation_note_never_overflows_embed_cap():
    # Many pre-split blocks land the last kept chunk in the 3950-4000 range,
    # where the (longer) truncation note used to overflow the 4096 cap.
    url = "https://docs.chameleonlabs.ai/channel-guide-1234567890123456789.html"
    md = "\n\n".join(f"## Cat {i:03d}\n- **#chan-{i:03d}** — d" for i in range(400))
    chunks = chunk_for_embeds(md, url)
    assert all(len(c) <= 4096 for c in chunks)
    assert sum(len(c) for c in chunks) <= 6000
    assert "truncated" in chunks[-1]


def test_cache_payload_round_trip():
    import json
    cats = [GuideCategory(name="G", channels=[
        GuideChannel(id=1, name="a", topic="t", kind="text", summary="s")])]
    payload = json.loads(build_cache_payload("MD", cats, "2026-08-05 15:00 UTC"))
    assert payload == {"markdown": "MD", "generated_at": "2026-08-05 15:00 UTC",
                       "channel_count": 1, "category_count": 1}


class FakeLLM:
    def __init__(self, response=None, exc=None):
        self.response, self.exc = response, exc
        self.calls = []

    async def chat_simple(self, system_prompt, user_message, model=None,
                          max_tokens=500, temperature=0.3):
        self.calls.append({"system": system_prompt, "user": user_message,
                           "model": model, "max_tokens": max_tokens})
        if self.exc:
            raise self.exc
        return self.response


def _cats():
    return [GuideCategory(name="General", channels=[
        GuideChannel(id=11, name="general", topic="Daily chatter " + "x" * 400, kind="text"),
        GuideChannel(id=22, name="no-topic", topic="", kind="forum"),
    ])]


def test_build_summary_prompt_contains_ids_and_truncates_topics():
    prompt = build_summary_prompt("My Server", _cats())
    assert "My Server" in prompt
    assert "11 | #general |" in prompt
    assert "22 | #no-topic |" in prompt
    assert "x" * 301 not in prompt          # topic capped at 300 chars


def test_parse_summary_response_plain_and_fenced():
    assert parse_summary_response('{"11": "Chat here"}') == {"11": "Chat here"}
    fenced = '```json\n{"11": "Chat here", "22": "  Forum  "}\n```'
    assert parse_summary_response(fenced) == {"11": "Chat here", "22": "Forum"}


def test_parse_summary_response_rejects_non_object():
    with pytest.raises(Exception):
        parse_summary_response('["not", "a", "dict"]')


@pytest.mark.asyncio
async def test_summarize_fills_summaries():
    cats = _cats()
    llm = FakeLLM(response='{"11": "General discussion", "22": "Dev forum"}')
    used = await summarize_channels("S", cats, llm)
    assert used is True
    assert cats[0].channels[0].summary == "General discussion"
    assert cats[0].channels[1].summary == "Dev forum"


@pytest.mark.asyncio
async def test_summarize_falls_back_on_llm_error():
    cats = _cats()
    used = await summarize_channels("S", cats, FakeLLM(exc=RuntimeError("boom")))
    assert used is False
    assert cats[0].channels[0].summary.startswith("Daily chatter")
    assert len(cats[0].channels[0].summary) <= 200
    assert cats[0].channels[1].summary == ""          # no topic → markdown shows em dash


@pytest.mark.asyncio
async def test_summarize_falls_back_on_bad_json_and_none_llm():
    cats = _cats()
    assert await summarize_channels("S", cats, FakeLLM(response="not json")) is False
    assert await summarize_channels("S", cats, None) is False


@pytest.mark.asyncio
async def test_summarize_partial_response_falls_back_per_channel():
    cats = _cats()
    used = await summarize_channels("S", cats, FakeLLM(response='{"11": "Chat"}'))
    assert used is True
    assert cats[0].channels[0].summary == "Chat"
    assert cats[0].channels[1].summary == ""          # missing id → topic fallback ("")


def test_build_html_uses_tristate_with_channel_labels():
    cats = [GuideCategory(name="General", channels=[
        GuideChannel(id=1, name="general", topic="Daily <chat>", kind="text", summary="Chat here"),
        GuideChannel(id=2, name="dev-forum", topic="", kind="forum", summary="Dev talk"),
    ])]
    html = build_html("My Server", cats, "2026-08-05 15:00 UTC")
    assert "My Server — Channel Guide" in html
    assert "▼ Channels" in html and "▼▼ Full Topics" in html
    assert "id='item-1'" in html
    assert "#general" in html
    assert "Daily &lt;chat&gt;" in html          # topic escaped
    assert "Daily <chat>" not in html
    assert "No topic set" in html                 # empty-topic details
    assert "Forum" in html                        # kind badge
    assert "Generated 2026-08-05 15:00 UTC" in html


def test_write_html_and_url(tmp_path):
    path = write_html("<html></html>", 1234, output_dir=str(tmp_path))
    assert path.name == "channel-guide-1234.html"
    assert path.read_text(encoding="utf-8") == "<html></html>"
    assert html_url("https://docs.chameleonlabs.ai", 1234) == \
        "https://docs.chameleonlabs.ai/channel-guide-1234.html"
    assert html_url("https://docs.chameleonlabs.ai/", 1234) == \
        "https://docs.chameleonlabs.ai/channel-guide-1234.html"


def test_commands_registered_in_validator():
    from app.command_validator import AVAILABLE_COMMANDS, USER_COMMANDS
    assert "channel guide" in AVAILABLE_COMMANDS
    assert "channel guide_generate" in AVAILABLE_COMMANDS
    assert "channel guide" in USER_COMMANDS
    assert "channel guide_generate" not in USER_COMMANDS


def test_guild_name_surrogates_stripped_in_markdown_and_html():
    cats = [GuideCategory(name="G", channels=[
        GuideChannel(id=1, name="a", topic="t", kind="text", summary="s")])]
    bad_name = "My\ud83dServer"
    md = build_markdown(bad_name, cats, "now")
    html = build_html(bad_name, cats, "now")
    assert "\ud83d" not in md
    assert "\ud83d" not in html
    assert "MyServer — Channel Guide" in md
    # write_html must not raise on the produced HTML
    html.encode("utf-8")


def test_collect_collapses_newlines_in_topics():
    guild = fake_guild([(None, [fake_channel(1, "a", "line one\nline two\n\nline three")])])
    cats = collect_channels(guild)
    assert cats[0].channels[0].topic == "line one line two line three"


@pytest.mark.asyncio
async def test_summarize_scales_max_tokens_with_channel_count():
    many = [GuideCategory(name="G", channels=[
        GuideChannel(id=i, name=f"c{i}", topic="", kind="text") for i in range(200)])]
    llm = FakeLLM(response="{}")
    await summarize_channels("S", many, llm)
    assert llm.calls[0]["max_tokens"] == 1000 + 40 * 200
    few = [GuideCategory(name="G", channels=[
        GuideChannel(id=i, name=f"c{i}", topic="", kind="text") for i in range(500)])]
    llm2 = FakeLLM(response="{}")
    await summarize_channels("S", few, llm2)
    assert llm2.calls[0]["max_tokens"] == 16000   # capped


def test_delete_html_removes_published_page(tmp_path):
    write_html("<html></html>", 42, output_dir=str(tmp_path))
    assert delete_html(42, output_dir=str(tmp_path)) is True
    assert not (tmp_path / "channel-guide-42.html").exists()
    assert delete_html(42, output_dir=str(tmp_path)) is False   # already gone


def test_guide_generate_uses_real_llm_attribute():
    """Regression for PR #95 review: handler referenced self.llm, which does
    not exist on the bot class (the attribute is self.llm_client)."""
    import re
    from pathlib import Path
    src = Path("app/discord_client.py").read_text(encoding="utf-8")
    start = src.index("async def channel_guide_generate_cmd")
    block = src[start:start + 4000]
    assert "self.llm_client" in block
    assert not re.search(r"self\.llm\b(?!_)", block)
