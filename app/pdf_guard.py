"""Read PDF text in a separate, memory-capped process with a time limit.

Every PDF the bot parses goes through extract_pdf_text(). The parser runs in
a child process (app/pdf_worker.py) so that a hostile or broken file can
neither exhaust the bot's memory nor crash it:

- a file over MAX_PDF_BYTES is refused before any parsing;
- the child's memory is capped (RLIMIT_AS on Linux, a job object on
  Windows); where no cap can be set the file is refused, except on other
  platforms (macOS), where only the time limit applies;
- the child is killed after PDF_PARSE_TIMEOUT seconds;
- at most PDF_MAX_PARALLEL files are parsed at once;
- the child gets a minimal environment, so no token or API key reaches it;
- app/pdf_compat.py's pypdf fixes are installed in the child, where the
  parsing happens.

A refusal raises PdfRefused, whose ``user_reason`` is a plain sentence to
pass on to the user. extract_pdf_text() blocks: call it from a worker
thread (asyncio.to_thread), never on the event loop.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

log = logging.getLogger(__name__)

MAX_PDF_BYTES = 10 * 1024 * 1024
PDF_PARSE_TIMEOUT = 30.0
# Sized for a 2 GB host: 2 parses x 256 MB stays under half its free memory.
# A child reading every page of an ordinary 9 MB text PDF (13,000 pages,
# compressed) peaked at 124 MB of address space on Linux, the measure
# RLIMIT_AS caps.
PDF_MEMORY_LIMIT_BYTES = 256 * 1024 * 1024
PDF_MAX_PARALLEL = 2
# Text one parse may return, whatever the caller asks for.
MAX_PDF_TEXT_CHARS = 4_000_000

_WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pdf_worker.py")
_EXIT_NO_MEMORY_CAP = 70  # pdf_worker.EXIT_NO_MEMORY_CAP
_EXIT_OUT_OF_MEMORY = 71  # pdf_worker.EXIT_OUT_OF_MEMORY
_slots = threading.BoundedSemaphore(PDF_MAX_PARALLEL)

# Variables a Python child needs to start; nothing else is passed on.
_ENV_KEEP = ("PATH", "SYSTEMROOT", "SystemRoot", "WINDIR", "TEMP", "TMP",
             "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE")


class PdfRefused(Exception):
    """The PDF was not read. ``kind`` is one of too_large, timeout, memory,
    unreadable, busy or unavailable; ``user_reason`` says why in words a user
    can act on. ``retry`` is True only when trying again later can work."""

    def __init__(self, kind: str, user_reason: str, retry: bool = False):
        super().__init__(user_reason)
        self.kind = kind
        self.user_reason = user_reason
        self.retry = retry


@dataclass
class PdfText:
    total_pages: int
    pages: List[Tuple[int, str]] = field(default_factory=list)
    stopped_after: int = 0  # last page read when the read stopped early, else 0


def _mb(n: int) -> str:
    """Size in MB, one decimal, so a file just over the limit never reads
    as the limit itself ("10.1 MB ... up to 10 MB")."""
    tenths = -(-n * 10 // (1024 * 1024))  # rounded up to the next tenth
    return f"{tenths // 10} MB" if tenths % 10 == 0 else f"{tenths / 10:.1f} MB"


def _child_env() -> dict:
    env = {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _cap_required() -> bool:
    return sys.platform == "win32" or sys.platform.startswith("linux")


def extract_pdf_text(
    data: bytes,
    *,
    max_pages: Optional[int] = None,
    max_chars: int = MAX_PDF_TEXT_CHARS,
    need_line: Optional[int] = None,
    need_chars: int = 0,
    end_line: Optional[int] = None,
    timeout: Optional[float] = None,
    memory_bytes: Optional[int] = None,
) -> PdfText:
    """Text of the PDF's pages, in a capped child process.

    Reads at most ``max_pages`` pages and stops once ``max_chars`` characters
    are read. With ``need_line``, also stops once the joined page text
    ("--- Page N ---" headers included) holds that line and then either
    ``end_line`` or ``need_chars`` characters past it. Raises PdfRefused.
    """
    if len(data) > MAX_PDF_BYTES:
        raise PdfRefused(
            "too_large",
            f"this PDF is {_mb(len(data))}, and the bot reads PDFs up to "
            f"{_mb(MAX_PDF_BYTES)}",
        )
    timeout = PDF_PARSE_TIMEOUT if timeout is None else timeout
    header = {
        "memory_bytes": PDF_MEMORY_LIMIT_BYTES if memory_bytes is None else memory_bytes,
        "require_cap": _cap_required(),
        "max_pages": max_pages,
        "max_chars": min(max_chars, MAX_PDF_TEXT_CHARS),
        "need_line": need_line,
        "need_chars": need_chars,
        "end_line": end_line,
    }
    if not _slots.acquire(timeout=timeout):
        raise PdfRefused(
            "busy", "the bot is busy reading other PDFs; try again in a minute",
            retry=True,
        )
    try:
        return _run_worker(header, data, timeout)
    finally:
        _slots.release()


def _run_worker(header: dict, data: bytes, timeout: float) -> PdfText:
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(
            [sys.executable, "-I", _WORKER],
            input=json.dumps(header).encode() + b"\n" + data,
            capture_output=True,
            timeout=timeout,
            env=_child_env(),
            cwd=os.path.dirname(_WORKER),
            check=False,
            **kwargs,
        )
    except subprocess.TimeoutExpired:
        # subprocess.run has already killed and reaped the child.
        log.warning("PDF parse stopped after %.0f s", timeout)
        raise PdfRefused(
            "timeout",
            f"reading this PDF took longer than {timeout:.0f} seconds, so it "
            f"was stopped",
        ) from None
    except OSError as e:
        log.error("Could not start the PDF reader process: %s", e)
        raise PdfRefused(
            "unavailable", "PDF reading is not available on this bot right now",
            retry=True,
        ) from None

    if proc.returncode == _EXIT_OUT_OF_MEMORY:
        log.warning("PDF parse hit its %s memory cap", _mb(header["memory_bytes"]))
        raise PdfRefused(
            "memory",
            "reading this PDF needed more memory than the bot allows, so it "
            "was stopped",
        )
    if proc.returncode == _EXIT_NO_MEMORY_CAP:
        log.error("PDF reader could not cap its memory on %s; PDF refused", sys.platform)
        raise PdfRefused(
            "unavailable", "PDF reading is not available on this bot right now",
        )
    reply = None
    if proc.returncode == 0:
        try:
            reply = json.loads(proc.stdout.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            reply = None
    if not isinstance(reply, dict):
        # A crash, a signal (the kernel's out-of-memory kill included) or
        # output that is not a reply: the bot carries on, the file is refused.
        stderr_tail = proc.stderr.decode("utf-8", "replace")[-300:].strip()
        log.warning("PDF reader exited with %s: %s", proc.returncode, stderr_tail)
        raise PdfRefused(
            "unreadable", "the PDF reader stopped on this file, so it could not be read",
        )
    if not reply.get("ok"):
        if reply.get("reason") == "unavailable":
            log.error("pypdf is not installed; cannot read PDFs")
            raise PdfRefused("unavailable", "PDF reading is not available on this bot")
        log.info("PDF could not be parsed: %s", reply.get("detail", "unknown error"))
        raise PdfRefused("unreadable", "the file could not be parsed as a PDF")
    pages = [(int(n), str(t)) for n, t in reply.get("pages", [])]
    return PdfText(
        total_pages=int(reply.get("total_pages", 0)),
        pages=pages,
        stopped_after=int(reply.get("stopped_after", 0)),
    )
