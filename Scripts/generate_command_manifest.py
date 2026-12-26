#!/usr/bin/env python3
"""Write a machine-readable manifest of every ChatMaster slash command.

The manifest is the work list for live Discord tests (the harness runner)
and for the coverage check in ``tests/test_command_manifest.py``. It is
read from the source with ``ast``, the same way the help-parity tests
read it, so nothing has to start the bot.

Each command record holds:

- ``category``: its help category.
- ``tier``: ``admin``, ``moderator`` or ``user``, from the
  ``app/command_validator.py`` tiers and the ``_add_help`` permission flags.
- ``bot_bridge_safe``: the ``_add_help`` flag.
- ``bridge_reachable``: whether the bot command bridge can run it today:
  bridge-safe, not administrator-only, and every required option a type the
  bridge can coerce (string, integer, number, boolean, or a fixed choice
  list). An optional option it can't coerce shows ``bridge_coercible:
  false``; the bridge can still run the command without it.
- ``options``: each option's name, annotation and whether it is required.

Usage::

    python Scripts/generate_command_manifest.py            # JSON on stdout
    python Scripts/generate_command_manifest.py --out m.json
    python Scripts/generate_command_manifest.py --summary  # counts only
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DISCORD_CLIENT_PATH = ROOT / "app" / "discord_client.py"

# Annotations the bridge coerces (``BBSBot._coerce_bridge_parameter_value``).
_COERCIBLE = {"str", "int", "float", "bool"}
# Wrappers whose first argument is the real type, or that carry fixed choices.
_CHOICE_WRAPPERS = {"Choice", "Literal"}
_RANGE_WRAPPERS = {"Range"}
_PERMISSION_FLAGS = (
    "requires_administrator",
    "requires_moderator",
    "requires_manage_channels",
    "requires_manage_roles",
)


def _literal(node: ast.AST):
    try:
        return ast.literal_eval(node)
    except (ValueError, SyntaxError, TypeError):
        return None


def _str_kwarg(call: ast.Call, name: str) -> str | None:
    for kw in call.keywords:
        if kw.arg == name and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
            return kw.value.value
    return None


def help_entries(tree: ast.Module) -> dict[str, dict]:
    """``_add_help(...)`` calls, keyed by command name, with literal kwargs."""
    entries: dict[str, dict] = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "_add_help"):
            continue
        if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            name = node.args[0].value
        else:
            name = _str_kwarg(node, "name")
        if not name:
            continue
        fields = {kw.arg: _literal(kw.value) for kw in node.keywords if kw.arg}
        # category is the fifth positional parameter of _add_help.
        if "category" not in fields and len(node.args) >= 5:
            fields["category"] = _literal(node.args[4])
        entries[name] = fields
    return entries


def _group_names(tree: ast.Module) -> dict[str, str]:
    groups: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            call = node.value
            if isinstance(call.func, ast.Attribute) and call.func.attr == "Group":
                name = _str_kwarg(call, "name")
                if name and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                    groups[node.targets[0].id] = name
    return groups


def _options(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[dict]:
    args = func.args.args
    # Skip self (methods) and the interaction argument.
    params = [a for a in args if a.arg not in {"self", "cls"}][1:]
    defaults = [None] * (len(params) - len(func.args.defaults)) + list(func.args.defaults)
    out = []
    for arg, default in zip(params, defaults):
        annotation = ast.unparse(arg.annotation) if arg.annotation else ""
        out.append({
            "name": arg.arg,
            "type": annotation,
            "required": default is None,
            "bridge_coercible": _coercible(arg.annotation),
        })
    return out


def _base_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _coercible(node: ast.AST | None) -> bool:
    if node is None:
        return False
    if isinstance(node, ast.Constant) and node.value is None:
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):  # X | None
        return _coercible(node.left) and _coercible(node.right)
    if isinstance(node, ast.Subscript):
        base = _base_name(node.value)
        if base in _CHOICE_WRAPPERS:
            return True
        if base == "Optional" or base in _RANGE_WRAPPERS:
            inner = node.slice.elts[0] if isinstance(node.slice, ast.Tuple) else node.slice
            return _coercible(inner)
        return False
    return _base_name(node) in _COERCIBLE


def command_functions(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    """Registered slash-command callbacks, keyed by full command name."""
    groups = _group_names(tree)
    # ``deco_x = self.tree.command(name=...)`` followed by ``@deco_x``.
    deferred: dict[str, str] = {}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Attribute)
                and node.value.func.attr == "command"
                and isinstance(node.value.func.value, ast.Attribute)
                and node.value.func.value.attr == "tree"
                and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)):
            name = _str_kwarg(node.value, "name")
            if name:
                deferred[node.targets[0].id] = name
    found: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if isinstance(dec, ast.Name) and dec.id in deferred:
                found[deferred[dec.id]] = node
                continue
            if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
                    and dec.func.attr == "command"):
                continue
            owner = dec.func.value
            name = _str_kwarg(dec, "name") or node.name
            if isinstance(owner, ast.Attribute) and owner.attr == "tree":
                found[name] = node
            elif isinstance(owner, ast.Name) and owner.id in groups:
                found[f"{groups[owner.id]} {name}"] = node
    return found


def function_index(tree: ast.Module) -> dict[str, list]:
    """Every function and method in the module, by name (several may share
    one), so a callback's helper calls can be followed."""
    index: dict[str, list] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            index.setdefault(node.name, []).append(node)
    return index


