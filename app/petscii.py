"""PETSCII tiles as Discord emoji (private tracker issue 163).

The Commodore 64's graphic characters, drawn here as our own 8x8 bitmaps
(not copied from any character ROM) and turned into 128x128 PNG emoji.

Pure module: no Discord calls except in ``sync_app_emoji``, which takes the
client as an argument. Everything else is unit-testable without Discord.

Names: ``petscii_xx`` for the upper case/graphics set, ``petscii_xxs`` for
the four tiles that look different in the lower case set. ``xx`` is
lower-case hex.
"""
from __future__ import annotations

import asyncio
import logging
import re
import struct
import zlib
from dataclasses import dataclass, field
from typing import Iterable

log = logging.getLogger(__name__)

# C64 default screen: light blue glyph on blue.
FG = (0x6C, 0x5E, 0xB5)
BG = (0x35, 0x28, 0x79)
TILE_PX = 128
MAX_ROW_TILES = 8
_SIZE = 8


# ── Bitmap helpers ────────────────────────────────────────────────────────

def _grid(fn) -> tuple[str, ...]:
    return tuple("".join("#" if fn(r, c) else "." for c in range(_SIZE)) for r in range(_SIZE))


def _rows(*rows: int) -> tuple[str, ...]:
    return _grid(lambda r, c: r in rows)


def _cols(*cols: int) -> tuple[str, ...]:
    return _grid(lambda r, c: c in cols)


