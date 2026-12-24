"""Child process that extracts text from one PDF for app.pdf_guard.

Run only by app.pdf_guard, as ``python -I pdf_worker.py``. Isolated mode
leaves this folder off sys.path, so it imports nothing from ``app`` except
pdf_compat.py, which it loads from its own folder by explicit path. A parser
fault stays inside this process.

Protocol: stdin is one JSON header line, then the PDF bytes. stdout is one
JSON object. The header holds ``memory_bytes``, ``max_pages``,
``max_chars``, ``need_line``, ``need_chars`` and ``end_line``.

Exit codes: 0 with a JSON reply, or EXIT_NO_MEMORY_CAP when the memory cap
could not be set (the parent refuses the file rather than parse it
uncapped), or EXIT_OUT_OF_MEMORY when the cap was reached. Any other exit,
a signal included, means the parser crashed.
"""

import io
import json
import sys

EXIT_NO_MEMORY_CAP = 70
EXIT_OUT_OF_MEMORY = 71


def _cap_memory_posix(limit: int) -> bool:
    import resource

    # RLIMIT_AS caps the whole address space: an allocation past it fails
    # with MemoryError instead of growing until the host runs out.
    _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    if hard != resource.RLIM_INFINITY and hard < limit:
        limit = hard
    resource.setrlimit(resource.RLIMIT_AS, (limit, hard))
    return True


def _cap_memory_windows(limit: int) -> bool:
    import ctypes
    from ctypes import wintypes

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
        )]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
    )
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return False
    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_PROCESS_MEMORY
    info.ProcessMemoryLimit = limit
    if not kernel32.SetInformationJobObject(
        job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
        ctypes.byref(info), ctypes.sizeof(info),
    ):
        return False
    # Windows 8 and later allow nested jobs, so this works even when the
    # bot itself runs inside one. The handle stays open until exit.
    return bool(kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()))


def cap_memory(limit: int) -> bool:
    """Cap this process's memory. False when the cap could not be set."""
    try:
        if sys.platform == "win32":
            return _cap_memory_windows(limit)
        if sys.platform.startswith("linux"):
            return _cap_memory_posix(limit)
    except Exception:
        return False
    # macOS and others: RLIMIT_AS is not enforced there. The parent's time
    # limit still applies; the parent decides whether to allow this.
    return False


def install_pdf_compat() -> None:
    """Run app/pdf_compat.py's pypdf fixes in this process, where the
    parsing happens. Isolated mode keeps this folder off sys.path, so the
    module is loaded from its file, next to this one, by explicit path."""
    import importlib.util
    import os

    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pdf_compat.py")
    spec = importlib.util.spec_from_file_location("pdf_compat", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.install()


def extract(data: bytes, max_pages, max_chars, need_line, need_chars, end_line) -> dict:
    from pypdf import PdfReader

    install_pdf_compat()

    reader = PdfReader(io.BytesIO(data))
    total_pages = len(reader.pages)
    pages = []
    stopped_after = 0
    limit_reached = False
    chars = 0
    # The caller joins the pages as "--- Page N ---\n<text>" blocks with a
    # blank line between them. Its line count and length are kept here as
    # running totals, so each page costs only its own size (PR council: a
    # rebuild per page was quadratic on long PDFs).
    joined_lines = 0
    joined_len = 0
    need_offset = None  # where line need_line starts in the joined text
    limit = total_pages if max_pages is None else min(total_pages, max_pages)
    for i in range(limit):
        text = reader.pages[i].extract_text() or ""
        more = i + 1 < total_pages
        if not text.strip():
            continue  # a blank page adds nothing and cannot end the read
        # The text budget holds for every page, the last one included: a
        # page is cut to what is left, never added whole and checked after.
        if len(text) > max_chars - chars:
            text = text[:max_chars - chars]
            limit_reached = True
        if text.strip():
            pages.append([i + 1, text])
            chars += len(text)
            block = f"--- Page {i + 1} ---\n{text}"
            if joined_lines:
                joined_lines += 1  # the blank line between blocks
                joined_len += 2
            joined_lines += block.count("\n") + 1
            joined_len += len(block)
            if need_line is not None and need_offset is None and joined_lines >= need_line:
                # Once only: find where line need_line starts.
                joined = "\n\n".join(f"--- Page {n} ---\n{t}" for n, t in pages)
                need_offset = len(joined) - len(joined.split("\n", need_line - 1)[-1])
        if limit_reached or (more and chars >= max_chars):
            limit_reached = limit_reached or more
            # The last page whose text was added, not one cut to nothing.
            stopped_after = pages[-1][0] if pages else i + 1
            break
        if need_line is not None and pages and more and need_offset is not None and (
            (end_line is not None and joined_lines >= end_line)
            or joined_len - need_offset > need_chars
        ):
            stopped_after = i + 1
            break
    return {"ok": True, "total_pages": total_pages, "pages": pages,
            "stopped_after": stopped_after, "limit_reached": limit_reached}


def _write_reply(reply: dict) -> None:
    # UTF-8 bytes, not ASCII escapes: a reply is at most a few bytes a
    # character, which the parent's output cap is sized for.
    out = sys.stdout.buffer
    # "replace": a lone surrogate from a malformed PDF string becomes "?"
    # rather than failing the whole reply (PR council).
    out.write(json.dumps(reply, ensure_ascii=False).encode("utf-8", "replace"))
    out.flush()


def _silence() -> None:
    """No log or warning output: the parent keeps only a short tail of
    stderr, and a file that makes pypdf warn in a loop must not fill it."""
    import logging
    import warnings

    logging.disable(logging.CRITICAL)
    warnings.simplefilter("ignore")


def main() -> int:
    _silence()
    stdin = sys.stdin.buffer
    header = json.loads(stdin.readline())
    capped = cap_memory(int(header["memory_bytes"]))
    if not capped and header.get("require_cap", True):
        return EXIT_NO_MEMORY_CAP
    try:
        data = stdin.read()
        reply = extract(
            data,
            header.get("max_pages"),
            int(header["max_chars"]),
            header.get("need_line"),
            int(header.get("need_chars") or 0),
            header.get("end_line"),
        )
    except MemoryError:
        return EXIT_OUT_OF_MEMORY
    except ImportError:
        reply = {"ok": False, "reason": "unavailable"}
    except Exception as e:  # any parser error: the file is unreadable
        reply = {"ok": False, "reason": "unreadable", "detail": type(e).__name__}
    try:
        _write_reply(reply)
    except MemoryError:
        return EXIT_OUT_OF_MEMORY
    return 0


if __name__ == "__main__":
    sys.exit(main())
