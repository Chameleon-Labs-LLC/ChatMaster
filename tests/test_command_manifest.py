"""Command manifest and coverage ratchet (ChatMaster-ops issue 154, step 3).

``Scripts/generate_command_manifest.py`` turns the source into a list of
every slash command with its category, permission tier, bridge flags and
option types. These tests check the manifest against the help-parity
extractors, and check ``tests/command_coverage.json``: every command must
have a live scenario, a mocked-interaction test, or a deliberate entry in
the ``uncovered`` list, so coverage can't silently decay when a command is
added.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
from pathlib import Path

import pytest

from tests.test_help_docs_command_coverage import (
    extract_command_tree,
    extract_runtime_help_names,
)

ROOT = Path(__file__).resolve().parents[1]
COVERAGE_PATH = ROOT / "tests" / "command_coverage.json"
VALID_CATEGORIES = {
    "AI", "AI-Multi", "General", "Private Area", "BBS", "Invites", "Keys", "Assets",
    "Reports", "Games", "Moderation", "Administration", "Privacy", "Repository", "Search",
}


def _load_generator():
    spec = importlib.util.spec_from_file_location(
        "generate_command_manifest", ROOT / "Scripts" / "generate_command_manifest.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def generator():
    return _load_generator()


@pytest.fixture(scope="module")
def manifest(generator):
    return generator.build_manifest()


@pytest.fixture(scope="module")
def by_name(manifest):
    return {c["name"]: c for c in manifest["commands"]}


@pytest.fixture(scope="module")
def client_ast():
    return ast.parse((ROOT / "app" / "discord_client.py").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def coverage():
    return json.loads(COVERAGE_PATH.read_text(encoding="utf-8"))


def test_manifest_lists_every_help_entry(by_name, client_ast):
    assert set(by_name) == extract_runtime_help_names(client_ast)


def test_only_group_help_entries_lack_a_callback(by_name, client_ast):
    leaves, group_roots = extract_command_tree(client_ast)
    no_callback = {n for n, c in by_name.items() if c["group_root"]}
    assert no_callback <= group_roots, sorted(no_callback - group_roots)
    assert {n for n in by_name if n in leaves} == set(by_name) - no_callback


def test_every_record_has_a_known_category_and_tier(manifest):
    for cmd in manifest["commands"]:
        assert cmd["category"] in VALID_CATEGORIES, cmd["name"]
        assert cmd["tier"] in {"user", "moderator", "admin"}, cmd["name"]


def test_tiers_follow_the_permission_flags(by_name):
    assert by_name["ping"]["tier"] == "user"
    assert by_name["admin_restart"]["tier"] == "admin"
    assert by_name["semantic status"]["tier"] == "admin"


def test_bridge_reachability(by_name):
    assert by_name["ping"]["bridge_reachable"] is True
    # Bridge-safe but administrator-only: the bridge refuses it.
    assert by_name["semantic status"]["bot_bridge_safe"] is True
    assert by_name["semantic status"]["bridge_reachable"] is False
    # Not bridge-safe at all.
    assert by_name["admin_restart"]["bridge_reachable"] is False
    for cmd in by_name.values():
        if cmd["bridge_reachable"]:
            assert cmd["bot_bridge_safe"] and cmd["tier"] != "admin", cmd["name"]


def test_bridge_reachability_in_test_admin_mode(by_name):
    # Admin mode needs no bot_bridge_safe flag on an admin command.
    assert by_name["admin_restart"]["bridge_reachable_admin_mode"] is True
    assert by_name["semantic status"]["bridge_reachable_admin_mode"] is True
    assert by_name["llm cost"]["bridge_reachable_admin_mode"] is False
    # It opens nothing new below admin: user and moderator commands keep
    # needing the flag.
    for cmd in by_name.values():
        if cmd["bridge_reachable_admin_mode"] and cmd["tier"] != "admin":
            assert cmd["bridge_reachable"], cmd["name"]
        if cmd["bridge_reachable"]:
            assert cmd["bridge_reachable_admin_mode"], cmd["name"]


def test_admin_mode_exclusions_match_the_bot(generator):
    from app.discord_client import BRIDGE_ADMIN_MODE_EXCLUDED
    assert generator.ADMIN_MODE_EXCLUDED == BRIDGE_ADMIN_MODE_EXCLUDED


def test_options_come_from_the_callback_signature(by_name):
    options = {o["name"]: o for o in by_name["llm stats"]["options"]}
    assert options["user"]["required"] is False
    assert options["user"]["bridge_coercible"] is False
    # An optional option the bridge can't set doesn't block the command.
    assert by_name["llm stats"]["bridge_reachable"] is True
    # /be takes ``personality: str = None``: optional, and a plain string.
    personality = by_name["be"]["options"][0]
    assert personality == {"name": "personality", "type": "str", "required": False,
                           "bridge_coercible": True}
    project = {o["name"]: o for o in by_name["report project"]["options"]}["project"]
    assert project["required"] is True


@pytest.mark.parametrize("annotation, expected", [
    ("str", True), ("int | None", True), ("Optional[float]", True), ("bool", True),
    ("app_commands.Choice[str]", True), ("app_commands.Choice[str] | None", True),
    ("Literal['a', 'b']", True), ("app_commands.Range[int, 0, 10] | None", True),
    ("discord.Member", False), ("discord.Attachment | None", False),
    ("Optional[Union[discord.TextChannel, discord.ForumChannel]]", False),
])
def test_bridge_coercible_annotations(generator, annotation, expected):
    node = ast.parse(annotation, mode="eval").body
    assert generator._coercible(node) is expected


def test_a_new_callback_style_is_still_found(generator):
    source = '''
class Bot:
    def setup(self):
        def _add_help(*a, **k): pass
        deco_x = self.tree.command(name="xcmd", description="x")
        @deco_x
        async def x(interaction, count: int, who: discord.Member | None = None):
            pass
        _add_help(name="xcmd", description="d", long="l", category="General",
                  bot_bridge_safe=True)
'''
    manifest = generator.build_manifest(source)
    (cmd,) = manifest["commands"]
    assert cmd["name"] == "xcmd" and cmd["bridge_reachable"] is True
    assert [o["name"] for o in cmd["options"]] == ["count", "who"]


def test_summary_counts(generator, manifest):
    text = generator.summary(manifest)
    assert re.match(r"\d+ commands: \d+ user, \d+ moderator, \d+ admin\n", text)


# ------------------------------------------------------------ coverage ratchet
def test_every_command_has_coverage_or_a_deliberate_gap(by_name, coverage):
    commands = {n for n, c in by_name.items() if not c["group_root"]}
    covered = set(coverage["covered"])
    uncovered = coverage["uncovered"]
    assert len(uncovered) == len(set(uncovered)), "duplicate names in uncovered"
    missing = commands - covered - set(uncovered)
    assert not missing, (
        f"commands with no live scenario or mocked test: {sorted(missing)}. "
        "Add a test and list it under covered in tests/command_coverage.json "
        "(or, with a reason in the PR, under uncovered)."
    )
    both = covered & set(uncovered)
    assert not both, f"listed as covered and uncovered: {sorted(both)}"
    unknown = (covered | set(uncovered)) - commands
    assert not unknown, f"not slash commands (renamed or removed?): {sorted(unknown)}"


def test_covered_entries_point_at_real_tests(coverage):
    for name, entry in coverage["covered"].items():
        assert _entry_problem(entry) is None, f"{name}: {_entry_problem(entry)}"
        for ref in entry.get("mocked", []):
            assert _test_exists(ref), f"{name}: {ref} is not a test in this repo"


def _entry_problem(entry) -> str | None:
    """Why a ``covered`` entry is malformed, or None. ``live`` and ``mocked``
    must be lists of names: a bare "smoke" would read as five one-letter
    scenarios (PR 131 council)."""
    if not isinstance(entry, dict) or not set(entry) <= {"live", "mocked"}:
        return "an entry is an object with only live and mocked"
    lists = [entry.get("live", []), entry.get("mocked", [])]
    if not all(isinstance(v, list) and all(isinstance(x, str) and x for x in v) for v in lists):
        return "live and mocked must be lists of non-empty strings"
    if not any(lists):
        return "listed as covered with nothing covering it"
    return None


def _test_exists(ref: str) -> bool:
    """``tests/x.py::test_y`` or ``tests/x.py::TestClass::test_y`` names a real
    test function (read with ast, so a commented-out or empty name fails)."""
    path, *names = ref.split("::")
    file = (ROOT / path).resolve()
    tests_dir = (ROOT / "tests").resolve()
    # Only what pytest collects: a test_*.py or *_test.py module under
    # tests/, Test* classes, test* functions (PR 131 council).
    if (not names or not all(names) or not names[-1].startswith("test")
            or not file.is_file() or not file.is_relative_to(tests_dir)
            or not (file.name.startswith("test_") or file.name.endswith("_test.py"))
            or not all(part.startswith("Test") for part in names[:-1])):
        return False
    scope: list[ast.stmt] = ast.parse(file.read_text(encoding="utf-8")).body
    for part in names[:-1]:
        cls = next((n for n in scope if isinstance(n, ast.ClassDef) and n.name == part), None)
        if cls is None:
            return False
        scope = cls.body
    return any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == names[-1]
               for n in scope)


@pytest.mark.parametrize("entry, ok", [
    ({"live": ["smoke"]}, True),
    ({"mocked": ["tests/test_command_manifest.py::test_summary_counts"]}, True),
    ({"live": "smoke"}, False),
    ({"live": {"smoke": True}}, False),
    ({"live": [""]}, False),
    ({"live": [], "mocked": []}, False),
    ({"live": ["smoke"], "extra": []}, False),
    ("smoke", False),
])
def test_covered_entries_must_be_lists_of_names(entry, ok):
    assert (_entry_problem(entry) is None) is ok


@pytest.mark.parametrize("ref, expected", [
    ("tests/test_command_manifest.py::test_summary_counts", True),
    ("tests/test_command_manifest.py::", False),
    ("tests/test_command_manifest.py", False),
    ("tests/test_command_manifest.py::_test_exists", False),
    ("tests/test_command_manifest.py::test_no_such_test", False),
    ("tests/test_command_manifest.py::NoClass::test_summary_counts", False),
    ("tests/no_such_file.py::test_x", False),
    ("tests/conftest.py::test_x", False),
    ("Scripts/generate_command_manifest.py::test_x", False),
    (str(Path(__file__).resolve()) + "::test_summary_counts", True),
    ("tests/../Scripts/generate_command_manifest.py::main", False),
])
def test_mocked_references_must_name_a_real_test(ref, expected):
    assert _test_exists(ref) is expected


def test_admin_mode_skips_admin_commands_that_open_a_modal(by_name):
    """The bridge cannot open a modal (PR 139 council)."""
    assert by_name["news edit"]["tier"] == "admin"
    assert by_name["news edit"]["bridge_reachable_admin_mode"] is False


def test_opens_modal_ignores_nested_handlers():
    import ast
    from Scripts.generate_command_manifest import _opens_modal

    direct = ast.parse("async def f(i):\n    await i.response.send_modal(m)\n").body[0]
    nested = ast.parse(
        "async def f(i):\n"
        "    class M:\n"
        "        async def on_error(self, x):\n"
        "            await x.response.send_modal(m)\n"
        "    await i.response.send_message('ok')\n").body[0]
    assert _opens_modal(direct) is True
    assert _opens_modal(nested) is False


def test_opens_modal_follows_helper_calls():
    """A modal opened from a helper the callback calls counts too (#140)."""
    import ast
    from Scripts.generate_command_manifest import _opens_modal, function_index

    tree = ast.parse(
        "class Bot:\n"
        "    async def _ask(self, i):\n"
        "        await i.response.send_modal(m)\n"
        "    async def _deeper(self, i):\n"
        "        await self._ask(i)\n"
        "    async def _plain(self, i):\n"
        "        await i.response.send_message('ok')\n"
        "    def setup(self):\n"
        "        async def via_method(i):\n"
        "            await self._deeper(i)\n"
        "        async def via_function(i):\n"
        "            await open_form(i)\n"
        "        async def plain(i):\n"
        "            await self._plain(i)\n"
        "        async def recursive(i):\n"
        "            await recursive(i)\n"
        "async def open_form(i):\n"
        "    await i.response.send_modal(m)\n")
    index = function_index(tree)
    callbacks = {name: index[name][0] for name in ("via_method", "via_function", "plain", "recursive")}
    assert _opens_modal(callbacks["via_method"], index) is True
    assert _opens_modal(callbacks["via_function"], index) is True
    assert _opens_modal(callbacks["plain"], index) is False
    assert _opens_modal(callbacks["recursive"], index) is False
    # Without the index only the callback's own body is read.
    assert _opens_modal(callbacks["via_method"]) is False


# Read-only user commands with public replies opened to the bot command
# bridge (ops 154, step 4). The bridge posts every reply in its channel, so
# each was reviewed for a reply with nothing per-user and nothing from a
# private channel (see PR 169's body). Their storage calls are pinned to a
# reviewed list, followed through helpers, and each listed method is checked
# in app/storage.py for write SQL, so a new or renamed call fails here until
# someone reviews it.
READ_ONLY_BRIDGE_STORAGE = {
    "bbs contest_list": {"get_active_contests"},
    "eightball": set(),
    "llm models_capabilities": set(),
    "llm models_search": {"get_user_option"},
    "multi_llm guide": set(),
    "multi_llm list": {"get_multi_llm_config"},
    "news view": {"get_recent_news"},
    "plans": {"get_all_plans"},
    "privacy info": set(),
    "report labels": set(),
    "roll": set(),
    "time": set(),
}
# Kept off: their slash replies are private to the caller (own totals,
# streak, rank or roles), to moderators (draft polls, recurring contests,
# anti-spam settings), or can name private channels or restricted polls
# (the channel guide, /polls).
PRIVATE_REPLY_COMMANDS = {
    "stats", "bbs streaks", "bbs leaders", "role list", "channel guide", "polls",
    "poll list", "bbs_admin recurring_list", "antispam status",
}
_DB_CALLS = {"execute", "executemany", "executescript", "commit", "cursor",
             "get_connection", "_get_connection", "connect", "_connect", "transaction"}
_WRITE_SQL = re.compile(
    r"\bINSERT\s+(OR\s+\w+\s+)?INTO\b|\bREPLACE\s+INTO\b|\bUPDATE\s+\w+\s+SET\b|\bDELETE\s+FROM\b"
    r"|\b(CREATE|DROP|ALTER)\s+(TABLE|INDEX|TRIGGER|VIEW)\b|\bVACUUM\b", re.I)


def _reached(func, index, seen=None):
    """``func`` and every function it calls by name or as ``self.<name>``,
    transitively; every same-named function counts."""
    seen = seen if seen is not None else {}
    if id(func) in seen:
        return seen
    seen[id(func)] = func
    for node in ast.walk(func):
        if isinstance(node, ast.Call):
            name = None
            if isinstance(node.func, ast.Name):
                name = node.func.id
            elif (isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                  and node.func.value.id == "self"):
                name = node.func.attr
            for target in index.get(name, []) if name else []:
                _reached(target, index, seen)
    return seen


def _storage_uses(funcs) -> set[str]:
    """Methods read off anything named ``storage`` (``self.storage.x``,
    ``storage.x`` after an alias)."""
    used = set()
    for func in funcs:
        for node in ast.walk(func):
            if isinstance(node, ast.Attribute):
                base = node.value
                if ((isinstance(base, ast.Attribute) and base.attr == "storage")
                        or (isinstance(base, ast.Name) and base.id == "storage")):
                    used.add(node.attr)
    return used


def _db_access(funcs) -> list[str]:
    found = []
    for func in funcs:
        for node in ast.walk(func):
            if isinstance(node, ast.Attribute) and node.attr in _DB_CALLS:
                found.append(f"{func.name}: .{node.attr}")
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and _WRITE_SQL.search(node.value):
                found.append(f"{func.name}: SQL {node.value[:40]!r}")
    return found


@pytest.fixture(scope="module")
def bridge_ast(generator):
    tree = ast.parse((ROOT / "app" / "discord_client.py").read_text(encoding="utf-8"))
    return generator.command_functions(tree), generator.function_index(tree)


def test_read_only_bridge_commands_are_reachable(by_name):
    for name in READ_ONLY_BRIDGE_STORAGE:
        assert by_name[name]["bot_bridge_safe"] is True, name
        assert by_name[name]["bridge_reachable"] is True, name


def test_commands_with_private_replies_stay_off_the_bridge(by_name):
    for name in PRIVATE_REPLY_COMMANDS:
        assert by_name[name]["bot_bridge_safe"] is False, name


def test_read_only_bridge_commands_use_only_reviewed_storage_reads(bridge_ast):
    callbacks, index = bridge_ast
    for name, reviewed in READ_ONLY_BRIDGE_STORAGE.items():
        reached = list(_reached(callbacks[name], index).values())
        assert _storage_uses(reached) == reviewed, name
        assert _db_access(reached) == [], name


_WRITE_CALLS = {"commit", "executescript", "executemany"}


def _storage_writes(func, index) -> list[str]:
    """Write SQL or commit-style calls in ``func`` or anything it reaches."""
    found = []
    for reached in _reached(func, index).values():
        for node in ast.walk(reached):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and _WRITE_SQL.search(node.value):
                found.append(f"{reached.name}: {node.value[:60]!r}")
            if isinstance(node, ast.Attribute) and node.attr in _WRITE_CALLS:
                found.append(f"{reached.name}: .{node.attr}")
    return found


def test_reviewed_storage_reads_write_nothing(generator):
    tree = ast.parse((ROOT / "app" / "storage.py").read_text(encoding="utf-8"))
    index = generator.function_index(tree)
    for method in set().union(*READ_ONLY_BRIDGE_STORAGE.values()):
        assert method in index, method
        for func in index[method]:
            assert not _storage_writes(func, index), method


@pytest.mark.parametrize("body", [
    "await db.execute('INSERT INTO t (a) VALUES (?)', (1,))",
    "await db.execute('INSERT OR REPLACE INTO t (a) VALUES (?)', (1,))",
    "await db.execute('UPDATE t SET a = ?', (1,))",
    "await db.execute('DELETE FROM t WHERE a = ?', (1,))",
    "await db.execute('CREATE TABLE IF NOT EXISTS t (a)')",
    "await db.execute('VACUUM')",
    "await db.commit()",
    "await db.executemany('SELECT 1', [])",
    "await self._helper(db)",  # the write sits in a helper it calls
])
def test_the_write_check_flags_writes(generator, body):
    """Positive control: the check rejects each kind of write."""
    source = (
        "class S:\n"
        f"    async def reader(self, db):\n        {body}\n"
        "    async def _helper(self, db):\n        await db.execute('DELETE FROM t')\n"
    )
    index = generator.function_index(ast.parse(source))
    assert _storage_writes(index["reader"][0], index)


def test_the_write_check_passes_a_plain_read(generator):
    source = "class S:\n    async def reader(self, db):\n        await db.execute('SELECT a FROM t WHERE b = ?', (1,))\n"
    index = generator.function_index(ast.parse(source))
    assert not _storage_writes(index["reader"][0], index)


def test_the_write_check_flags_a_real_storage_write(generator):
    tree = ast.parse((ROOT / "app" / "storage.py").read_text(encoding="utf-8"))
    index = generator.function_index(tree)
    assert any(_storage_writes(func, index) for func in index["set_todays_fortune"])


def test_the_storage_check_catches_a_write(bridge_ast):
    """The tripwire for method discovery: /fortune caches today's fortune."""
    callbacks, index = bridge_ast
    assert "set_todays_fortune" in _storage_uses(_reached(callbacks["fortune"], index).values())
