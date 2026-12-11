"""Channel guide generation: collection, AI one-liners, markdown, HTML.

Builds a per-guild channel directory from @everyone-visible text-like
channels. The inline markdown version is cached in the per-guild settings
store; the HTML version is written to Docs/generated/ and served at
docs.chameleonlabs.ai. See Plans/Channel_Guide_Design.md.

This module must stay free of discord/litellm imports — guild objects and
the LLM client are duck-typed parameters.
"""
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from app.interactive_docs import DocCategory, DocItem, escape_html, render_interactive_page

log = logging.getLogger(__name__)

GUIDE_SETTINGS_KEY = "channel_guide"

_TEXTLIKE_TYPES = {"text", "news", "forum"}
_EMBED_CHUNK_LIMIT = 4000       # per-embed budget (Discord cap: 4096)
_EMBED_TOTAL_BUDGET = 5600      # combined budget (Discord cap: 6000/message)
_EMBED_DESC_HARD_CAP = 4096     # Discord's hard cap per embed description


@dataclass
class GuideChannel:
    id: int
    name: str
    topic: str
    kind: str
    summary: str = ""


@dataclass
class GuideCategory:
    name: str
    channels: list = field(default_factory=list)


def _strip_surrogates(s: str) -> str:
    return "".join(ch for ch in s if not 0xD800 <= ord(ch) <= 0xDFFF)


def collect_channels(guild) -> list:
    """Collect @everyone-visible text-like channels grouped by category.

    Only channels the guild's default role can view are included — the HTML
    output is world-readable.
    """
    categories = []
    default_role = guild.default_role
    for category, channels in guild.by_category():
        entries = []
        for ch in channels:
            kind = getattr(getattr(ch, "type", None), "name", "")
            if kind not in _TEXTLIKE_TYPES:
                continue
            try:
                if not ch.permissions_for(default_role).view_channel:
                    continue
            except Exception:
                log.exception("permissions_for failed for channel %s; skipping", getattr(ch, "id", "?"))
                continue
            # Collapse all whitespace (incl. newlines) in topics: multi-line
            # topics would fake extra rows in the LLM prompt's line format and
            # break the one-line markdown list entries.
            topic = " ".join(_strip_surrogates(getattr(ch, "topic", None) or "").split())
            entries.append(GuideChannel(
                id=ch.id,
                name=_strip_surrogates(ch.name or ""),
                topic=topic,
                kind=kind,
            ))
        if entries:
            cat_name = _strip_surrogates(category.name) if category else "General"
            categories.append(GuideCategory(name=cat_name, channels=entries))
    return categories


def build_markdown(guild_name: str, categories: list, generated_at: str) -> str:
    guild_name = _strip_surrogates(guild_name)
    lines = [f"# {guild_name} — Channel Guide", f"_Generated {generated_at}_", ""]
    for cat in categories:
        lines.append(f"## {cat.name}")
        for ch in cat.channels:
            desc = ch.summary or ch.topic or "—"
            lines.append(f"- **#{ch.name}** — {desc}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def chunk_for_embeds(markdown: str, html_url: str) -> list:
    """Split guide markdown into embed-description chunks.

    Discord limits: 4096 chars per embed description, 6000 combined per
    message. Oversized guides are truncated with a link to the full HTML.
    """
    link_line = f"\n\n📖 [Full interactive guide]({html_url})"
    truncated_note = f"\n\n… truncated — see the 📖 [Full interactive guide]({html_url})"

    blocks = []
    for block in markdown.split("\n\n"):
        while len(block) > _EMBED_CHUNK_LIMIT:
            cut = block.rfind("\n", 0, _EMBED_CHUNK_LIMIT)
            cut = cut if cut > 0 else _EMBED_CHUNK_LIMIT
            blocks.append(block[:cut])
            block = block[cut:].lstrip("\n")
        if block:
            blocks.append(block)

    chunks = []
    current = ""
    for block in blocks:
        candidate = f"{current}\n\n{block}" if current else block
        if len(candidate) <= _EMBED_CHUNK_LIMIT:
            current = candidate
        else:
            chunks.append(current)
            current = block
    if current:
        chunks.append(current)

    kept, used, truncated = [], 0, False
    for chunk in chunks:
        if used + len(chunk) > _EMBED_TOTAL_BUDGET:
            truncated = True
            break
        kept.append(chunk)
        used += len(chunk)
    if not kept:
        kept = [""]
    # The appended note must never push the final chunk past Discord's
    # 4096-char embed-description cap: reserve room for the longer note and
    # trim the last chunk at a line boundary if needed.
    limit = _EMBED_DESC_HARD_CAP - max(len(link_line), len(truncated_note))
    if len(kept[-1]) > limit:
        cut = kept[-1].rfind("\n", 0, limit)
        kept[-1] = kept[-1][:cut if cut > 0 else limit].rstrip()
        truncated = True
    kept[-1] = kept[-1] + (truncated_note if truncated else link_line)
    return kept


def build_cache_payload(markdown: str, categories: list, generated_at: str) -> str:
    return json.dumps({
        "markdown": markdown,
        "generated_at": generated_at,
        "channel_count": sum(len(c.channels) for c in categories),
        "category_count": len(categories),
    })


TOPIC_PROMPT_CAP = 300
SUMMARY_CHAR_CAP = 200

SUMMARY_SYSTEM_PROMPT = (
    "You write one-line descriptions of Discord channels for a server guide. "
    "Reply with a strict JSON object only — no prose, no code fences."
)


def build_summary_prompt(guild_name: str, categories: list) -> str:
    lines = [f"Server: {guild_name}", "", "Channels (id | name | topic):"]
    for cat in categories:
        for ch in cat.channels:
            lines.append(f"{ch.id} | #{ch.name} | {ch.topic[:TOPIC_PROMPT_CAP]}")
    lines += [
        "",
        "Return a JSON object mapping each channel id (as a string) to a single-sentence "
        "description of at most 120 characters. If the topic is empty, infer a likely "
        "purpose from the channel name.",
    ]
    return "\n".join(lines)


def parse_summary_response(text: str) -> dict:
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").strip()
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:].strip()
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("summary response is not a JSON object")
    return {str(k): str(v).strip() for k, v in data.items() if str(v).strip()}


