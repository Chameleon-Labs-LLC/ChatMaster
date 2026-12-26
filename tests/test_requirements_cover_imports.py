"""Every required third-party import in app/ must be declared in requirements.in.

requirements.txt is the generated lock and lists transitive packages too, so
a direct import that only arrives through another package would pass there,
then break when a relock drops that package (#134).

An import outside any ``try`` block is required: if the package is missing,
the module fails to import. numpy was such an import with no requirement, so
production ran without it and semantic search stayed disabled. Imports inside
a ``try`` block (weasyprint, reportlab, google.auth) are optional by design.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Import name -> distribution name, where they differ.
IMPORT_TO_DIST = {
    "discord": "discord.py",
    "yaml": "PyYAML",
    "dotenv": "python-dotenv",
}


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _required_dists() -> set[str]:
    dists = set()
    for line in (ROOT / "requirements.in").read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        match = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", line)
        if match:
            dists.add(_normalize(match.group(0)))
    return dists


_IMPORT_ERRORS = {"ImportError", "ModuleNotFoundError", "Exception", "BaseException"}


def _catches_import_error(handler: ast.ExceptHandler) -> bool:
    """True for a bare ``except:`` or one naming ImportError or a base of it."""
    if handler.type is None:
        return True
    types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(isinstance(t, ast.Name) and t.id in _IMPORT_ERRORS for t in types)


def _unguarded_imports(tree: ast.AST) -> set[str]:
    """Top-level names of imports a missing package would break.

    Only the body of a ``try`` whose handlers catch ImportError counts as
    guarded; its ``except``, ``else`` and ``finally`` blocks do not.
    """
    found: set[str] = set()

    def visit(node: ast.AST, guarded: bool) -> None:
        if isinstance(node, ast.Import) and not guarded:
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not guarded:
            if node.level == 0 and node.module:
                found.add(node.module.split(".")[0])
        if isinstance(node, (ast.Try, getattr(ast, "TryStar", ast.Try))):
            body_guarded = guarded or any(_catches_import_error(h) for h in node.handlers)
            for child in node.body:
                visit(child, body_guarded)
            for child in [*node.handlers, *node.orelse, *node.finalbody]:
                visit(child, guarded)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, guarded)

    visit(tree, False)
    return found


def _third_party_requirements() -> dict[str, list[str]]:
    needed: dict[str, list[str]] = {}
    for path in sorted((ROOT / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for name in _unguarded_imports(tree):
            if name in sys.stdlib_module_names or name in {"app", "__future__"}:
                continue
            needed.setdefault(name, []).append(path.relative_to(ROOT).as_posix())
    return needed


def test_unguarded_third_party_imports_are_in_requirements():
    required = _required_dists()
    missing = {
        name: files
        for name, files in _third_party_requirements().items()
        if _normalize(IMPORT_TO_DIST.get(name, name)) not in required
    }
    assert not missing, f"imported in app/ but missing from requirements.in: {missing}"


def test_numpy_is_required():
    assert "numpy" in _required_dists()


def test_guarded_import_is_optional():
    tree = ast.parse("try:\n    import weasyprint\nexcept ImportError:\n    pass\nimport numpy\n")
    assert _unguarded_imports(tree) == {"numpy"}


def test_only_an_import_error_guard_makes_an_import_optional():
    tree = ast.parse(
        "try:\n    import a_guarded\nexcept (ValueError, ModuleNotFoundError):\n    import b_fallback\n"
        "else:\n    import c_else\nfinally:\n    import d_finally\n"
        "try:\n    import e_wrong_guard\nexcept KeyError:\n    pass\n"
    )
    assert _unguarded_imports(tree) == {"b_fallback", "c_else", "d_finally", "e_wrong_guard"}