def _union(*bitmaps: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(
        "".join("#" if any(b[r][c] == "#" for b in bitmaps) else "." for c in range(_SIZE))
        for r in range(_SIZE)
    )


_H = _rows(3, 4)          # box-drawing horizontal, centred
_V = _cols(3, 4)          # box-drawing vertical, centred
_UP = _grid(lambda r, c: r <= 4 and c in (3, 4))
_DOWN = _grid(lambda r, c: r >= 3 and c in (3, 4))
_LEFT = _grid(lambda r, c: c <= 4 and r in (3, 4))
_RIGHT = _grid(lambda r, c: c >= 3 and r in (3, 4))
_CHECKER = _grid(lambda r, c: (r + c) % 2 == 0)


def _lit(*rows: str) -> tuple[str, ...]:
    assert len(rows) == _SIZE and all(len(r) == _SIZE for r in rows)
    return tuple(rows)


# ── The catalogue ─────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Tile:
    code: int
    shifted: bool
    description: str
    bitmap: tuple[str, ...]

    @property
    def key(self) -> str:
        return f"{self.code:02x}{'s' if self.shifted else ''}"

    @property
    def name(self) -> str:
        return f"petscii_{self.key}"

    @property
    def placeholder(self) -> str:
        return "{p:" + self.key + "}"


_UNSHIFTED: dict[int, tuple[str, tuple[str, ...]]] = {
    0x60: ("horizontal line, centre", _H),
    0x61: ("spade suit", _lit("...##...", "..####..", ".######.", "########",
                              "########", "...##...", "..####..", "........")),
    0x62: ("vertical line, just left of centre", _cols(3)),
    0x63: ("horizontal line, just above centre", _rows(3)),
    0x64: ("horizontal line, upper third", _rows(2)),
    0x65: ("horizontal line, near top", _rows(1)),
    0x66: ("horizontal line, lower third", _rows(5)),
    0x67: ("vertical line, left third", _cols(2)),
    0x68: ("vertical line, right third", _cols(5)),
    0x69: ("rounded corner joining left and down", _lit(
        "........", "........", "........", "######..", "#######.",
        ".....##.", "....##..", "...##...")),
    0x6A: ("rounded corner joining up and right", _lit(
        "...##...", "...##...", "...###..", "....####", ".....###",
        "........", "........", "........")),
    0x6B: ("rounded corner joining up and left", _lit(
        "...##...", "...##...", "..###...", "####....", "###.....",
        "........", "........", "........")),
    0x6C: ("corner: left edge and bottom edge", _union(_cols(0), _rows(7))),
    0x6D: ("diagonal line, top-left to bottom-right", _grid(lambda r, c: c in (r, r + 1))),
    0x6E: ("diagonal line, bottom-left to top-right", _grid(lambda r, c: c in (7 - r, 6 - r))),
    0x6F: ("corner: left edge and top edge", _union(_cols(0), _rows(0))),
    0x70: ("corner: right edge and top edge", _union(_cols(7), _rows(0))),
    0x71: ("filled circle", _lit("........", "..####..", ".######.", ".######.",
                                 ".######.", ".######.", "..####..", "........")),
    0x72: ("horizontal line, near bottom", _rows(6)),
    0x73: ("heart suit", _lit(".##..##.", "########", "########", "########",
                              ".######.", "..####..", "...##...", "........")),
    0x74: ("vertical line, near left", _cols(1)),
    0x75: ("rounded corner joining right and down", _lit(
        "........", "........", "........", "..######", ".#######",
        ".##.....", "..##....", "...##...")),
    0x76: ("diagonal cross", _grid(lambda r, c: c in (r, 7 - r))),
    0x77: ("hollow circle", _lit("........", "..####..", ".##..##.", ".#....#.",
                                 ".#....#.", ".##..##.", "..####..", "........")),
    0x78: ("club suit", _lit("...##...", "..####..", "..####..", "##.##.##",
                             "########", "##.##.##", "...##...", "..####..")),
    0x79: ("vertical line, near right", _cols(6)),
    0x7A: ("diamond suit", _lit("...##...", "..####..", ".######.", "########",
                                ".######.", "..####..", "...##...", "........")),
    0x7B: ("box cross", _union(_H, _V)),
    0x7C: ("left half checkerboard", _grid(lambda r, c: c < 4 and (r + c) % 2 == 0)),
    0x7D: ("vertical line, centre", _V),
    0x7E: ("pi", _lit("........", "........", ".######.", "#.#..#..",
                      "..#..#..", "..#..#..", ".##..##.", "........")),
    0x7F: ("triangle filling the upper-right half", _grid(lambda r, c: c >= r)),
    0xA0: ("blank (background colour)", _rows()),
    0xA1: ("left half block", _cols(0, 1, 2, 3)),
    0xA2: ("lower half block", _rows(4, 5, 6, 7)),
    0xA3: ("top edge line", _rows(0)),
    0xA4: ("bottom edge line", _rows(7)),
    0xA5: ("left edge line", _cols(0)),
    0xA6: ("checkerboard (medium shade)", _CHECKER),
    0xA7: ("right edge line", _cols(7)),
    0xA8: ("lower half checkerboard", _grid(lambda r, c: r >= 4 and (r + c) % 2 == 0)),
    0xA9: ("triangle filling the upper-left half", _grid(lambda r, c: c <= 7 - r)),
    0xAA: ("right quarter block", _cols(6, 7)),
    0xAB: ("box tee pointing right (vertical and right)", _union(_V, _RIGHT)),
    0xAC: ("lower-right quarter square", _grid(lambda r, c: r >= 4 and c >= 4)),
    0xAD: ("box corner up and right", _union(_UP, _RIGHT)),
    0xAE: ("box corner down and left", _union(_DOWN, _LEFT)),
    0xAF: ("lower quarter block", _rows(6, 7)),
    0xB0: ("box corner down and right", _union(_DOWN, _RIGHT)),
    0xB1: ("box tee pointing up (horizontal and up)", _union(_H, _UP)),
    0xB2: ("box tee pointing down (horizontal and down)", _union(_H, _DOWN)),
    0xB3: ("box tee pointing left (vertical and left)", _union(_V, _LEFT)),
    0xB4: ("left quarter block", _cols(0, 1)),
    0xB5: ("left three-eighths block", _cols(0, 1, 2)),
    0xB6: ("right three-eighths block", _cols(5, 6, 7)),
    0xB7: ("upper quarter block", _rows(0, 1)),
    0xB8: ("upper three-eighths block", _rows(0, 1, 2)),
    0xB9: ("lower three-eighths block", _rows(5, 6, 7)),
    0xBA: ("corner: right edge and bottom edge", _union(_cols(7), _rows(7))),
    0xBB: ("lower-left quarter square", _grid(lambda r, c: r >= 4 and c < 4)),
    0xBC: ("upper-right quarter square", _grid(lambda r, c: r < 4 and c >= 4)),
    0xBD: ("box corner up and left", _union(_UP, _LEFT)),
    0xBE: ("upper-left quarter square", _grid(lambda r, c: r < 4 and c < 4)),
    0xBF: ("upper-left and lower-right quarter squares",
           _grid(lambda r, c: (r < 4) == (c < 4))),
}

# Shifted (lower case) set: only the graphics that look different there.
_SHIFTED: dict[int, tuple[str, tuple[str, ...]]] = {
    0x7E: ("inverse checkerboard", _grid(lambda r, c: (r + c) % 2 == 1)),
    0x7F: ("diagonal stripes, top-left to bottom-right", _grid(lambda r, c: (c - r) % 4 in (0, 1))),
    0xA9: ("diagonal stripes, top-right to bottom-left", _grid(lambda r, c: (c + r) % 4 in (0, 1))),
    0xBA: ("check mark", _lit("........", ".......#", "......##", ".....##.",
                              "#...##..", "##.##...", ".###....", "..#.....")),
}

CATALOGUE: dict[str, Tile] = {}
for _code, (_desc, _bmp) in _UNSHIFTED.items():
    _t = Tile(_code, False, _desc, _bmp)
    CATALOGUE[_t.name] = _t
for _code, (_desc, _bmp) in _SHIFTED.items():
    _t = Tile(_code, True, _desc, _bmp)
    CATALOGUE[_t.name] = _t
_BY_KEY: dict[str, Tile] = {t.key: t for t in CATALOGUE.values()}


def canonical(code: int, shifted: bool) -> tuple[int, bool] | None:
    """Resolve PETSCII aliases to the catalogue's code, or None if not a graphic.

    ``$C0-$DF`` repeat ``$60-$7F``; ``$E0-$FE`` repeat ``$A0-$BE``; ``$FF``
    repeats ``$7E``. In shifted mode, ``$61-$7A`` are letters.
    """
    if 0xC0 <= code <= 0xDF:
        code -= 0x60
    elif 0xE0 <= code <= 0xFE:
        code -= 0x40
    elif code == 0xFF:
        code = 0x7E
    if not (0x60 <= code <= 0x7F or 0xA0 <= code <= 0xBF):
        return None
    if shifted:
        if code in _SHIFTED:
            return code, True
        if 0x61 <= code <= 0x7A:
            return None
        return code, False  # looks the same in both sets
    return code, False


# ── Parsing install requests ──────────────────────────────────────────────

@dataclass
class SpecResult:
    tiles: list[Tile] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)


