"""No reply posts an exception's text (#142).

A provider, git or storage error can carry part of a key, a URL with a token
or a server path. The bot bridge posts a command's replies in the channel,
and chat replies are public, so a reply that catches an exception names only
its type (``_error_reply`` in app/discord_client.py), unless the exception is
a ``UserFacingError`` whose message we wrote.

This test parses every module under app/ and flags an f-string inside an
``except ... as name`` block that formats ``name``. It does not flag:

- ``type(name).__name__`` and ``_error_reply(..., name)``;
- logging calls, ``print(..., file=sys.stderr)`` and ``raise``.

Every other hit must be in REVIEWED below, with the reason its text is safe
or never reaches Discord. A new hit fails the test: route it through
``_error_reply``, or review it and add it here.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

import app.discord_client as dc
from app.errors import UserFacingError
from app.repo_knowledge import RepoIndexError, RepoUserError

APP = Path(__file__).resolve().parent.parent / "app"
LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}

# (module, enclosing function or None for any, start of the f-string's source): why it is safe.
REVIEWED = {
    ("discord_client.py", None, 'f"🤖 Bot command `/{command_name}` parse error'):
        "the bridge's own argument parser (ValueError) or _BridgeArgumentError: names the caller's input",
    ("image_utils.py", "create_document_content", 'f"📄 **PDF: {filename}**\\n\\n"'):
        "PdfRefused.user_reason is text we wrote",
    ("image_utils.py", "create_document_content", 'f"📄 **PDF: {filename}** - Could not process'):
        "document text for the model's prompt, not posted",
    ("image_utils.py", "create_document_content", 'f"📄 **Document: {filename}** - Could not extract text from this ODT'):
        "document text for the model's prompt, not posted",
    ("image_utils.py", "create_document_content", 'f"📄 **Document: {filename}** - Could not extract text from this DOCX'):
        "document text for the model's prompt, not posted",
    ("llm_auth.py", "check_gemini_auth", 'f"Error checking authentication'):
        "startup auth status, written to the log only",
    ("llm_client.py", "complete", 'f"Error: {e}"'):
        "tool result for the model (follow-up: a softer path, the model may repeat it)",
    ("tool_pipeline.py", "execute", 'f"Tool error: {e}"'):
        "tool result for the model (follow-up: a softer path, the model may repeat it)",
    ("tools.py", None, 'f"Failed to search channel: {exc}"'):
        "tool result for the model (follow-up: a softer path, the model may repeat it)",
    ("tools.py", None, 'f"Search failed: {exc}"'):
        "tool result for the model (follow-up: a softer path, the model may repeat it)",
    ("tools.py", None, 'f"Update failed: {exc}"'):
        "tool result for the model (follow-up: a softer path, the model may repeat it)",
    ("multi_llm_client.py", "complete_multi", 'f"Content policy violation: {e}"'):
        "LLMBlockedError text is ours; complete_multi has no caller today",
    ("screenshot_describer.py", "download_image", 'f"Download failed: {e}"'):
        "its caller only logs it (report screenshots fall back to 'Screenshot attached')",
    ("screenshot_describer.py", "describe_screenshot", 'f"AI description failed: {e}"'):
        "its caller only logs it (report screenshots fall back to 'Screenshot attached')",
}


def _names(node: ast.AST, name: str) -> list[ast.Name]:
    return [n for n in ast.walk(node) if isinstance(n, ast.Name) and n.id == name]


def _is_safe_use(use: ast.Name, parents: dict) -> bool:
    """type(e).__name__, or e passed to _error_reply."""
    parent = parents.get(use)
    if isinstance(parent, ast.Call):
        func = parent.func
        if isinstance(func, ast.Name) and func.id == "type" and isinstance(parents.get(parent), ast.Attribute):
            return parents[parent].attr == "__name__"
        if isinstance(func, ast.Name) and func.id == "_error_reply":
            return True
    return False


def _is_log_call(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr in LOG_METHODS:
        return "log" in ast.unparse(func.value).lower()
    if isinstance(func, ast.Name) and func.id == "print":
        return any(k.arg == "file" and "stderr" in ast.unparse(k.value) for k in call.keywords)
    return False


def _hits(path: Path):
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    for handler in ast.walk(tree):
        if not isinstance(handler, ast.ExceptHandler) or not handler.name:
            continue
        for stmt in handler.body:
            for node in ast.walk(stmt):
                if not isinstance(node, ast.JoinedStr):
                    continue
                if not any(
                    not _is_safe_use(use, parents)
                    for value in node.values if isinstance(value, ast.FormattedValue)
                    for use in _names(value.value, handler.name)
                ):
                    continue
                skip, function, up = False, None, node
                while up in parents:
                    up = parents[up]
                    if isinstance(up, ast.Raise) or (isinstance(up, ast.Call) and _is_log_call(up)):
                        skip = True
                        break
                    if isinstance(up, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        function = up.name
                        break
                if not skip:
                    yield function, node.lineno, ast.get_source_segment(source, node)


def _reviewed(module: str, function: str, text: str) -> bool:
    return any(
        m == module and f in (None, function) and text.startswith(start)
        for (m, f, start) in REVIEWED
    )


def test_no_reply_formats_an_exception():
    unreviewed = [
        f"app/{path.name}:{line} in {function}: {text[:100]}"
        for path in sorted(APP.glob("*.py"))
        for function, line, text in _hits(path)
        if not _reviewed(path.name, function, text)
    ]
    assert not unreviewed, (
        "These f-strings put exception text where a user can see it. Send them "
        "through _error_reply (or type(e).__name__), or review them and add them "
        "to REVIEWED:\n" + "\n".join(unreviewed)
    )


def test_every_reviewed_entry_still_matches():
    """A stale entry would let a new site with the same text through."""
    found = {
        (path.name, function, text)
        for path in sorted(APP.glob("*.py"))
        for function, _line, text in _hits(path)
    }
    for module, function, start in REVIEWED:
        assert any(
            m == module and function in (None, f) and t.startswith(start) for m, f, t in found
        ), (module, function, start)


def test_the_scan_flags_a_reply_with_the_exception_text(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text(
        "async def f(interaction):\n"
        "    try:\n"
        "        pass\n"
        "    except Exception as e:\n"
        "        log.error(f'kept in the log: {e}')\n"
        "        await interaction.followup.send(\n"
        "            f'Failed: {str(e)[:100]}',\n"
        "        )\n"
        "        failures.append(f'{type(e).__name__}')\n",
        encoding="utf-8",
    )
    hits = list(_hits(bad))
    assert [(function, line) for function, line, _ in hits] == [("f", 7)]


@pytest.mark.parametrize("err", [
    RepoIndexError("o/r changed while it was being indexed; run /repo index again"),
    RepoUserError("Invalid repository URL: https://example.invalid/x"),
    dc._BridgeSafeError("Modal interactions are not supported through the bot bridge."),
])
def test_a_user_facing_error_keeps_its_message(err):
    assert isinstance(err, UserFacingError)
    assert dc._error_reply("❌ Indexing failed", err).endswith(str(err))


def test_repo_errors_still_match_their_old_except_clauses():
    assert issubclass(RepoIndexError, RuntimeError)
    assert issubclass(RepoUserError, ValueError)


def test_a_plain_index_error_names_only_its_type():
    err = RuntimeError("Git pull failed: fatal: /srv/chatmaster/clones/o/r: secret-path")
    reply = dc._error_reply("❌ Indexing failed", err)
    assert "secret-path" not in reply and "(RuntimeError)" in reply