def _called_name(call: ast.Call) -> str | None:
    """The name a call reaches: ``helper(...)`` or ``self.helper(...)``."""
    if isinstance(call.func, ast.Name):
        return call.func.id
    if (isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
            and call.func.value.id == "self"):
        return call.func.attr
    return None


def _opens_modal(func, index: dict[str, list] | None = None, _seen: set | None = None) -> bool:
    """Whether a callback calls send_modal, in its own body or in a helper it
    calls by name or as ``self.<name>`` (#140). Nested functions and classes,
    such as a modal's own handlers, are not followed. When several functions
    share a helper's name, any of them opening a modal counts, so a command
    is never reported reachable by mistake. The bridge cannot open a modal,
    so such a command fails there."""
    seen = _seen if _seen is not None else set()
    seen.add(id(func))
    stack = list(func.body)
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr == "send_modal":
                return True
            name = _called_name(node) if index else None
            for helper in (index or {}).get(name or "", ()):
                if id(helper) not in seen and _opens_modal(helper, index, seen):
                    return True
        stack.extend(ast.iter_child_nodes(node))
    return False


def _tier(name: str, entry: dict, user: set[str], moderator: set[str]) -> str:
    if entry.get("requires_administrator"):
        return "admin"
    if name in user and not any(entry.get(f) for f in _PERMISSION_FLAGS):
        return "user"
    if name in moderator or entry.get("requires_moderator"):
        return "moderator"
    if name in user:
        return "moderator"  # a user-tier name with a permission flag
    return "admin"


# Mirrors app.discord_client.BRIDGE_ADMIN_MODE_EXCLUDED (kept here so the
# script needn't import the bot).
ADMIN_MODE_EXCLUDED = frozenset({
    "llm cost", "llm cost_export",
    # Private repository names, other members' ids and query text, report
    # contents or exported member data (PR 139 CodeRabbit and audit).
    "repo audit", "repo access",
    "report_admin add_repo", "report_admin edit_repo", "report_admin list_repos",
    "report_admin remove_repo",  # its refusal names private repositories
    "reports resolve",
    "data_admin export_guild",
    # Look up or change a record by its global id, with no server check.
    "news delete", "news edit",
    # Cannot finish through the bridge, or change bot-wide relay settings
    # (#140): a modal or an Install button, the relay mode, the news list.
    "bbs_admin petscii_install", "relay", "news list",
})


def build_manifest(source: str | None = None) -> dict:
    sys.path.insert(0, str(ROOT))
    from app.command_validator import MODERATOR_COMMANDS, USER_COMMANDS

    tree = ast.parse(source if source is not None
                     else DISCORD_CLIENT_PATH.read_text(encoding="utf-8"))
    entries = help_entries(tree)
    funcs = command_functions(tree)
    index = function_index(tree)
    commands = []
    for name in sorted(entries):
        entry = entries[name]
        func = funcs.get(name)
        options = _options(func) if func else []
        tier = _tier(name, entry, set(USER_COMMANDS), set(MODERATOR_COMMANDS))
        bridge_safe = bool(entry.get("bot_bridge_safe"))
        commands.append({
            "name": name,
            "category": entry.get("category") or "General",
            "tier": tier,
            # A group's own help entry has no callback; its subcommands do.
            "group_root": func is None,
            "requires_guild": entry.get("requires_guild", True) is not False,
            "is_llm": bool(entry.get("is_llm")),
            "bot_bridge_safe": bridge_safe,
            "bridge_reachable": (bridge_safe and func is not None
                                 and not entry.get("requires_administrator")
                                 and all(o["bridge_coercible"] for o in options if o["required"])),
            # With bot_command_bridge.allow_admin_commands on a test bot, an
            # admin command needs no bot_bridge_safe flag. One that opens a
            # modal still cannot run there (PR 139 council).
            "bridge_reachable_admin_mode": ((bridge_safe or (tier == "admin"
                                                             and name not in ADMIN_MODE_EXCLUDED))
                                            and func is not None
                                            and not (tier == "admin" and _opens_modal(func, index))
                                            and all(o["bridge_coercible"] for o in options
                                                    if o["required"])),
            "options": options,
        })
    return {"version": 1, "commands": commands}


def summary(manifest: dict) -> str:
    cmds = manifest["commands"]
    tiers = {t: sum(c["tier"] == t for c in cmds) for t in ("user", "moderator", "admin")}
    lines = [f"{len(cmds)} commands: "
             + ", ".join(f"{n} {t}" for t, n in tiers.items()),
             f"{sum(c['bot_bridge_safe'] for c in cmds)} bridge-safe, "
             f"{sum(c['bridge_reachable'] for c in cmds)} reachable through the bridge",
             f"{sum(c['bridge_reachable_admin_mode'] for c in cmds)} reachable in test admin mode "
             f"({sum(c['bridge_reachable_admin_mode'] and c['tier'] == 'admin' for c in cmds)} admin)"]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", help="write the JSON here instead of stdout")
    parser.add_argument("--summary", action="store_true", help="print counts only")
    args = parser.parse_args()
    manifest = build_manifest()
    if args.summary:
        print(summary(manifest))
        return
    text = json.dumps(manifest, indent=2) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {args.out}: {summary(manifest)}")
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