_HEX = r"(?:0x|\$)?([0-9a-f]{1,2})"
_TOKEN_RE = re.compile(rf"^{_HEX}(?:-{_HEX})?(s?)$", re.IGNORECASE)
MAX_SPEC_TOKENS = 64


def parse_codes(spec: str, mode: str = "unshifted") -> SpecResult:
    """Parse ``a0``, ``0xA0``, ``$A0``, ranges ``a0-af``, ``a9s``, or ``all``.

    Never raises. Tiles come back once each, in code order; anything that
    isn't a tile is listed in ``skipped`` with a reason.
    """
    mode = (mode or "unshifted").lower()
    if mode not in ("unshifted", "shifted", "both"):
        mode = "unshifted"
    result = SpecResult()
    chosen: dict[str, Tile] = {}
    alias_notes: list[tuple[str, str]] = []
    tokens = [t for t in re.split(r"[\s,]+", (spec or "").strip()) if t]
    if not tokens:
        result.skipped.append(("", "no codes given"))
        return result
    if len(tokens) > MAX_SPEC_TOKENS:
        result.skipped.append((f"{len(tokens) - MAX_SPEC_TOKENS} more", "too many codes in one request"))
        tokens = tokens[:MAX_SPEC_TOKENS]

    def want(code: int, token_shifted: bool) -> list[bool]:
        if token_shifted:
            return [True]
        return {"unshifted": [False], "shifted": [True], "both": [False, True]}[mode]

    for token in tokens:
        if token.lower() == "all":
            for t in CATALOGUE.values():
                if (mode == "both") or (t.shifted == (mode == "shifted")) or (
                    mode == "shifted" and not t.shifted and canonical(t.code, True) == (t.code, False)
                ):
                    chosen.setdefault(t.name, t)
            continue
        m = _TOKEN_RE.match(token)
        if not m:
            result.skipped.append((token, "not a hex code"))
            continue
        lo = int(m.group(1), 16)
        hi = int(m.group(2), 16) if m.group(2) else lo
        if lo > hi:
            lo, hi = hi, lo
        token_shifted = bool(m.group(3))
        found_any = False
        for code in range(lo, hi + 1):
            for shifted in want(code, token_shifted):
                canon = canonical(code, shifted)
                if canon is None:
                    continue
                tile = _BY_KEY[f"{canon[0]:02x}{'s' if canon[1] else ''}"]
                found_any = True
                if lo == hi and canon[0] != code:
                    alias_notes.append((token, f"same tile as {tile.key}"))
                chosen.setdefault(tile.name, tile)
        if not found_any:
            result.skipped.append((token, "not a graphic character"))
    result.tiles = sorted(chosen.values(), key=lambda t: (t.code, t.shifted))
    result.skipped.extend(alias_notes)
    return result


