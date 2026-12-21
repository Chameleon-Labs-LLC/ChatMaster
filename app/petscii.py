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
from types import SimpleNamespace
from typing import Iterable

log = logging.getLogger(__name__)

# C64 default screen: light blue glyph on blue.
FG = (0x6C, 0x5E, 0xB5)
BG = (0x35, 0x28, 0x79)
TILE_PX = 128
MAX_ROW_TILES = 8
# An expanded tile is about 33 characters (<:petscii_a0: + a 19-digit id + >),
# so a full 8-tile row is about 265; 6 rows plus a personality line fit in
# Discord's 2,000-character message.
MAX_PICTURE_ROWS = 6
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


# The Commodore 64 text screen, and its 16 colours (the "Pepto" palette).
SCREEN_COLS = 40
SCREEN_ROWS = 25
C64_COLOURS: tuple[tuple[str, tuple[int, int, int]], ...] = (
    ("black", (0x00, 0x00, 0x00)),
    ("white", (0xFF, 0xFF, 0xFF)),
    ("red", (0x68, 0x37, 0x2B)),
    ("cyan", (0x70, 0xA4, 0xB2)),
    ("purple", (0x6F, 0x3D, 0x86)),
    ("green", (0x58, 0x8D, 0x43)),
    ("blue", (0x35, 0x28, 0x79)),
    ("yellow", (0xB8, 0xC7, 0x6F)),
    ("orange", (0x6F, 0x4F, 0x25)),
    ("brown", (0x43, 0x39, 0x00)),
    ("light red", (0x9A, 0x67, 0x59)),
    ("dark grey", (0x44, 0x44, 0x44)),
    ("grey", (0x6C, 0x6C, 0x6C)),
    ("light green", (0x9A, 0xD2, 0x84)),
    ("light blue", (0x6C, 0x5E, 0xB5)),
    ("light grey", (0x95, 0x95, 0x95)),
)
DEFAULT_FG = 14  # light blue
DEFAULT_BG = 6   # blue


# ── Using tiles in replies ────────────────────────────────────────────────

# Plain "ASCII art" is left out: it belongs in a code block, where tiles
# cannot render. "Pixel art" is left out too: it is mostly asked about
# tools. "draw" counts only as a request for a picture, never in "draw a
# conclusion" or "draw a card".
_WANTS_RE = re.compile(
    r"\b(petscii|commodore|c-?64|c-?128|vic-?20|ansi\s+art|block\s+graphics|"
    r"draw\s+(?:me|us)\s+(?:a|an|some)\b|"
    r"(?:draw|make|do)\s+(?:me\s+|us\s+)?(?:a|an|some)\s+(?:little\s+|small\s+)?"
    r"(?:picture|drawing|sketch|image|icon)s?\b)",
    re.IGNORECASE,
)


def wants_petscii(text: str) -> bool:
    """True when a message is about PETSCII, Commodore graphics or drawing."""
    return bool(_WANTS_RE.search(text or ""))