async def summarize_channels(guild_name: str, categories: list, llm, model=None) -> bool:
    """Fill ``summary`` on every channel; fall back to raw topics on failure.

    Never raises — guide generation must always succeed.
    """
    summaries = {}
    if llm is not None:
        try:
            # Scale the output budget with guild size: a fixed cap truncates
            # the JSON mid-object on large guilds, discarding every summary.
            n_channels = sum(len(cat.channels) for cat in categories)
            raw = await llm.chat_simple(
                SUMMARY_SYSTEM_PROMPT,
                build_summary_prompt(guild_name, categories),
                model=model,
                max_tokens=min(16000, 1000 + 40 * n_channels),
                temperature=0.3,
            )
            summaries = parse_summary_response(raw)
        except Exception:
            log.exception("Channel-guide LLM summarization failed; using raw topics")
            summaries = {}
    for cat in categories:
        for ch in cat.channels:
            s = summaries.get(str(ch.id), "")
            ch.summary = (s or ch.topic)[:SUMMARY_CHAR_CAP]
    return bool(summaries)


_KIND_LABELS = {"text": "Text", "news": "Announcement", "forum": "Forum"}


def _channel_details_html(ch: GuideChannel) -> str:
    topic_html = escape_html(ch.topic) if ch.topic else "<em>No topic set</em>"
    kind_label = _KIND_LABELS.get(ch.kind, ch.kind.title())
    return (f"<div class='item-long'>{topic_html}</div>"
            f"<div class='badges'><span class='badge'>{escape_html(kind_label)}</span></div>")


def build_html(guild_name: str, categories: list, generated_at: str) -> str:
    guild_name = _strip_surrogates(guild_name)
    doc_cats = [
        DocCategory(name=cat.name, items=[
            DocItem(
                id=str(ch.id),
                title=f"#{ch.name}",
                brief=ch.summary or ch.topic[:SUMMARY_CHAR_CAP] or "—",
                details_html=_channel_details_html(ch),
            )
            for ch in cat.channels
        ])
        for cat in categories
    ]
    return render_interactive_page(
        title=f"{guild_name} — Channel Guide",
        categories=doc_cats,
        labels=("Categories", "Channels", "Full Topics"),
        header_note=f"Generated {escape_html(generated_at)}",
        search_placeholder="Search channels...",
    )


def write_html(html: str, guild_id: int, output_dir: str = "Docs/generated") -> Path:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"channel-guide-{guild_id}.html"
    path.write_text(html, encoding="utf-8")
    log.info("Wrote channel guide HTML: %s", path)
    return path


def html_url(base_docs_url: str, guild_id: int) -> str:
    return f"{base_docs_url.rstrip('/')}/channel-guide-{guild_id}.html"


def delete_html(guild_id: int, output_dir: str = "Docs/generated") -> bool:
    """Remove a previously published guide page. Returns True if one existed."""
    path = Path(output_dir) / f"channel-guide-{guild_id}.html"
    try:
        if path.exists():
            path.unlink()
            log.info("Removed channel guide HTML: %s", path)
            return True
    except Exception:
        log.exception("Failed to remove channel guide HTML: %s", path)
    return False
