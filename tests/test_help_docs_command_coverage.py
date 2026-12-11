"""Command-source parity tests (issue #92).

ChatMaster maintains the command set in four places that historically drift:

1. Runtime ``_add_help()`` registrations in ``app/discord_client.py`` — the
   source the bot renders and the hosted docs at docs.chameleonlabs.ai are
   regenerated from at startup.
2. The hand-maintained mirror in ``Scripts/generate_help_docs.py`` (local
   validation tool).
3. ``app/command_validator.py`` permission sets used for LLM output filtering.
4. The actual slash-command registrations on the command tree.

Full bot construction is too heavy for tests (``setup_hook`` touches network
and DB), so registrations are extracted from the AST of the real source —
never from a hand-duplicated list. Any command added, renamed, or removed
without updating all sources fails these tests.
"""

from __future__ import annotations

import ast
import importlib.util
from pathlib import Path

import pytest

from app.command_validator import (
    AVAILABLE_COMMANDS,
    MODERATOR_COMMANDS,
    USER_COMMANDS,
)

ROOT = Path(__file__).resolve().parents[1]
DISCORD_CLIENT_PATH = ROOT / "app" / "discord_client.py"


def _load_script_help_entries() -> dict:
    spec = importlib.util.spec_from_file_location(
        "generate_help_docs", ROOT / "Scripts" / "generate_help_docs.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    help_entries, _admin_only = module.build_help_entries()
    return help_entries


@pytest.fixture(scope="module")
def client_ast() -> ast.Module:
    return ast.parse(DISCORD_CLIENT_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def script_help_names() -> set[str]:
    return set(_load_script_help_entries())


def _str_kwarg(call: ast.Call, name: str) -> str | None:
    for kw in call.keywords:
        if kw.arg == name and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            return kw.value.value
    return None


def extract_runtime_help_names(tree: ast.Module) -> set[str]:
    """Names passed to ``_add_help(...)`` calls in discord_client.py."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_add_help"
        ):
            continue
        if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            names.add(node.args[0].value)
        else:
            name = _str_kwarg(node, "name")
            if name:
                names.add(name)
    return names


def extract_command_tree(tree: ast.Module) -> tuple[set[str], set[str]]:
    """Return (leaf command names, group root names) from real registrations.

    Covers the three registration patterns used in discord_client.py:
    ``X = app_commands.Group(name=...)`` + ``@X.command(...)`` decorators,
    ``@self.tree.command(name=...)`` decorators, and deferred
    ``deco = self.tree.command(name=...)`` assignments.
    """
    groups: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            call = node.value
            if isinstance(call.func, ast.Attribute) and call.func.attr == "Group":
                group_name = _str_kwarg(call, "name")
                if group_name and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                    groups[node.targets[0].id] = group_name

    leaves: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if not (
                    isinstance(dec, ast.Call)
                    and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr == "command"
                ):
                    continue
                owner = dec.func.value
                cmd_name = _str_kwarg(dec, "name") or node.name
                if isinstance(owner, ast.Attribute) and owner.attr == "tree":
                    leaves.add(cmd_name)
                elif isinstance(owner, ast.Name) and owner.id in groups:
                    leaves.add(f"{groups[owner.id]} {cmd_name}")
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            call = node.value
            if (
                isinstance(call.func, ast.Attribute)
                and call.func.attr == "command"
                and isinstance(call.func.value, ast.Attribute)
                and call.func.value.attr == "tree"
            ):
                cmd_name = _str_kwarg(call, "name")
                if cmd_name:
                    leaves.add(cmd_name)
    return leaves, set(groups.values())


def _diff_message(label_a: str, only_a: set[str], label_b: str, only_b: set[str]) -> str:
    parts = []
    if only_a:
        parts.append(f"only in {label_a}: {sorted(only_a)}")
    if only_b:
        parts.append(f"only in {label_b}: {sorted(only_b)}")
    return "; ".join(parts)


def test_runtime_help_entries_match_script_help_entries(client_ast, script_help_names):
    runtime = extract_runtime_help_names(client_ast)
    assert runtime == script_help_names, _diff_message(
        "discord_client _add_help", runtime - script_help_names,
        "Scripts/generate_help_docs.py", script_help_names - runtime,
    )


def test_script_help_entries_match_validator_available_commands(script_help_names):
    available = set(AVAILABLE_COMMANDS)
    assert script_help_names == available, _diff_message(
        "help entries", script_help_names - available,
        "AVAILABLE_COMMANDS", available - script_help_names,
    )


def test_permission_tiers_are_subsets_of_available_commands():
    assert USER_COMMANDS <= AVAILABLE_COMMANDS, sorted(USER_COMMANDS - AVAILABLE_COMMANDS)
    assert MODERATOR_COMMANDS <= AVAILABLE_COMMANDS, sorted(MODERATOR_COMMANDS - AVAILABLE_COMMANDS)
    # Moderator tier extends the user tier by construction; guard it anyway so
    # a refactor can't silently break categorize_commands() bucketing.
    assert USER_COMMANDS <= MODERATOR_COMMANDS


def test_runtime_command_tree_has_help_entries(client_ast):
    """Every real slash command must have a first-class help entry."""
    leaves, _group_roots = extract_command_tree(client_ast)
    help_names = extract_runtime_help_names(client_ast)
    missing_help = leaves - help_names
    assert not missing_help, f"registered commands without help entries: {sorted(missing_help)}"


def test_help_entries_are_real_commands(client_ast):
    """No help entry may document a command that is not registered."""
    leaves, group_roots = extract_command_tree(client_ast)
    help_names = extract_runtime_help_names(client_ast)
    phantom = help_names - leaves - group_roots
    assert not phantom, f"help entries for unregistered commands: {sorted(phantom)}"


def test_validator_commands_are_real_commands(client_ast):
    """AVAILABLE_COMMANDS may not vouch for commands that don't exist."""
    leaves, group_roots = extract_command_tree(client_ast)
    phantom = set(AVAILABLE_COMMANDS) - leaves - group_roots
    assert not phantom, f"validator entries for unregistered commands: {sorted(phantom)}"