def petscii_prompt(available: Iterable[str] | None = None, *, full_screen_fits: bool = False) -> str:
    """The tile list for the system prompt: placeholders, never emoji ids.

    ``available`` limits the list to tile names the bot can actually send;
    None lists the whole catalogue. ``full_screen_fits`` says this turn's
    output budget holds an 80x50 screen (``PICTURE_OUTPUT_TOKENS``); without
    it the model is told to draw a smaller complete picture when a size will
    not fit, not a large one that is cut short.
    """
    names = set(available) if available is not None else set(CATALOGUE)
    if full_screen_fits:
        size_rule = (
            "A screen of up to 80x50 (4,000 tiles) fits in one reply: draw the "
            "full size asked for, every row. Only for a picture larger than that, "
            "if it will not fit, say so and draw the largest that does. "
        )
    else:
        size_rule = (
            "A very large picture can be longer than you are able to write in "
            "one reply: if the size asked for will not fit, say so and draw the "
            "largest that does, complete. "
        )
    lines = [
        "PETSCII TILES: you can draw with Commodore 64 PETSCII graphic tiles. "
        "Draw only when the user asks for a picture or asks you to change one "
        "you drew; a question about PETSCII or Commodore computers gets an "
        "ordinary answer with no picture. "
        "Write a tile as its placeholder, e.g. {p:a0}. Rules: one picture row per "
        "line; no spaces between tiles in a row; every row of a picture the same "
        "length; never put tiles inside a code block (they would not render). "
        f"SMALL PICTURES, up to {MAX_PICTURE_ROWS} rows of {MAX_ROW_TILES} tiles with no colours, are "
        "shown inline as square emoji tiles (light blue on blue). "
        "TILE PICTURES: a larger picture with no colours is posted as emoji tiles too, "
        f"right after your reply, in several messages when needed, up to a full {SCREEN_COLS}x{SCREEN_ROWS} "
        "screen. This is the default at any size. "
        "IMAGES: a picture that uses colour is rendered as one image of any size. "
        "Use colour only when the user asks for colour or for an image (for an image "
        "in the default colours, put {bg:6} on the line before it); a picture too large "
        "to post as tiles is rendered as an image as well. "
        "A picture the user asks for is by default the "
        f"Commodore 64 screen size: {SCREEN_COLS} tiles wide and {SCREEN_ROWS} rows. If the user names a size "
        "(for example 80x50: 80 tiles wide, 50 rows), use exactly that size, counting "
        "the rows: no more and no fewer. To recolour a picture you drew earlier, copy its "
        "tiles exactly and add the colours; do not redraw it. "
        + size_rule +
        "Always write the picture as tile placeholders in the reply itself, "
        "however large: the message length limit does not apply to a screen. "
        "Never put a PETSCII picture in a file or HTML, and never use a file tool for it "
        "(a request for some other file, such as an SVG or an HTML page, still uses the file tool). "
        "COLOUR: add one C64 colour digit (a single hex digit, 0-f) to a tile to colour its glyph, e.g. "
        "{p:a9:7} is yellow; a tile with no digit is light blue. Put {bg:N} on "
        "a line of its own just before the picture to set the background (default "
        "{bg:6}, blue). Colours: " + ", ".join(f"{i:x} {name}" for i, (name, _) in enumerate(C64_COLOURS)) + ". "
        "Use {p:a0} for empty background if it is listed. Tiles:",
    ]
    lines.extend(f"{t.placeholder} {t.description}" for t in CATALOGUE.values() if t.name in names)
    return "\n".join(lines)


def installed_tiles(emojis: Iterable[object]) -> dict[str, object]:
    """PETSCII tiles among a set of emoji, by name. Non-tiles are ignored."""
    out: dict[str, object] = {}
    for e in emojis or ():
        name = getattr(e, "name", None)
        if name in CATALOGUE and getattr(e, "id", None):
            out[name] = e
    return out


def usable_tiles(emojis: Iterable[object]) -> dict[str, object]:
    """Installed tiles the bot can send: available and not role-restricted.

    A tile limited to some roles, or unavailable after a server loses its
    boosts, renders as plain text; the bot's own copy is used instead.
    """
    return {
        name: e for name, e in installed_tiles(emojis).items()
        if getattr(e, "available", True) is not False and not getattr(e, "roles", None)
    }


# ``{p:a0}``, or with a C64 colour 0-f for the glyph: ``{p:a0:7}``. Emoji
# tiles have one fixed colour, so the inline path ignores the colour.
# A colour is one hex digit, or 10-15 in decimal (models often write those).
_COLOUR = r"1[0-5]|[0-9a-f]"
_PLACEHOLDER_RE = re.compile(rf"\{{p:([0-9a-f]{{2}}s?)(?::({_COLOUR}))?\}}", re.IGNORECASE)
_FENCE_RE = re.compile(r"(```.*?```|`[^`\n]*`)", re.DOTALL)
_RAW_TILE_RE = re.compile(r"<a?:(petscii_[0-9a-f]{2}s?):(\d+)>", re.IGNORECASE)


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

    def expand(segment: str) -> str:
        if "{p:" in segment.lower():
            segment = "\n".join(line_sub(line) for line in segment.split("\n"))
        return _RAW_TILE_RE.sub(lambda m: m.group(0) if m.group(2) in known_ids else "", segment)

    # Code spans and blocks are left exactly as written.
    parts = _FENCE_RE.split(text)
    return "".join(part if i % 2 else expand(part) for i, part in enumerate(parts))


