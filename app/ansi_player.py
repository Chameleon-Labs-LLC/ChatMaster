"""ANSI art animation for Discord, played by editing one message (ops #198).

An ``.ans`` file (CP437 text with ANSI escape sequences, optionally with a
SAUCE record) is run through a small screen emulator. Each clear-screen or
cursor-home sequence starts a new frame. Every frame is rendered as a
Discord ``ansi`` code block, using only the codes Discord shows: reset,
bold, underline, text colours 30-37 and background colours 40-47.

``analyze`` returns the frames and a pre-flight report of what can't be
shown as drawn (mobile wrapping, colours that were down-converted, ignored
escape sequences) and what blocks playback (a frame over Discord's message
length, too many frames).
"""
from __future__ import annotations

import math
import re
import struct
from dataclasses import dataclass, field

# Discord's message limit, and the fence around each frame.
DISCORD_MESSAGE_LIMIT = 2000
_FENCE_OPEN = "```ansi\n"
_FENCE_CLOSE = "\n```"
# Lines wider than this wrap on most phones.
MOBILE_WIDTH = 55
# Playback is edit-based: Discord allows about one edit a second per message.
MIN_INTERVAL_SECONDS = 1.0
# The longest pause between frames, so one playback can't hold a channel
# for hours (300 frames at 10 s is 50 minutes).
MAX_INTERVAL_SECONDS = 10.0
MAX_FRAMES = 300
MAX_FILE_BYTES = 512 * 1024
DEFAULT_WIDTH = 80
# The screen is capped before anything is drawn, whatever SAUCE or cursor
# codes ask for, so a small hostile file can't make it allocate much.
MAX_WIDTH = 160
MAX_HEIGHT = 200
# A CSI parameter longer than this is read as this many nines, and escape
# text quoted in the report is cut to this length.
_MAX_PARAM_DIGITS = 6
_MAX_QUOTED = 16
# A frame that can't fit in a message is kept only as this marker, so
# hundreds of oversized frames don't stay in memory.

# CP437 glyphs for the control range, so art drawn with them keeps them.
# ESC, CR, LF, TAB, BS and SUB (end of file) stay controls.
_CP437_LOW = "\u0000☺☻♥♦♣♠•◘○◙♂♀♪♫☼►◄↕‼¶§▬↨↑↓→←∟↔▲▼"
_CONTROLS = {0x08, 0x09, 0x0A, 0x0D, 0x1A, 0x1B}


def decode_cp437(data: bytes) -> str:
    """CP437 bytes as Unicode, with the glyphs for 0x01-0x1F and 0x7F."""
    out = []
    for b in data:
        if b < 0x20 and b not in _CONTROLS:
            out.append(_CP437_LOW[b] if b else " ")
        elif b == 0x7F:
            out.append("⌂")
        else:
            out.append(bytes([b]).decode("cp437"))
    return "".join(out)


def strip_sauce(data: bytes) -> tuple[bytes, int | None]:
    """The art without its SAUCE record and comments, and the width SAUCE
    gives for character art (None when there is none)."""
    width = None
    if len(data) >= 128 and data[-128:-121] == b"SAUCE00":
        record = data[-128:]
        data_type = record[94]
        tinfo1 = struct.unpack("<H", record[96:98])[0]
        comments = record[104]
        if data_type == 1 and tinfo1:
            width = tinfo1
        data = data[:-128]
        block = 5 + 64 * comments
        if comments and len(data) >= block and data[-block:-block + 5] == b"COMNT":
            data = data[:-block]
    eof = data.find(b"\x1a")
    if eof != -1:
        data = data[:eof]
    return data, width


@dataclass
class _Cell:
    ch: str = " "
    fg: int = 37
    bg: int = 0  # _NO_BG
    bold: bool = False
    underline: bool = False


@dataclass
class Report:
    frames: list[str] = field(default_factory=list)
    width: int = DEFAULT_WIDTH
    widest_line: int = 0
    warnings: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    # Frames found, which is more than ``frames`` holds once one is too long.
    frame_count: int = 0

    @property
    def animated(self) -> bool:
        return len(self.frames) > 1


# A CSI sequence, or the start of a string control (OSC such as a window
# title, DCS, APC, PM, SOS), which runs to its ST or BEL terminator however
# long it is, as on a terminal. BEL is decoded to its CP437 glyph. An
# unterminated string control is left to show as a bare ESC.
# CSI follows the full ECMA-48 grammar (parameter bytes, intermediate
# bytes, a final byte), so an unsupported sequence is skipped whole rather
# than drawn. Other two-byte escapes (such as ESC 7 and ESC 8, save and
# restore the cursor) are matched too.
_ESC_RE = re.compile(
    r"\x1b\[(?P<raw>[0-?]*)(?P<inter>[ -/]*)(?P<cmd>[@-~])"
    r"|(?P<string>\x1b[\]P_^X])"
    r"|\x1b(?P<short>[0-Z\\`-~])"
)
_ST, _BEL = "\x1b\\", "\u2022"
# No background colour set. Discord draws an explicit 40 as a colour of its
# own, so it can't stand for "none".
_NO_BG = 0


