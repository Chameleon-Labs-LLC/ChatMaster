"""No reply posts an exception's text (#142).

A provider, git or storage error can carry part of a key, a URL with a token
or a server path. The bot bridge posts a command's replies in the channel,
and chat replies are public, so a reply that catches an exception names only
its type (``_error_reply`` in app/discord_client.py), unless the exception is
a ``UserFacingError`` whose message we wrote.

This test parses every module under app/ and flags an f-string inside an
``except ... as name`` block that formats ``name``. It also flags ``str(name)`` outside an f-string (appended to a list,
concatenated, returned). It does not flag:

- ``type(name).__name__``, ``_error_reply(..., name)`` and
  ``safe_error_text(name)``, and ``name.user_reason`` (PdfRefused);
- logging calls, ``print(..., file=sys.stderr)``, and ``raise`` of an
  exception that is not a ``UserFacingError`` (its text is not shown).

Tool results count as shown: they go back to the model, which can repeat
them in a channel reply.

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
# Raising one of these shows its message, so it may not carry exception text.
USER_FACING = {"UserFacingError", "ToolExecutionError", "RepoIndexError", "RepoUserError",
               "_BridgeSafeError", "_BridgeArgumentError", "LLMBlockedError"}
# Calls whose str(e) argument is passed on as shown text.
PASSED_TO = {"append", "extend", "send", "reply", "send_message", "edit", "ToolResult"} | USER_FACING
LOG_METHODS = {"debug", "info", "warning", "warn", "error", "exception", "critical", "log"}
LOGGER_NAMES = {"log", "logger", "logging", "_log", "_logger"}

# (module, enclosing function or None for any, start of the f-string's source): why it is safe.
REVIEWED = {
    ("discord_client.py", None, 'f"🤖 Bot command `/{command_name}` parse error'):
        "the bridge's own argument parser (ValueError) or _BridgeArgumentError: names the caller's input",
    ("llm_auth.py", "check_gemini_auth", 'f"Error checking authentication'):
        "startup auth status, written to the log only",
    ("multi_llm_client.py", "complete_multi", 'f"Content policy violation: {e}"'):
        "LLMBlockedError text is ours (llm_client never passes the provider's text on)",
    ("tools.py", "search_repository", "str(e)"):
        "re-raises validate_file_pattern's ValueError, whose text our validator writes",
    ("tools.py", "_repo_tool_result", "str(exc)"):
        "a caught ToolExecutionError, which is a UserFacingError",
    ("tools.py", "_web_search_handler", "str(exc)"):
        "a caught ToolExecutionError, which is a UserFacingError",
    ("tools.py", "_read_attachment_handler", "str(e)"):
        "a caught ToolExecutionError, which is a UserFacingError",
    ("screenshot_describer.py", "download_image", 'f"Download failed: {e}"'):
        "its caller only logs it (report screenshots fall back to 'Screenshot attached')",
    ("screenshot_describer.py", "download_image", "str(e)"):
        "its caller only logs it (report screenshots fall back to 'Screenshot attached')",
    ("report_assets.py", "upload_report_asset", "str(e)"):
        "its callers only log it",
    ("screenshot_describer.py", "describe_screenshot", 'f"AI description failed: {e}"'):
        "its caller only logs it (report screenshots fall back to 'Screenshot attached')",
}


def _names(node: ast.AST, name: str) -> list[ast.Name]:
    return [n for n in ast.walk(node) if isinstance(n, ast.Name) and n.id == name]


def _is_safe_use(use: ast.Name, parents: dict) -> bool:
    """type(e).__name__, e passed to _error_reply or safe_error_text, or
    PdfRefused's user_reason (text we wrote, app/pdf_guard.py)."""
    parent = parents.get(use)
    if isinstance(parent, ast.Attribute) and parent.attr == "user_reason":
        return True
    if isinstance(parent, ast.Call):
        func = parent.func
        if isinstance(func, ast.Name) and func.id == "type" and isinstance(parents.get(parent), ast.Attribute):
            return parents[parent].attr == "__name__"
        if isinstance(func, ast.Name) and func.id in ("_error_reply", "safe_error_text"):
            return True
    return False


