"""PDFs are parsed in a separate, memory-capped process (app/pdf_guard.py).

The worker is swapped for small scripts that misbehave on purpose (hang,
crash, run out of memory), so each refusal path runs for real, child
process included, on whatever OS runs the suite.
"""

import os
import sys
import threading

import pytest

import app.pdf_guard as guard

APP_DIR = os.path.dirname(os.path.abspath(guard.__file__))
CAPPED_OS = sys.platform == "win32" or sys.platform.startswith("linux")


def _pdf(*texts: str) -> bytes:
    """A small PDF with one page of Helvetica text per argument."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", None]
    kids = []
    font_ref = 3
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for text in texts:
        stream = f"BT /F1 12 Tf 20 50 Td ({text}) Tj ET".encode("latin-1")
        objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n"
                       + stream + b"\nendstream")
        content_ref = len(objects)
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] "
            b"/Resources << /Font << /F1 " + str(font_ref).encode() + b" 0 R >> >> "
            b"/Contents " + str(content_ref).encode() + b" 0 R >>"
        )
        kids.append(f"{len(objects)} 0 R")
    objects[1] = (f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>").encode()
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)


def _fake_worker(tmp_path, monkeypatch, body: str):
    """Point the guard at a worker script that runs ``body``. The script can
    use pdf_worker (imported) and replace pdf_worker.extract, then call
    pdf_worker.main()."""
    script = tmp_path / "fake_worker.py"
    script.write_text(
        "import os, sys, time\n"
        f"sys.path.insert(0, {APP_DIR!r})\n"
        "import pdf_worker\n" + body,
        encoding="utf-8",
    )
    monkeypatch.setattr(guard, "_WORKER", str(script))


def test_reads_text_in_a_child_process():
    result = guard.extract_pdf_text(_pdf("First page", "Second page"))
    assert result.total_pages == 2
    assert [n for n, _ in result.pages] == [1, 2]
    assert "Second page" in result.pages[1][1]
    assert result.stopped_after == 0


def test_max_pages_and_max_chars_stop_the_read():
    pdf = _pdf(*(f"Page number {i}" for i in range(1, 6)))
    assert len(guard.extract_pdf_text(pdf, max_pages=2).pages) == 2
    result = guard.extract_pdf_text(pdf, max_chars=5)
    assert len(result.pages) == 1
    assert result.stopped_after == 1


def test_oversized_pdf_is_refused_before_parsing(monkeypatch):
    monkeypatch.setattr(guard, "MAX_PDF_BYTES", 100)

    def no_child(*a, **k):
        raise AssertionError("an oversized PDF must not reach the parser")

    monkeypatch.setattr(guard, "_run_worker", no_child)
    with pytest.raises(guard.PdfRefused) as err:
        guard.extract_pdf_text(b"%PDF-1.4" + b"0" * 200)
    assert err.value.kind == "too_large"
    assert "MB" in err.value.user_reason


def test_broken_pdf_is_unreadable_not_a_crash():
    with pytest.raises(guard.PdfRefused) as err:
        guard.extract_pdf_text(b"%PDF-1.7\n\x00\x9c garbage")
    assert err.value.kind == "unreadable"
    assert not err.value.retry


def test_hanging_parser_is_killed_at_the_time_limit(tmp_path, monkeypatch):
    _fake_worker(tmp_path, monkeypatch, "time.sleep(60)\n")
    with pytest.raises(guard.PdfRefused) as err:
        guard.extract_pdf_text(_pdf("x"), timeout=2)
    assert err.value.kind == "timeout"
    assert "2 seconds" in err.value.user_reason


def test_parser_crash_is_contained(tmp_path, monkeypatch):
    # The child dies the way a fault in a native library would: a signal
    # on Linux, an access-violation exit code on Windows.
    _fake_worker(tmp_path, monkeypatch, (
        "sys.stdin.buffer.read()\n"
        "os._exit(0xC0000005) if os.name == 'nt' else os.abort()\n"
    ))
    with pytest.raises(guard.PdfRefused) as err:
        guard.extract_pdf_text(_pdf("x"))
    assert err.value.kind == "unreadable"
    # The bot's own process is still here and still reads PDFs.
    monkeypatch.undo()
    assert guard.extract_pdf_text(_pdf("after the crash")).pages


@pytest.mark.skipif(not CAPPED_OS, reason="memory is capped only on Linux and Windows")
def test_memory_cap_stops_a_runaway_parser(tmp_path, monkeypatch):
    # The real worker, with extract() swapped for one that keeps allocating.
    _fake_worker(tmp_path, monkeypatch, (
        "def hog(*a, **k):\n"
        "    chunks = []\n"
        "    while True:\n"
        "        chunks.append(bytearray(64 * 1024 * 1024))\n"
        "pdf_worker.extract = hog\n"
        "sys.exit(pdf_worker.main())\n"
    ))
    with pytest.raises(guard.PdfRefused) as err:
        guard.extract_pdf_text(_pdf("x"), memory_bytes=256 * 1024 * 1024, timeout=60)
    assert err.value.kind == "memory"


@pytest.mark.skipif(not CAPPED_OS, reason="memory is capped only on Linux and Windows")
def test_cap_memory_works_on_this_os():
    import subprocess
    code = (
        f"import sys; sys.path.insert(0, {APP_DIR!r}); import pdf_worker\n"
        "assert pdf_worker.cap_memory(256 * 1024 * 1024)\n"
        "try:\n"
        "    b = bytearray(1024 * 1024 * 1024)\n"
        "except MemoryError:\n"
        "    sys.exit(71)\n"
        "sys.exit(0)\n"
    )
    proc = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, timeout=60)
    assert proc.returncode == 71, proc.stderr.decode(errors="replace")


def test_default_memory_cap_leaves_room_for_a_normal_read():
    # Python, pypdf and a real parse fit in the default cap.
    pdf = _pdf(*(f"Page number {i}" for i in range(1, 30)))
    assert len(guard.extract_pdf_text(pdf).pages) == 29


def test_child_gets_no_secrets_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("DISCORD_TOKEN", "not-a-real-token")
    monkeypatch.setenv("OPENAI_API_KEY", "not-a-real-key")
    _fake_worker(tmp_path, monkeypatch, (
        "def report(*a, **k):\n"
        "    leaked = [k for k in ('DISCORD_TOKEN', 'OPENAI_API_KEY') if k in os.environ]\n"
        "    return {'ok': True, 'total_pages': 1, 'pages': [[1, ','.join(leaked)]],"
        " 'stopped_after': 0}\n"
        "pdf_worker.extract = report\n"
        "sys.exit(pdf_worker.main())\n"
    ))
    assert guard.extract_pdf_text(_pdf("x")).pages == [(1, "")]


def test_parallel_parses_are_limited(monkeypatch):
    monkeypatch.setattr(guard, "_slots", threading.BoundedSemaphore(1))
    guard._slots.acquire()
    try:
        with pytest.raises(guard.PdfRefused) as err:
            guard.extract_pdf_text(_pdf("x"), timeout=0.2)
        assert err.value.kind == "busy"
        assert err.value.retry
    finally:
        guard._slots.release()


def test_missing_memory_cap_refuses_the_file(tmp_path, monkeypatch):
    _fake_worker(tmp_path, monkeypatch, (
        "pdf_worker.cap_memory = lambda limit: False\n"
        "sys.exit(pdf_worker.main())\n"
    ))
    monkeypatch.setattr(guard, "_cap_required", lambda: True)
    with pytest.raises(guard.PdfRefused) as err:
        guard.extract_pdf_text(_pdf("x"))
    assert err.value.kind == "unavailable"


# --- Both callers -----------------------------------------------------------

def test_chat_path_tells_the_model_why_a_pdf_was_refused(monkeypatch):
    from app.image_utils import create_document_content
    monkeypatch.setattr(guard, "MAX_PDF_BYTES", 10)
    content = create_document_content(
        _pdf("hello"), "application/pdf", "big.pdf", provider="openai/gpt-3.5-turbo"
    )
    assert content["type"] == "text"
    assert "was not read" in content["text"]
    assert "Tell the user" in content["text"]


@pytest.mark.parametrize("provider", [
    "anthropic/claude-sonnet-4", "gemini/gemini-2.5-pro", "openai/gpt-5",
])
def test_models_that_read_pdfs_natively_skip_local_parsing(monkeypatch, provider):
    from app.image_utils import create_document_content

    def no_parse(*a, **k):
        raise AssertionError("a native-PDF model must not trigger local parsing")

    monkeypatch.setattr(guard, "extract_pdf_text", no_parse)
    content = create_document_content(_pdf("hello"), "application/pdf", "a.pdf", provider=provider)
    assert content["type"] == "file"


def test_attachment_read_path_refuses_with_a_clear_error(monkeypatch):
    from app.tools import ToolExecutionError, _attachment_text
    monkeypatch.setattr(guard, "MAX_PDF_BYTES", 10)
    with pytest.raises(ToolExecutionError) as err:
        _attachment_text("big.pdf", _pdf("hello"), "application/pdf")
    assert "cannot be read" in str(err.value)
    assert "MB" in str(err.value)


# --- pypdf 7 abbreviated filter names (app/pdf_compat.py) in the child -----

def test_child_reads_abbreviated_filter_names():
    # The compat fix must run in the child, where parsing happens, even
    # though isolated mode keeps app/ off its sys.path.
    import zlib

    from tests.test_pdf_compat import CASES, TEXT, _pdf as compat_pdf

    for name, (entry, encode) in CASES.items():
        result = guard.extract_pdf_text(compat_pdf(entry, encode))
        assert any(TEXT in text for _, text in result.pages), name
    # An unknown filter is still not read: refused, or no text comes back.
    try:
        result = guard.extract_pdf_text(compat_pdf(b"/Nope", zlib.compress))
    except guard.PdfRefused:
        pass
    else:
        assert not any(TEXT in text for _, text in result.pages)


def test_chat_path_reads_abbreviated_filter_names():
    from app.image_utils import create_document_content
    from tests.test_pdf_compat import CASES, TEXT, _pdf as compat_pdf

    entry, encode = CASES["A85 then Fl"]
    content = create_document_content(
        compat_pdf(entry, encode), "application/pdf", "a.pdf", provider="openai/gpt-3.5-turbo"
    )
    assert TEXT in content["text"]


def test_size_message_never_rounds_a_too_large_file_down_to_the_limit():

    mb = 1024 * 1024
    assert guard._mb(10 * mb) == "10 MB"
    assert guard._mb(10 * mb + 1) == "10.1 MB"
    assert guard._mb(10 * mb + mb // 2) == "10.5 MB"
    with pytest.raises(guard.PdfRefused) as err:
        guard.extract_pdf_text(b"x" * (10 * mb + 1))
    assert "10.1 MB" in err.value.user_reason and "up to 10 MB" in err.value.user_reason


# --- PR council fixes: output bounds, text budget, slot wait, environment


def test_one_page_is_cut_to_the_text_budget_last_page_included():
    """The budget holds for a single page and the final page; the read
    says the limit ended it (PR council)."""
    single = guard.extract_pdf_text(_pdf("abcdefghij"), max_chars=4)
    assert [t for _, t in single.pages] == ["abcd"]
    assert single.limit_reached and single.stopped_after == 1

    two = guard.extract_pdf_text(_pdf("First page", "Second page"), max_chars=14)
    assert sum(len(t) for _, t in two.pages) == 14
    assert two.limit_reached and two.stopped_after == 2

    whole = guard.extract_pdf_text(_pdf("First page", "Second page"))
    assert not whole.limit_reached and whole.stopped_after == 0


def test_a_reply_over_the_size_limit_kills_the_child(tmp_path, monkeypatch):
    _fake_worker(tmp_path, monkeypatch,
                 "sys.stdin.buffer.read()\n"
                 "while True:\n    sys.stdout.buffer.write(b'x' * 65536)\n")
    monkeypatch.setattr(guard, "MAX_REPLY_BYTES", 1024 * 1024)
    with pytest.raises(guard.PdfRefused) as err:
        guard.extract_pdf_text(_pdf("x"), timeout=20)
    assert err.value.kind == "unreadable"


def test_only_a_short_tail_of_stderr_is_kept():
    """A child that writes megabytes to stderr costs the bot a few KB."""
    code = "import sys; sys.stdin.buffer.read(); sys.stderr.write('w' * 3_000_000 + 'END'); print('{}')"
    done = guard._run_bounded([sys.executable, "-I", "-c", code], b"", 20)
    assert len(done.stderr) <= guard.STDERR_TAIL_BYTES
    assert done.stderr.endswith(b"END")
    assert done.returncode == 0


def test_busy_slots_refuse_quickly_instead_of_queueing():
    """Callers wait in the event loop's shared thread pool, so a PDF that
    finds every slot busy is refused within PDF_SLOT_WAIT (PR council)."""
    import time

    for _ in range(guard.PDF_MAX_PARALLEL):
        assert guard._slots.acquire(timeout=1)
    try:
        start = time.monotonic()
        with pytest.raises(guard.PdfRefused) as err:
            guard.extract_pdf_text(_pdf("x"))
        assert err.value.kind == "busy" and err.value.retry
        assert time.monotonic() - start < guard.PDF_SLOT_WAIT + 2
    finally:
        for _ in range(guard.PDF_MAX_PARALLEL):
            guard._slots.release()


def test_child_environment_has_each_variable_once():
    env = guard._child_env()
    assert not any(k.startswith("PYTHON") for k in env)
    keys = [k.upper() for k in env] if sys.platform == "win32" else list(env)
    assert len(keys) == len(set(keys))


def test_attachment_tool_does_not_promise_text_past_the_limit(monkeypatch):
    from app.tools import _attachment_text

    monkeypatch.setattr(guard, "extract_pdf_text", lambda *a, **k: guard.PdfText(
        total_pages=9, pages=[(1, "x" * 10)], stopped_after=3, limit_reached=True))
    _, note = _attachment_text("big.pdf", b"%PDF", "application/pdf")
    assert "cannot be read" in note and "later start_line" not in note

    monkeypatch.setattr(guard, "extract_pdf_text", lambda *a, **k: guard.PdfText(
        total_pages=9, pages=[(1, "x" * 10)], stopped_after=3))
    _, note = _attachment_text("big.pdf", b"%PDF", "application/pdf")
    assert "later start_line" in note


def test_a_lone_surrogate_in_the_text_does_not_fail_the_read(tmp_path, monkeypatch):
    _fake_worker(tmp_path, monkeypatch,
                 "pdf_worker.extract = lambda *a: {'ok': True, 'total_pages': 1,"
                 " 'pages': [[1, 'a\\ud800b']], 'stopped_after': 0}\n"
                 "sys.exit(pdf_worker.main())\n")
    result = guard.extract_pdf_text(_pdf("x"), timeout=20)
    assert result.pages == [(1, "a?b")]


def test_a_blank_page_never_ends_the_read_on_the_budget():
    """A whitespace-only page is skipped before the budget is applied, and
    stopped_after names the last page whose text was added (PR council)."""
    pdf = _pdf("first", " ", "third")
    result = guard.extract_pdf_text(pdf, max_chars=8)
    assert [n for n, _ in result.pages] == [1, 3]
    assert result.limit_reached and result.stopped_after == 3


def test_the_child_is_killed_when_waiting_fails(monkeypatch):
    """Any exception while waiting, not only a timeout, kills and reaps the
    child and closes its pipes (PR council)."""
    import subprocess

    started = []
    real_popen = subprocess.Popen

    def popen(*a, **k):
        proc = real_popen(*a, **k)
        started.append(proc)
        real_wait = proc.wait

        def wait(timeout=None):
            if timeout is not None and len(started) == 1 and not getattr(proc, "_failed", False):
                proc._failed = True
                raise RuntimeError("wait failed")
            return real_wait(timeout)
        proc.wait = wait
        return proc

    monkeypatch.setattr(subprocess, "Popen", popen)
    code = "import sys, time; sys.stdin.buffer.read(); time.sleep(60)"
    with pytest.raises(RuntimeError):
        guard._run_bounded([sys.executable, "-I", "-c", code], b"", 30)
    proc = started[0]
    assert proc.returncode is not None
    assert proc.stdout.closed and proc.stderr.closed