# ── PNG output (no Pillow) ────────────────────────────────────────────────

def _png(width: int, height: int, rows: Iterable[bytes]) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + row for row in rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def _bitmap_rows(bitmap: tuple[str, ...], scale: int) -> list[bytes]:
    fg, bg = bytes(FG), bytes(BG)
    out = []
    for line in bitmap:
        row = b"".join((fg if ch == "#" else bg) * scale for ch in line)
        out.extend([row] * scale)
    return out


def tile_png(tile: Tile) -> bytes:
    """The tile as a 128x128 opaque PNG."""
    return _png(TILE_PX, TILE_PX, _bitmap_rows(tile.bitmap, TILE_PX // _SIZE))


def contact_sheet_png(tiles: list[Tile], per_row: int = 8) -> bytes:
    """A grid of the tiles, 64x64 per cell, in the given order."""
    per_row = max(1, per_row)
    cell = 64
    tiles = tiles or [CATALOGUE["petscii_a0"]]
    cols = min(per_row, len(tiles))
    nrows = -(-len(tiles) // per_row)
    blank = bytes(BG) * cell
    rows: list[bytes] = []
    for gr in range(nrows):
        group = tiles[gr * per_row:(gr + 1) * per_row]
        rendered = [_bitmap_rows(t.bitmap, cell // _SIZE) for t in group]
        for y in range(cell):
            rows.append(b"".join(r[y] for r in rendered) + blank * (cols - len(group)))
    return _png(cols * cell, nrows * cell, rows)


# ── Using tiles in replies ────────────────────────────────────────────────

_WANTS_RE = re.compile(
    r"\b(petscii|commodore|c-?64|c-?128|vic-?20|ascii\s+art|ansi\s+art|pixel\s+art|"
    r"block\s+graphics|draw(?:ing)?\s+(?:me\s+|us\s+)?(?:a|an|some|the|my)\b)",
    re.IGNORECASE,
)


def wants_petscii(text: str) -> bool:
    """True when a message is about PETSCII, Commodore graphics or drawing."""
    return bool(_WANTS_RE.search(text or ""))


def petscii_prompt() -> str:
    """The tile list for the system prompt: placeholders, never emoji ids."""
    lines = [
        "PETSCII TILES: you can draw with Commodore 64 PETSCII graphic tiles. "
        "Write a tile as its placeholder, e.g. {p:a0}; it is shown as a square "
        "emoji tile (light blue on blue). Rules: one picture row per line; at most "
        f"{MAX_ROW_TILES} tiles per row; no spaces between tiles in a row; never put "
        "tiles inside a code block (they would not render); keep pictures small "
        "(about 8 rows). Use {p:a0} for empty background. Tiles:",
    ]
    lines.extend(f"{t.placeholder} {t.description}" for t in CATALOGUE.values())
    return "\n".join(lines)


def installed_tiles(emojis: Iterable[object]) -> dict[str, object]:
    """PETSCII tiles among a set of emoji, by name. Non-tiles are ignored."""
    out: dict[str, object] = {}
    for e in emojis or ():
        name = getattr(e, "name", None)
        if name in CATALOGUE and getattr(e, "id", None):
            out[name] = e
    return out


_PLACEHOLDER_RE = re.compile(r"\{p:([^{}\s]{1,8})\}", re.IGNORECASE)
_RAW_TILE_RE = re.compile(r"<a?:(petscii_[0-9a-f]{2}s?):(\d+)>")


def _token(emoji: object) -> str:
    prefix = "a" if getattr(emoji, "animated", False) else ""
    return f"<{prefix}:{emoji.name}:{emoji.id}>"


def expand_placeholders(text: str, guild_tiles: dict, app_tiles: dict) -> str:
    """Turn ``{p:xx}`` into emoji: the server's own tile first, else the bot's.

    Placeholders for unknown or unavailable tiles are removed, rows are cut
    to ``MAX_ROW_TILES`` tiles, and raw ``<:petscii_..:id>`` tokens whose id
    is not a real tile the bot can use are stripped.
    """
    if not text:
        return text
    guild_tiles = guild_tiles or {}
    app_tiles = app_tiles or {}
    known_ids = {str(getattr(e, "id", "")) for e in list(guild_tiles.values()) + list(app_tiles.values())}

    def line_sub(line: str) -> str:
        count = 0

        def repl(m: re.Match) -> str:
            nonlocal count
            name = "petscii_" + m.group(1).lower()
            emoji = guild_tiles.get(name) or app_tiles.get(name)
            if emoji is None or count >= MAX_ROW_TILES:
                return ""
            count += 1
            return _token(emoji)

        return _PLACEHOLDER_RE.sub(repl, line)

    if "{p:" in text or "{P:" in text:
        text = "\n".join(line_sub(line) for line in text.split("\n"))
    return _RAW_TILE_RE.sub(lambda m: m.group(0) if m.group(2) in known_ids else "", text)


CUT_NOTE = "(picture cut short)"


def split_picture(text: str, limit: int = 2000, max_messages: int = 3) -> list[str]:
    """Split a reply that contains tiles only at line ends."""
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:  # a single overlong line (not a picture row)
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    if len(chunks) > max_messages:
        chunks = chunks[:max_messages]
        last = chunks[-1]
        room = limit - len(CUT_NOTE) - 1
        if len(last) > room:
            last = last[:last.rfind("\n", 0, room)] if "\n" in last[:room] else last[:room]
        chunks[-1] = f"{last}\n{CUT_NOTE}"
    return [c for c in chunks if c.strip()]


# ── The bot's own set (application emoji) ─────────────────────────────────

UPLOAD_PAUSE_SECONDS = 1.0


async def sync_app_emoji(client, *, pause: float = UPLOAD_PAUSE_SECONDS) -> dict[str, object]:
    """Upload any missing catalogue tile as an application emoji.

    Returns name -> emoji for every tile the bot owns afterwards. Never
    raises: a failure is logged and the bot keeps running without the
    missing tiles.
    """
    try:
        existing = await client.fetch_application_emojis()
    except Exception:
        log.error("PETSCII: could not list application emoji", exc_info=True)
        return {}
    owned = installed_tiles(existing)
    missing = [t for name, t in CATALOGUE.items() if name not in owned]
    created = failed = 0
    for i, tile in enumerate(missing):
        if i and pause:
            await asyncio.sleep(pause)
        try:
            emoji = await client.create_application_emoji(name=tile.name, image=tile_png(tile))
        except Exception:
            failed += 1
            log.error("PETSCII: could not create application emoji %s", tile.name, exc_info=True)
            continue
        owned[tile.name] = emoji
        created += 1
    log.info("PETSCII: %d application tiles available (%d created, %d failed)",
             len(owned), created, failed)
    return owned


# ── Installing into a server ──────────────────────────────────────────────

@dataclass
class InstallPlan:
    create: list[Tile]
    over_limit: list[Tile]
    skipped: list[tuple[str, str]]
    free_slots: int
    limit: int


def plan_install(spec: SpecResult, installed_names: set[str], emoji_limit: int,
                 static_in_use: int) -> InstallPlan:
    """Which tiles to create: new ones, first in code order, up to free slots."""
    free = max(0, emoji_limit - static_in_use)
    skipped = list(spec.skipped)
    new: list[Tile] = []
    for t in spec.tiles:
        if t.name in installed_names:
            skipped.append((t.key, "already installed"))
        else:
            new.append(t)
    return InstallPlan(new[:free], new[free:], skipped, free, emoji_limit)


def _names(tiles: list[Tile], cap: int = 40) -> str:
    shown = ", ".join(f"`{t.name}`" for t in tiles[:cap])
    return shown + (f" and {len(tiles) - cap} more" if len(tiles) > cap else "")


def preview_text(plan: InstallPlan) -> str:
    """The install preview: what will be created, what is skipped, slots."""
    n = len(plan.create)
    lines = [
        f"Creates {n} emoji. This server has {plan.free_slots} of {plan.limit} static slots free."
    ]
    if plan.create:
        lines.append(f"Will create: {_names(plan.create)}")
    if plan.over_limit:
        lines.append(
            f"Not enough slots for {len(plan.over_limit)} more: {_names(plan.over_limit)}"
        )
    if plan.skipped:
        shown = "; ".join(f"{tok or '(empty)'}: {why}" for tok, why in plan.skipped[:20])
        more = f" (+{len(plan.skipped) - 20} more)" if len(plan.skipped) > 20 else ""
        lines.append(f"Skipped: {shown}{more}")
    if not plan.create:
        lines.append("Nothing to create.")
    else:
        lines.append("Press **Install** to create them, or **Cancel**.")
    return "\n".join(lines)