def _is_log_call(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr in LOG_METHODS:
        # log.x, self.logger.x, logging.getLogger(...).x; not dialog.error.
        receiver = func.value
        if isinstance(receiver, ast.Call):
            return ast.unparse(receiver.func).endswith("getLogger")
        last = receiver.attr if isinstance(receiver, ast.Attribute) else getattr(receiver, "id", "")
        return last in LOGGER_NAMES
    if isinstance(func, ast.Name) and func.id == "print":
        return any(k.arg == "file" and "stderr" in ast.unparse(k.value) for k in call.keywords)
    return False


def _str_is_passed_on(node: ast.Call, parents: dict) -> bool:
    """str(e) handed on as text: in a tuple, list or dict, concatenated,
    returned, or an argument (or keyword value) of append/send/reply,
    ToolResult or a shown error. Not str(e).lower() in a check."""
    parent = parents.get(node)
    if isinstance(parent, (ast.Tuple, ast.List, ast.Dict, ast.Return)):
        return True
    if isinstance(parent, ast.keyword):
        parent = parents.get(parent)
        if not isinstance(parent, ast.Call):
            return False
        func = parent.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        return name in PASSED_TO
    if isinstance(parent, ast.BinOp) and isinstance(parent.op, ast.Add):
        return True
    if isinstance(parent, ast.Call) and node in parent.args:
        func = parent.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        return name in PASSED_TO
    return False


def _raises_user_facing(node: ast.Raise) -> bool:
    exc = node.exc
    func = exc.func if isinstance(exc, ast.Call) else None
    name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
    return name in USER_FACING


def _hits(path: Path):
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    for handler in ast.walk(tree):
        if not isinstance(handler, ast.ExceptHandler) or not handler.name:
            continue
        for stmt in handler.body:
            for node in ast.walk(stmt):
                if isinstance(node, ast.JoinedStr):
                    if not any(
                        not _is_safe_use(use, parents)
                        for value in node.values if isinstance(value, ast.FormattedValue)
                        for use in _names(value.value, handler.name)
                    ):
                        continue
                elif not (
                    # str(e) outside an f-string: appended, concatenated or returned.
                    isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "str" and len(node.args) == 1
                    and isinstance(node.args[0], ast.Name) and node.args[0].id == handler.name
                    and _str_is_passed_on(node, parents)
                ):
                    continue
                skip, function, up = False, None, node
                while up in parents:
                    up = parents[up]
                    if isinstance(up, ast.Raise) and not _raises_user_facing(up):
                        skip = True
                        break
                    if isinstance(up, ast.Call) and _is_log_call(up):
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
        f"{path.relative_to(APP.parent)}:{line} in {function}: {text[:100]}"
        for path in sorted(APP.rglob("*.py"))
        for function, line, text in _hits(path)
        if not _reviewed(path.name, function, text)
    ]
    assert not unreviewed, (
        "These put exception text where a user can see it. Send them "
        "through _error_reply (or type(e).__name__), or review them and add them "
        "to REVIEWED:\n" + "\n".join(unreviewed)
    )


def test_every_reviewed_entry_still_matches():
    """A stale entry would let a new site with the same text through."""
    found = {
        (path.name, function, text)
        for path in sorted(APP.rglob("*.py"))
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
        "        failures.append(f'{type(e).__name__}')\n"
        "        raise RuntimeError(f'internal: {e}')\n"
        "        raise ToolExecutionError(f'Failed: {e}')\n"
        "        dialog.error(f'shown in a dialog: {e}')\n"
        "        failed.append((name, str(e)))\n"
        "        return ToolResult(content=str(e), status='error')\n"
        "        raise ToolExecutionError(str(e))\n",
        encoding="utf-8",
    )
    hits = list(_hits(bad))
    assert [(function, line) for function, line, _ in hits] == [("f", 7), ("f", 11), ("f", 12), ("f", 13), ("f", 14), ("f", 15)]


