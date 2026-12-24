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
# The child's reply, in bytes: the text as UTF-8 (at most 4 bytes a
# character) plus JSON framing. A longer reply kills the child.
MAX_REPLY_BYTES = MAX_PDF_TEXT_CHARS * 4 + 1024 * 1024
# How much of the child's stderr is kept (its tail), for the log.
STDERR_TAIL_BYTES = 4096
# A caller never waits for a parse slot: it runs in a worker thread of the
# event loop's shared pool, and a thread parked on the semaphore is one the
# rest of the bot cannot use. A PDF that finds both slots busy is refused at
# once with "try again" (PR review).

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
    limit_reached: bool = False  # the text budget ended the read: later text is not readable


def _mb(n: int) -> str:
    """Size in MB, one decimal, so a file just over the limit never reads
    as the limit itself ("10.1 MB ... up to 10 MB")."""
    tenths = -(-n * 10 // (1024 * 1024))  # rounded up to the next tenth
    return f"{tenths // 10} MB" if tenths % 10 == 0 else f"{tenths / 10:.1f} MB"


def _child_env() -> dict:
    # Windows looks environment names up case-insensitively, so SYSTEMROOT
    # and SystemRoot are one variable: keep it once. (No PYTHON* variable:
    # python -I ignores them; the worker writes UTF-8 bytes itself.)
    env: dict = {}
    seen = set()
    for key in _ENV_KEEP:
        folded = key.upper() if sys.platform == "win32" else key
        if folded not in seen and key in os.environ:
            seen.add(folded)
            env[key] = os.environ[key]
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
    if not _slots.acquire(blocking=False):
        raise PdfRefused(
            "busy", "the bot is busy reading other PDFs; try again in a minute",
            retry=True,
        )
    try:
        return _run_worker(header, data, timeout)
    finally:
        _slots.release()


@dataclass
class _Finished:
    returncode: int
    stdout: bytes
    stderr: bytes


def _run_bounded(cmd: List[str], data: bytes, timeout: float, **kwargs) -> _Finished:
    """Run the child, feeding ``data`` on stdin. Keeps at most
    MAX_REPLY_BYTES of stdout (more kills the child: OverflowError) and the
    last STDERR_TAIL_BYTES of stderr, so nothing the child writes can grow
    the bot's memory (PR council). Raises subprocess.TimeoutExpired after
    ``timeout`` seconds, with the child killed and reaped."""
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        **kwargs,
    )
    out = bytearray()
    tail = bytearray()
    overflow = threading.Event()

    def feed() -> None:
        try:
            proc.stdin.write(data)
        except OSError:
            pass  # the child exited early; its exit code says why
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    def read_out() -> None:
        try:
            while chunk := proc.stdout.read(65536):
                if len(out) + len(chunk) > MAX_REPLY_BYTES:
                    overflow.set()
                    proc.kill()
                    return
                out.extend(chunk)
        finally:
            proc.stdout.close()

    def read_err() -> None:
        try:
            while chunk := proc.stderr.read(4096):
                tail.extend(chunk)
                del tail[:-STDERR_TAIL_BYTES]
        finally:
            proc.stderr.close()

    threads = [threading.Thread(target=f, daemon=True) for f in (feed, read_out, read_err)]
    try:
        for t in threads:
            t.start()
        returncode = proc.wait(timeout=timeout)
    except BaseException:
        # A timeout, or anything else (a thread that would not start, an
        # interrupt): the child never outlives this call (PR council).
        proc.kill()
        proc.wait()
        raise
    finally:
        for t in threads:
            if t.is_alive():
                t.join(timeout=5)
    if overflow.is_set():
        raise OverflowError("PDF reader reply over the size limit")
    return _Finished(returncode, bytes(out), bytes(tail))


def _run_worker(header: dict, data: bytes, timeout: float) -> PdfText:
    kwargs = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = _run_bounded(
            [sys.executable, "-I", _WORKER],
            json.dumps(header).encode() + b"\n" + data,
            timeout,
            env=_child_env(),
            cwd=os.path.dirname(_WORKER),
            **kwargs,
        )
    except subprocess.TimeoutExpired:
        log.warning("PDF parse stopped after %.0f s", timeout)
        raise PdfRefused(
            "timeout",
            f"reading this PDF took longer than {timeout:.0f} seconds, so it "
            f"was stopped",
        ) from None
    except OverflowError:
        log.warning("PDF reader reply passed %s; PDF refused", _mb(MAX_REPLY_BYTES))
        raise PdfRefused(
            "unreadable", "this PDF holds more text than the bot can read at once",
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
            reply = json.loads(proc.stdout.decode("utf-8", "replace"))
        except ValueError:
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
        limit_reached=bool(reply.get("limit_reached", False)),
    )