def has_tile_token(text: str) -> bool:
    """True if ``text`` holds a sent tile emoji, static or animated."""
    return bool(text) and _RAW_TILE_RE.search(text) is not None


def compact_tiles(text: str) -> str:
    """Turn sent tile emoji back into ``{p:xx}`` placeholders, for storage."""
    if not text or "petscii_" not in text.lower():
        return text

    def compact(segment: str) -> str:
        return _RAW_TILE_RE.sub(lambda m: "{p:" + m.group(1).lower()[len("petscii_"):] + "}", segment)

    # Code spans and blocks are left exactly as written, as on expansion.
    parts = _FENCE_RE.split(text)
    return "".join(part if i % 2 else compact(part) for i, part in enumerate(parts))


CUT_NOTE = "(picture cut short)"


def _cut_point(line: str, limit: int) -> int:
    """Where to cut an overlong line: never inside a ``<:petscii_..:id>`` tile."""
    for m in _RAW_TILE_RE.finditer(line):
        if m.start() < limit < m.end():
            return m.start() or limit
    space = line.rfind(" ", 0, limit)
    return space + 1 if space > limit // 2 else limit


def _mostly_picture(lines: list[str]) -> bool:
    filled = [ln for ln in lines if ln.strip()]
    rows = sum(1 for ln in filled if "<:petscii_" in ln or "<a:petscii_" in ln)
    return bool(filled) and rows * 2 >= len(filled)