@pytest.mark.parametrize("err", [
    RepoIndexError("o/r changed while it was being indexed; run /repo index again"),
    RepoUserError("Invalid repository URL: use owner/repo or https://github.com/owner/repo."),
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


def test_safe_error_text_hides_a_plain_error_and_keeps_ours():
    from app.errors import safe_error_text
    from app.tools import ToolExecutionError

    assert "secret" not in safe_error_text(OSError("/srv/secret/path"))
    assert safe_error_text(ToolExecutionError("start_char must be 0 or more.")) == "start_char must be 0 or more."


@pytest.mark.parametrize("url", [
    "https://user:SECRET-TOKEN@github.com/o/r/extra",
    "https://github.com/o/r?access_token=SECRET-TOKEN",
    "user:SECRET-TOKEN@host/repo",
    "SECRET-TOKEN not a url",
])
def test_a_rejected_repository_url_is_not_repeated(url):
    """A rejected URL's text never reaches the reply: RepoUserError
    messages are shown, and the input can hold a credential."""
    from app.repo_knowledge import RepositoryKnowledge

    knowledge = object.__new__(RepositoryKnowledge)
    with pytest.raises(RepoUserError) as caught:
        knowledge._parse_repo_url(url)
    reply = dc._error_reply("❌ Invalid repository", caught.value)
    assert "SECRET-TOKEN" not in reply
    assert reply.startswith("❌ Invalid repository: Invalid repository")


# --- The repository argument is never echoed back (#142 review) -------------

_TOKEN_INPUTS = [
    "SECRET-TOKEN@github.com/repo",
    "x-access-token:SECRET-TOKEN@owner/repo",
    "owner/SECRET-TOKEN repo",
]


@pytest.mark.parametrize("repo_url", _TOKEN_INPUTS)
def test_the_repo_tool_never_repeats_a_rejected_argument(repo_url):
    from app.tools import ToolExecutionError, validate_repo_url

    with pytest.raises(ToolExecutionError) as caught:
        validate_repo_url(repo_url)
    assert "SECRET-TOKEN" not in str(caught.value)


@pytest.mark.parametrize("repo_url", ["owner/repo\n", "owner\n/repo"])
def test_the_repo_tool_rejects_a_trailing_newline(repo_url):
    from app.tools import ToolExecutionError, validate_repo_url

    with pytest.raises(ToolExecutionError):
        validate_repo_url(repo_url)


@pytest.mark.parametrize("owner,repo", [("owner\n", "repo"), ("owner", "repo\n"), ("owner", "..\n")])
def test_repository_names_reject_a_trailing_newline(owner, repo):
    from app.repo_knowledge import validate_repo_components

    with pytest.raises(RepoUserError):
        validate_repo_components(owner, repo)


_REPO_HANDLERS = {"repo_remove_cmd", "repo_status_cmd", "repo_access_cmd", "repo_audit_cmd"}


def test_repo_commands_never_format_the_typed_argument():
    """The /repo replies name the indexed row, never the raw argument."""
    tree = ast.parse(Path(dc.__file__).read_text(encoding="utf-8"))
    found = set()
    hits = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.AsyncFunctionDef) or fn.name not in _REPO_HANDLERS:
            continue
        found.add(fn.name)
        for node in ast.walk(fn):
            if not isinstance(node, ast.JoinedStr):
                continue
            for part in ast.walk(node):
                if isinstance(part, ast.Name) and part.id == "repo_url":
                    hits.append((fn.name, node.lineno))
    assert found == _REPO_HANDLERS
    # Log lines may name it; replies may not. None of these handlers logs it.
    assert hits == []