class _StringEnds:
    """Where string controls end. The next ST and BEL positions are found
    once and reused while they lie ahead, so a flood of string controls
    costs one pass over the text, not one per control."""

    def __init__(self, text: str):
        self.text = text
        self.st = self.bel = None

    def _next(self, cached, needle: str, start: int):
        if cached is None or (cached != -1 and cached < start):
            return self.text.find(needle, start)
        return cached

    def after(self, start: int) -> int:
        """The position just past the terminator from ``start``, or -1."""
        self.st = self._next(self.st, _ST, start)
        self.bel = self._next(self.bel, _BEL, start)
        found = [p + 2 for p in (self.st,) if p >= 0] + [p + 1 for p in (self.bel,) if p >= 0]
        return min(found) if found else -1


def _drawn(c: "_Cell") -> bool:
    """Whether a cell shows anything: a glyph, a background or an underline."""
    return c.ch != " " or c.bg != _NO_BG or c.underline


class _Screen:
    def __init__(self, width: int):
        self.width = width
        self.rows: list[list[_Cell]] = []
        self.x = self.y = 0
        self.saved = (0, 0)
        self.fg, self.bg, self.bold, self.underline = 37, _NO_BG, False, False
        self.down_converted: set[str] = set()
        self.ignored: set[str] = set()
        # Whether anything changed since the last frame was taken.
        self.dirty = False
        # Whether anything was drawn below the last row kept.
        self.clipped = False

    def _row(self, y: int) -> list[_Cell]:
        while len(self.rows) <= y:
            self.rows.append([])
        return self.rows[y]

    def put(self, ch: str) -> None:
        if self.x >= self.width:
            self.x = 0
            self.y += 1
        if self.y >= MAX_HEIGHT:
            self.clipped = True
            return
        row = self._row(self.y)
        while len(row) <= self.x:
            row.append(_Cell())
        row[self.x] = _Cell(ch, self.fg, self.bg, self.bold, self.underline)
        self.x += 1
        self.dirty = True

    def clear(self) -> None:
        self.rows = []
        self.x = self.y = 0
        self.dirty = False

    def sgr(self, params: list[int], colon: set[int] = frozenset()) -> None:
        if not params:
            params = [0]
        i = 0
        while i < len(params):
            p = params[i]
            if p == 0:
                self.fg, self.bg, self.bold, self.underline = 37, _NO_BG, False, False
            elif p == 1:
                self.bold = True
            elif p == 4:
                self.underline = True
            elif p in (22,):
                self.bold = False
            elif p == 24:
                self.underline = False
            elif 30 <= p <= 37:
                self.fg = p
            elif 40 <= p <= 47:
                self.bg = p
            elif p == 39:
                self.fg = 37
            elif p == 49:
                self.bg = _NO_BG
            elif 90 <= p <= 97:
                self.fg, self.bold = p - 60, True
                self.down_converted.add("bright text colours (shown bold)")
            elif 100 <= p <= 107:
                self.bg = p - 60
                self.down_converted.add("bright backgrounds (shown in the normal colour)")
            elif p == 5 or p == 6:
                self.down_converted.add("blinking (shown without blinking)")
            elif p in (38, 48):
                if i not in colon:
                    kind = params[i + 1] if i + 1 < len(params) else None
                    i += 2 if kind == 5 else 4 if kind == 2 else 0
                if p == 38:
                    self.fg = 37
                else:
                    self.bg = _NO_BG
                self.down_converted.add("256-colour or true colour (shown in the default colour)")
            else:
                self.ignored.add(f"SGR {p}")
            i += 1

    def erase_line(self, mode: int) -> None:
        """ESC[K: 0 erases from the cursor to the end of the line, 1 from
        the start of the line to the cursor, 2 the whole line."""
        row = self._row(self.y)
        self.dirty = True
        if mode == 2:
            row.clear()
        elif mode == 1:
            for i in range(min(self.x + 1, len(row))):
                row[i] = _Cell()
        else:
            del row[self.x:]

    def feed(self, text: str, frames: "_Frames") -> None:
        pos = 0
        ends = _StringEnds(text)
        while (m := _ESC_RE.search(text, pos)) is not None:
            self._plain(text[pos:m.start()])
            raw, cmd = m.group("raw"), m.group("cmd")
            if m.group("short") is not None:
                pos = m.end()
                short = m.group("short")
                if short == "7":
                    self.saved = (self.x, self.y)
                elif short == "8":
                    self.x, self.y = self.saved
                else:
                    self.ignored.add(f"ESC {short}")
                continue
            if m.group("string") is not None:
                end = ends.after(m.end())
                if end < 0:
                    # Unterminated: only the ESC is set aside.
                    self._plain(text[m.start()])
                    pos = m.start() + 1
                else:
                    self.ignored.add("window-title and other string codes")
                    pos = end
                continue
            pos = m.end()
            quoted = raw[:_MAX_QUOTED] + ("…" if len(raw) > _MAX_QUOTED else "")
            if m.group("inter") or (raw and raw[0] in "<=>") or (":" in raw and cmd != "m"):
                # Private or intermediate forms change nothing we can draw.
                self.ignored.add(f"ESC[{quoted}{m.group('inter')[:_MAX_QUOTED]}{cmd}")
                continue
            # A colon group (such as 38:5:200) is one parameter: its first number.
            groups = raw.replace("?", "").split(";") if raw else []
            nums = [_param(g.split(":")[0]) for g in groups]
            colon = {i for i, g in enumerate(groups) if ":" in g}
            n = nums[0] if nums and nums[0] else 1
            if cmd == "m":
                self.sgr(nums, colon)
            elif cmd in ("H", "f"):
                row = (nums[0] if nums and nums[0] else 1) - 1
                col = (nums[1] if len(nums) > 1 and nums[1] else 1) - 1
                if row == 0 and col == 0 and self.rows and self.dirty:
                    frames.add(self)
                self.y, self.x = min(row, MAX_HEIGHT - 1), min(col, self.width - 1)
            elif cmd == "J":
                if (nums[0] if nums else 0) == 2:
                    # A clear right after a cursor-home (nothing drawn in
                    # between) doesn't take the same frame twice.
                    if self.rows and self.dirty:
                        frames.add(self)
                    self.clear()
                else:
                    self.ignored.add(f"ESC[{quoted}J")
            elif cmd == "A":
                self.y = max(0, self.y - n)
            elif cmd == "B":
                self.y = min(MAX_HEIGHT - 1, self.y + n)
            elif cmd == "C":
                self.x = min(self.width - 1, self.x + n)
            elif cmd == "D":
                self.x = max(0, self.x - n)
            elif cmd == "K":
                if self.y < MAX_HEIGHT:
                    self.erase_line(nums[0] if nums else 0)
            elif cmd == "s":
                self.saved = (self.x, self.y)
            elif cmd == "u":
                self.x, self.y = self.saved
            elif cmd in ("h", "l"):
                pass  # modes such as cursor visibility do not change the art
            else:
                self.ignored.add(f"ESC[{quoted}{cmd}")
        self._plain(text[pos:])

    def _plain(self, text: str) -> None:
        for ch in text:
            if ch == "\n":
                self.y = min(self.y + 1, MAX_HEIGHT)
                self.x = 0
            elif ch == "\r":
                self.x = 0
            elif ch == "\t":
                self.x = min(self.width - 1, (self.x // 8 + 1) * 8)
            elif ch == "\b":
                self.x = max(0, self.x - 1)
            elif ch == "\x1b":
                self.ignored.add("a bare ESC")
            else:
                self.put(ch)


def render(rows: list[list[_Cell]]) -> str:
    """One frame as the text of a Discord ``ansi`` code block (no fence)."""
    lines, state, last_drawn = [], None, 0
    for row in rows:
        cells = list(row)
        while cells and not _drawn(cells[-1]):
            cells.pop()
        if cells:
            last_drawn = len(lines) + 1
        out = []
        for c in cells:
            key = (c.fg, c.bg, c.bold, c.underline)
            if key != state:
                codes = ["0"]
                if c.bold:
                    codes.append("1")
                if c.underline:
                    codes.append("4")
                codes.append(str(c.fg))
                if c.bg != _NO_BG:
                    codes.append(str(c.bg))
                out.append(f"\x1b[{';'.join(codes)}m")
                state = key
            out.append(c.ch)
        lines.append("".join(out))
    # Rows below the last one with anything drawn are dropped; a row of
    # coloured background spaces counts as drawn.
    del lines[last_drawn:]
    text = "\n".join(lines) + ("\x1b[0m" if state else "")
    # Three backticks in the art would close the code block early.
    return re.sub(r"`(?=`)", "`\u200b", text)


def _param(digits: str) -> int:
    if not digits.isdigit():
        return 0
    if len(digits) > _MAX_PARAM_DIGITS:
        return 10 ** _MAX_PARAM_DIGITS - 1
    return int(digits)


class _Frames:
    """The frames found so far. Each is rendered as soon as it is found and
    only the first ``MAX_FRAMES + 1`` are kept, so memory stays bounded
    whatever the file holds."""

    def __init__(self):
        self.rendered: list[str] = []
        self.count = 0
        self.boundaries = 0
        self.widest = 0
        # The number of the first frame too long for one message, or 0.
        self.too_long = 0

    @property
    def over_limit(self) -> bool:
        return self.boundaries > MAX_FRAMES

    def add(self, screen: "_Screen") -> None:
        screen.dirty = False
        # Every frame boundary counts toward the limit, blank or not, and
        # past it nothing is scanned, so a flood of cursor-home codes stays
        # cheap. The file is refused then anyway.
        self.boundaries += 1
        if self.over_limit:
            return
        rows = screen.rows
        if not any(_drawn(c) for r in rows for c in r):
            return
        self.count += 1
        if self.too_long:
            # The file is refused already; rendering the rest would only cost time.
            return
        self.widest = max(self.widest, _visible_width(rows))
        text = render(rows)
        if len(framed(text)) > DISCORD_MESSAGE_LIMIT:
            self.too_long = self.count
            return
        self.rendered.append(text)


def framed(frame: str) -> str:
    return f"{_FENCE_OPEN}{frame}{_FENCE_CLOSE}"


def _visible_width(rows: list[list[_Cell]]) -> int:
    widest = 0
    for row in rows:
        n = len(row)
        while n and not _drawn(row[n - 1]):
            n -= 1
        widest = max(widest, n)
    return widest


def analyze(data: bytes, interval: float = MIN_INTERVAL_SECONDS) -> Report:
    """Frames and pre-flight report for an ANSI file."""
    report = Report()
    if len(data) > MAX_FILE_BYTES:
        report.blockers.append(f"The file is over {MAX_FILE_BYTES // 1024} KB.")
        return report
    art, sauce_width = strip_sauce(data)
    report.width = min(sauce_width or DEFAULT_WIDTH, MAX_WIDTH)
    screen = _Screen(report.width)
    found = _Frames()
    screen.feed(decode_cp437(art), found)
    if screen.rows and screen.dirty:
        found.add(screen)
    if not found.count and not found.over_limit:
        report.blockers.append("The file has nothing to show.")
        return report
    report.widest_line = found.widest
    report.frames = found.rendered
    report.frame_count = found.count

    if report.widest_line > MOBILE_WIDTH:
        report.warnings.append(
            f"Lines are up to {report.widest_line} columns wide, so they wrap on phones "
            f"(about {MOBILE_WIDTH} fit)."
        )
    if screen.clipped:
        report.warnings.append(f"Only the first {MAX_HEIGHT} rows are shown; the rest is cut off.")
    for what in sorted(screen.down_converted):
        report.warnings.append(f"Discord can't show {what}.")
    if screen.ignored:
        shown = ", ".join(sorted(screen.ignored)[:5])
        more = len(screen.ignored) - 5
        report.warnings.append(
            f"Some escape sequences are not supported and were skipped: {shown}"
            + (f" and {more} more." if more > 0 else ".")
        )
    if not math.isfinite(interval) or interval < MIN_INTERVAL_SECONDS:
        report.blockers.append(
            f"Discord allows about one edit a second, so frames can't change faster than every "
            f"{MIN_INTERVAL_SECONDS:g} s. Faster animation needs an image, which isn't built yet."
        )
    elif interval > MAX_INTERVAL_SECONDS:
        report.blockers.append(
            f"Frames can be at most {MAX_INTERVAL_SECONDS:g} s apart, so one playback doesn't hold "
            f"the channel for hours."
        )
    if found.over_limit:
        report.blockers.append(f"It has more than {MAX_FRAMES} frames, the limit.")
    if found.too_long:
        report.blockers.append(
            f"Frame {found.too_long} won't fit in one Discord message "
            f"({DISCORD_MESSAGE_LIMIT} characters, colour codes included). Frames after it "
            f"weren't checked."
        )
    return report


def report_text(report: Report, interval: float) -> str:
    """The pre-flight report shown to the requester."""
    frames = max(report.frame_count, len(report.frames))
    head = (
        f"**ANSI pre-flight:** {frames} frame{'s' if frames != 1 else ''}, "
        f"{report.widest_line} columns wide"
        + (f", one every {interval:g} s (about {frames * interval:.0f} s)." if frames > 1 else ".")
    )
    lines = [head]
    if report.blockers:
        lines.append("**Can't play:**")
        lines += [f"• {b}" for b in report.blockers]
    if report.warnings:
        lines.append("**Warnings:**")
        lines += [f"• {w}" for w in report.warnings]
    text = "\n".join(lines)
    # Room is left for the "Play it anyway?" line added after it.
    limit = DISCORD_MESSAGE_LIMIT - 100
    return text if len(text) <= limit else text[:limit - 1] + "…"