def split_picture(text: str, limit: int = 2000, max_messages: int | None = 3) -> list[str]:
    """Split a reply that contains tiles only at line ends.

    The ``max_messages`` cap applies only when most lines are picture rows,
    so a runaway picture stops early; a long explanation that holds a
    small picture is sent in full, as any other long reply is.
    """
    lines = text.split("\n")
    if not _mostly_picture(lines):
        max_messages = None
    chunks: list[str] = []
    current = ""
    for line in lines:
        while len(line) > limit:  # a single overlong line (not a picture row)
            if current:
                chunks.append(current)
                current = ""
            cut = _cut_point(line, limit)
            chunks.append(line[:cut])
            line = line[cut:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    if max_messages is not None and len(chunks) > max_messages:
        chunks = chunks[:max_messages]
        last = chunks[-1]
        room = limit - len(CUT_NOTE) - 1
        if len(last) > room:
            last = last[:last.rfind("\n", 0, room)] if "\n" in last[:room] else last[:room]
        chunks[-1] = f"{last}\n{CUT_NOTE}"
    return [c for c in chunks if c.strip()]


# ── Screens: pictures of any size, in colour, rendered as one image ──────

# An image side is kept within this many pixels, so a runaway picture cannot
# use unbounded memory; at one pixel per glyph dot that is 512 tiles a side.
MAX_SCREEN_PIXELS = 4096
# The largest file posted; a bigger render is scaled down first.
MAX_SCREEN_BYTES = 8 * 1024 * 1024
MAX_SCREENS_PER_REPLY = 10
# Output tokens a picture turn may use: room for a full-colour 80x50 screen,
# without handing every picture turn a model's whole output budget.
PICTURE_OUTPUT_TOKENS = 32000

_BG_RE = re.compile(rf"^\s*\{{bg:({_COLOUR})\}}\s*$", re.IGNORECASE)
_ROW_RE = re.compile(rf"^\s*(?:\{{p:[0-9a-f]{{2}}s?(?::(?:{_COLOUR}))?\}})+\s*$", re.IGNORECASE)
# A last row cut off mid-placeholder when the model ran out of output.
_CUT_ROW_RE = re.compile(
    rf"^\s*(?:\{{p:[0-9a-f]{{2}}s?(?::(?:{_COLOUR}))?\}})*\{{[pbg]{{0,2}}:?[0-9a-f:s]*$", re.IGNORECASE)


def _colour(text: str) -> int:
    """A colour index from one hex digit, or decimal 10-15."""
    return int(text, 10) if len(text) == 2 else int(text, 16)


_BLANK_BITMAP = ("." * _SIZE,) * _SIZE


@dataclass(frozen=True)
class Screen:
    """One picture to render: rows of (tile key, colour index) cells.

    ``emoji`` pictures are posted as tiles after the reply (ops #173); the
    rest are rendered as one image.
    """
    rows: tuple[tuple[tuple[str, int], ...], ...]
    background: int = DEFAULT_BG
    emoji: bool = False

    @property
    def cols(self) -> int:
        return max((len(r) for r in self.rows), default=0)

    @property
    def size_text(self) -> str:
        return f"{self.cols}x{len(self.rows)}"


# ── Emoji pictures: tiles at any size Discord can carry (ops #173) ──────

# The blank tile: trailing blanks are left off a row (the left edge, which
# sets alignment, is kept).
BLANK_TILE = "a0"
# The longest tile token: "<:petscii_a0s:" + a 20-digit id + ">".
EMOJI_TOKEN_MAX = 36
# Discord: an embed description holds 4,096 characters, a message's embeds
# 6,000 in total, and a message at most 10 embeds.
EMBED_DESCRIPTION_LIMIT = 4096
MESSAGE_EMBED_LIMIT = 6000
MAX_EMBEDS_PER_MESSAGE = 10
# The most messages one picture is posted in: a 40x25 screen takes about 7.
# A picture that needs more is rendered as an image instead.
MAX_EMOJI_PICTURE_MESSAGES = 8
# A reply that holds a tile picture keeps the whole picture in history, so a
# later recolour copies all of it (ops #173, PR 99 review): an 80x25 picture
# is about 12,000 characters of placeholders. This only caps a runaway reply;
# an accepted picture is already bounded by MAX_EMOJI_PICTURE_MESSAGES.
PICTURE_HISTORY_CHARS = 48000
# History room for a whole reply: every picture it holds, plus its text.
PICTURE_HISTORY_LIMIT = PICTURE_HISTORY_CHARS * MAX_SCREENS_PER_REPLY + 8000


def _trimmed(keys: list[str]) -> list[str]:
    """A row's tile keys without its trailing blanks (one blank stays for an
    empty row, so the picture keeps its height)."""
    end = len(keys)
    while end > 1 and keys[end - 1] == BLANK_TILE:
        end -= 1
    return keys[:end]


def pack_rows(rows: list[str]) -> list[list[str]] | None:
    """Rows of tiles packed, whole, into messages of embed descriptions.

    Returns one list of descriptions per message, or None when a single row
    is longer than an embed description can hold.
    """
    messages: list[list[str]] = []
    embeds: list[str] = []
    desc = ""
    total = 0  # embed characters in the message being filled
    for row in rows:
        if len(row) > EMBED_DESCRIPTION_LIMIT:
            return None
        if desc and len(desc) + 1 + len(row) <= EMBED_DESCRIPTION_LIMIT \
                and total + 1 + len(row) <= MESSAGE_EMBED_LIMIT:
            desc += "\n" + row
            total += 1 + len(row)
            continue
        if desc:
            embeds.append(desc)
        if embeds and (total + len(row) > MESSAGE_EMBED_LIMIT
                       or len(embeds) >= MAX_EMBEDS_PER_MESSAGE):
            messages.append(embeds)
            embeds, total = [], 0
        desc = row
        total += len(row)
    if desc:
        embeds.append(desc)
    if embeds:
        messages.append(embeds)
    return messages


def _fits_as_emoji(rows: list[list[tuple[str, int | None]]]) -> bool:
    """Whether a picture can be posted as tiles, counting every tile at its
    longest token."""
    # The history keeps every tile, trailing blanks included, so a later
    # recolour copies the whole picture: one that would not fit the history
    # allowance is rendered as an image instead (PR 99 review).
    if sum(len(row) * _PLACEHOLDER_MAX + 1 for row in rows) >= PICTURE_HISTORY_CHARS:
        return False
    estimate = ["x" * (EMOJI_TOKEN_MAX * len(_trimmed([k for k, _ in row]))) for row in rows]
    packed = pack_rows(estimate)
    return packed is not None and len(packed) <= MAX_EMOJI_PICTURE_MESSAGES


# The longest placeholder a plain tile picture holds: "{p:a0s}".
_PLACEHOLDER_MAX = 7


def _picture_kind(rows: list[list[tuple[str, int | None]]], background: int | None) -> str:
    """How a picture block is shown: "inline" (a small plain picture, left
    in the reply), "emoji" (larger and plain, posted as tiles after the
    reply) or "image" (any colour, or too large for tiles: one image)."""
    if background is not None or any(c is not None for row in rows for _, c in row):
        return "image"
    if len(rows) <= MAX_PICTURE_ROWS and all(len(row) <= MAX_ROW_TILES for row in rows):
        return "inline"
    return "emoji" if _fits_as_emoji(rows) else "image"


def _is_screen(rows: list[list[tuple[str, int | None]]], background: int | None) -> bool:
    """A picture block is taken out of the reply text: it is larger than a
    small inline picture, or it uses colour."""
    return _picture_kind(rows, background) != "inline"


def emoji_picture_messages(screen: Screen, guild_tiles: dict, app_tiles: dict) -> list[list[str]] | None:
    """An emoji picture as messages of embed descriptions, one row per line.

    Each tile is the server's own first, else the bot's. None when a tile
    cannot be sent or the picture does not fit: the caller renders it as an
    image instead.
    """
    guild_tiles = guild_tiles or {}
    app_tiles = app_tiles or {}
    rows: list[str] = []
    for row in screen.rows:
        tokens = []
        for key in _trimmed([k for k, _ in row]):
            emoji = guild_tiles.get("petscii_" + key) or app_tiles.get("petscii_" + key)
            if emoji is None:
                return None
            tokens.append(_token(emoji))
        rows.append("".join(tokens))
    packed = pack_rows(rows)
    if packed is None or len(packed) > MAX_EMOJI_PICTURE_MESSAGES:
        return None
    return packed


CAPTION_PREFIX = "🖼️ PETSCII picture, "
_FENCE_LINE_RE = re.compile(r"^\s*(```|~~~)")


def screen_caption(screen: Screen) -> str:
    where = "tiles below" if screen.emoji else "image below"
    return f"{CAPTION_PREFIX}{screen.size_text} ({where})"


def mentions_picture(text: str) -> bool:
    """True when ``text`` holds a screen caption or tile placeholders: an
    earlier turn drew a picture, so a follow-up may ask to change it."""
    return bool(text) and (CAPTION_PREFIX in text or "{p:" in text.lower())


def extract_screens(text: str, *, keep_emoji: bool = False) -> tuple[str, list[Screen]]:
    """Take the screens out of a reply.

    A screen is a run of whole lines that hold only tile placeholders
    (optionally after a ``{bg:N}`` line) and is larger than a small inline
    picture or uses colour. Each is replaced by a one-line caption and
    returned for posting: a plain picture that fits as tiles is an emoji
    picture (ops #173), the rest are rendered as images. Everything else
    stays exactly as written: small plain pictures, a line that mixes tiles
    with words or inline code, and every line inside a fenced code block,
    including a fence left unclosed. At most ``MAX_SCREENS_PER_REPLY`` are
    taken.

    ``keep_emoji`` leaves emoji pictures in the text as written (still
    returned), for the history: a later "make it colour" then has the
    picture to recolour. Images are always captioned.
    """
    if not text or "{p:" not in text.lower():
        return text, []
    screens: list[Screen] = []
    out: list[str] = []
    lines = text.split("\n")
    in_fence = False
    i = 0
    while i < len(lines):
        fence = _FENCE_LINE_RE.match(lines[i])
        # ```x``` on one line opens and closes: only an odd count toggles.
        if fence and lines[i].count(fence.group(1)) % 2:
            in_fence = not in_fence
        if in_fence or fence:
            out.append(lines[i])
            i += 1
            continue
        start = i
        background: int | None = None
        m = _BG_RE.match(lines[i])
        if m and i + 1 < len(lines) and _ROW_RE.match(lines[i + 1]):
            background = _colour(m.group(1))
            i += 1
        rows: list[list[tuple[str, int | None]]] = []
        while i < len(lines) and _ROW_RE.match(lines[i]):
            rows.append([
                (pm.group(1).lower(), _colour(pm.group(2)) if pm.group(2) else None)
                for pm in _PLACEHOLDER_RE.finditer(lines[i])
            ])
            i += 1
        if not rows:
            out.append(lines[i])
            i += 1
        elif len(screens) < MAX_SCREENS_PER_REPLY and (kind := _picture_kind(rows, background)) != "inline":
            screen = Screen(
                rows=tuple(
                    tuple((key, DEFAULT_FG if colour is None else colour) for key, colour in row)
                    for row in rows
                ),
                background=DEFAULT_BG if background is None else background,
                emoji=kind == "emoji",
            )
            screens.append(screen)
            if keep_emoji and screen.emoji:
                out.extend(lines[start:i])
            else:
                out.append(screen_caption(screen))
            # The model ran out of output mid-row: the partial row would
            # only show as stray tiles or raw text.
            if i == len(lines) - 1 and _CUT_ROW_RE.match(lines[i]) and "{" in lines[i]:
                out.append(CUT_NOTE)
                i += 1
        else:
            out.extend(lines[start:i])
    return "\n".join(out), screens


def screen_scale(screen: Screen) -> int:
    """Pixels per glyph dot: about 1280 pixels wide for a 40-column screen,
    smaller for bigger screens, never below 1. 0 when even 1 does not fit."""
    side = max(screen.cols, len(screen.rows)) * _SIZE
    if screen.cols == 0 or side > MAX_SCREEN_PIXELS:
        return 0
    return max(1, min(8, 1280 // (screen.cols * _SIZE), MAX_SCREEN_PIXELS // side))


def screen_png(screen: Screen, scale: int | None = None) -> bytes:
    """The screen as a PNG. CPU-bound: call it off the event loop.

    Unknown tiles and short rows are drawn as background. Raises ValueError
    for an empty screen, or one over ``MAX_SCREEN_PIXELS`` a side at this
    scale."""
    scale = screen_scale(screen) if scale is None else scale
    cols = screen.cols
    if scale < 1 or max(cols, len(screen.rows)) * _SIZE * scale > MAX_SCREEN_PIXELS:
        raise ValueError("screen empty or too large to render")
    colours = [bytes(rgb) for _, rgb in C64_COLOURS]
    bg = colours[screen.background % len(colours)]
    blank_row = bg * (cols * _SIZE * scale)
    out: list[bytes] = []
    for row in screen.rows:
        cells = []
        for key, colour in row:
            tile = CATALOGUE.get("petscii_" + key)
            cells.append((tile.bitmap if tile else _BLANK_BITMAP, colours[colour % len(colours)]))
        pad = bg * ((cols - len(cells)) * _SIZE * scale)
        for y in range(_SIZE):
            if not cells:
                line = blank_row
            else:
                line = b"".join(
                    b"".join((fg if ch == "#" else bg) * scale for ch in bitmap[y])
                    for bitmap, fg in cells
                ) + pad
            out.extend([line] * scale)
    return _png(cols * _SIZE * scale, len(screen.rows) * _SIZE * scale, out)


def screen_file_bytes(screen: Screen) -> bytes:
    """The screen as a PNG no larger than ``MAX_SCREEN_BYTES``: rendered at
    the usual scale, then smaller until it fits. Raises ValueError when it
    cannot fit. CPU-bound: call it off the event loop."""
    scale = screen_scale(screen)
    while scale >= 1:
        data = screen_png(screen, scale)
        if len(data) <= MAX_SCREEN_BYTES:
            return data
        scale //= 2
    raise ValueError("screen too large to post")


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


def can_create_emoji(guild) -> bool:
    """Whether the bot may create emoji in this server."""
    perms = getattr(getattr(guild, "me", None), "guild_permissions", None)
    return bool(perms and (getattr(perms, "create_expressions", False)
                           or getattr(perms, "manage_expressions", False)))


PERMISSION_HELP = (
    "I need the **Create Expressions** permission in this server to add emoji. "
    "Grant it to my role in Server Settings → Roles, then run the command again."
)


def guild_plan(guild, spec: SpecResult) -> InstallPlan:
    """Plan an install against the server as it is right now."""
    emojis = list(getattr(guild, "emojis", None) or [])
    static_in_use = sum(1 for e in emojis if not getattr(e, "animated", False))
    installed = set(installed_tiles(emojis))
    return plan_install(spec, installed, int(getattr(guild, "emoji_limit", 50) or 50), static_in_use)


_INSTALL_LOCKS: dict[int, asyncio.Lock] = {}


async def install_into_guild(guild, tiles: list[Tile], *, reason: str,
                             pause: float = UPLOAD_PAUSE_SECONDS) -> str:
    """One install per server at a time (see ``_install_locked``)."""
    lock = _INSTALL_LOCKS.setdefault(getattr(guild, "id", 0), asyncio.Lock())
    async with lock:
        return await _install_locked(guild, tiles, reason=reason, pause=pause)


async def _fresh_emojis(guild) -> list:
    """The server's emoji from Discord now; the cache can lag a creation."""
    fetch = getattr(guild, "fetch_emojis", None)
    if fetch is not None:
        try:
            return list(await fetch())
        except Exception:
            log.warning("PETSCII: could not fetch emoji for guild %s; using the cache, which can "
                        "miss a just-created tile and so add a duplicate name",
                        getattr(guild, "id", "?"))
    return list(getattr(guild, "emojis", None) or [])


MAX_EMOJI_REACHED = 30008  # Discord error code: "Maximum number of emojis reached"


def _stops_install(exc: BaseException) -> bool:
    """True for an error every remaining upload would hit too."""
    if discord is None:  # pragma: no cover
        return False
    if isinstance(exc, discord.Forbidden):
        return True
    return isinstance(exc, discord.HTTPException) and getattr(exc, "code", None) == MAX_EMOJI_REACHED


async def _install_locked(guild, tiles: list[Tile], *, reason: str, pause: float) -> str:
    """Create the tiles the server still lacks and has room for; report it.

    Re-checks permission and free slots first, because both can change
    between the preview and the button press. Never edits or deletes any
    existing emoji.
    """
    if not can_create_emoji(guild):
        return PERMISSION_HELP
    emojis = await _fresh_emojis(guild)
    plan = guild_plan(SimpleNamespace(emojis=emojis, emoji_limit=getattr(guild, "emoji_limit", 50)),
                      SpecResult(tiles=list(tiles)))
    created: list[str] = []
    failed: list[str] = []
    for i, tile in enumerate(plan.create):
        if i and pause:
            await asyncio.sleep(pause)
        try:
            await guild.create_custom_emoji(name=tile.name, image=tile_png(tile), reason=reason)
        except Exception as exc:
            failed.append(tile.name)
            log.error("PETSCII: could not create %s in guild %s: %s",
                      tile.name, getattr(guild, "id", "?"), type(exc).__name__)
            if _stops_install(exc):
                break  # permission removed, or the server filled up: the rest would fail too
            continue
        created.append(tile.name)
    lines = [f"Created {len(created)} PETSCII emoji."]
    if created:
        lines.append(_names([CATALOGUE[n] for n in created]))
    already = [tok for tok, why in plan.skipped if why == "already installed"]
    if already:
        lines.append(f"Already installed: {len(already)}.")
    if plan.over_limit:
        lines.append(f"Not created, no free slots: {_names(plan.over_limit)}")
    if failed:
        lines.append(f"Failed: {', '.join(f'`{n}`' for n in failed)}. Run the command again to retry.")
    not_tried = [t.name for t in plan.create if t.name not in created and t.name not in failed]
    if not_tried:
        lines.append(f"Stopped before: {len(not_tried)} more.")
    return "\n".join(lines)


def list_text(guild, app_tile_count: int) -> str:
    """What ``/bbs_admin petscii_list`` shows."""
    have = installed_tiles(getattr(guild, "emojis", None) or [])
    tiles = sorted((CATALOGUE[n] for n in have), key=lambda t: (t.code, t.shifted))
    lines = [f"This server has {len(tiles)} of {len(CATALOGUE)} PETSCII tiles as emoji."]
    if tiles:
        lines.append(_names(tiles, cap=70))
    else:
        lines.append("Add some with `/bbs_admin petscii_install`.")
    if app_tile_count:
        lines.append(f"I also have my own set of {app_tile_count} tiles, which I use for drawing "
                     "in any server; members can only use the ones installed here.")
    else:
        lines.append("My own tile set is not loaded right now, so I draw only with the tiles installed here.")
    return "\n".join(lines)


try:  # The view needs discord.py; the pure helpers above do not.
    import discord
except ImportError:  # pragma: no cover
    discord = None

if discord is not None:

    class InstallView(discord.ui.View):
        """Install / Cancel under a preview; only the requester can press."""

        def __init__(self, requester_id: int, tiles: list[Tile], *, timeout: float = 300,
                     authorize=None):
            super().__init__(timeout=timeout)
            self.requester_id = requester_id
            # Re-checked at press time: the requester may have lost admin
            # rights since the preview.
            self.authorize = authorize
            self.tiles = list(tiles)
            self.pause = UPLOAD_PAUSE_SECONDS
            # Set by the caller after sending, so a timeout can disable the
            # buttons instead of leaving ones that fail when pressed.
            self.message = None

        async def on_timeout(self) -> None:
            self._disable()
            if self.message is None:
                return
            try:
                await self.message.edit(
                    content="This preview expired. Nothing was created. Run the command again to install.",
                    view=None, attachments=[])
            except Exception:
                log.warning("PETSCII: could not mark an expired install preview", exc_info=True)

        async def _refuse_others(self, interaction) -> bool:
            if interaction.user.id == self.requester_id:
                return False
            await interaction.response.send_message(
                "Only the admin who asked for this preview can use these buttons.", ephemeral=True
            )
            return True

        def _disable(self) -> None:
            for child in self.children:
                child.disabled = True

        @discord.ui.button(label="Install", style=discord.ButtonStyle.success)
        async def install(self, interaction, button):
            if await self._refuse_others(interaction):
                return
            if self.authorize is not None and not self.authorize(interaction):
                await interaction.response.send_message(
                    "You no longer have permission to add emoji here.", ephemeral=True)
                return
            self._disable()
            self.stop()
            await interaction.response.edit_message(
                content=f"Installing {len(self.tiles)} PETSCII emoji…", view=self
            )
            name = getattr(interaction.user, "display_name", None) or getattr(interaction.user, "name", "an admin")
            report = await install_into_guild(
                interaction.guild, self.tiles,
                reason=f"PETSCII tiles requested by {name}"[:512], pause=self.pause,
            )
            try:
                await interaction.edit_original_response(content=report, view=None, attachments=[])
            except Exception:
                # The interaction token lasts 15 minutes; a long install
                # reports in the channel instead.
                channel = getattr(interaction, "channel", None)
                try:
                    if channel is None:
                        raise RuntimeError("no channel")
                    await channel.send(report[:2000])
                except Exception:
                    log.error("PETSCII: install report could not be delivered: %s",
                              report.replace("\n", " | ")[:500], exc_info=True)

        @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
        async def cancel(self, interaction, button):
            if await self._refuse_others(interaction):
                return
            self._disable()
            self.stop()
            await interaction.response.edit_message(content="Cancelled. Nothing was created.",
                                                    view=None, attachments=[])
