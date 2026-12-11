"""Tests for repository path safety and indexing filters.

Covers validation of owner/repo components, clone-path containment,
symlink escape rejection, repository-relative hidden-file filtering,
and line-based .aiignore parsing.
"""
import os

import aiosqlite
import pytest

from app.repo_cache import RepoCacheManager
from app.repo_knowledge import RepositoryKnowledge, validate_repo_components


@pytest.mark.parametrize(
    "owner,repo",
    [
        ("lelandg", "ChatMaster"),
        ("Chameleon-Labs-LLC", "model-registry-client"),
        ("o", "repo.git"),
        ("a1", "b_c-d.e"),
    ],
)
def test_validate_repo_components_accepts_valid_names(owner, repo):
    validate_repo_components(owner, repo)


@pytest.mark.parametrize(
    "owner,repo",
    [
        ("..", "evil"),
        ("owner", ".."),
        ("owner", "."),
        ("owner", "..."),
        ("-leading", "repo"),
        ("owner", "re/po"),
        ("own er", "repo"),
        ("", "repo"),
        ("owner", ""),
        ("owner", "re\\po"),
    ],
)
def test_validate_repo_components_rejects_invalid_names(owner, repo):
    with pytest.raises(ValueError):
        validate_repo_components(owner, repo)


REPO_SCHEMA = """
CREATE TABLE repo_files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo_id INTEGER,
    file_path TEXT,
    file_type TEXT,
    language TEXT,
    content_hash TEXT,
    line_count INTEGER,
    indexed_at TEXT,
    UNIQUE (repo_id, file_path)
);
CREATE TABLE repo_symbols (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id INTEGER,
    symbol_type TEXT,
    symbol_name TEXT,
    qualified_name TEXT,
    line_start INTEGER,
    line_end INTEGER,
    signature TEXT,
    docstring TEXT
);
"""


@pytest.fixture
async def knowledge(tmp_path):
    db = await aiosqlite.connect(":memory:")
    await db.executescript(REPO_SCHEMA)
    cache = RepoCacheManager(cache_dir=str(tmp_path / ".repo_cache"))
    rk = RepositoryKnowledge(
        db,
        cache,
        clone_dir=str(tmp_path / ".repo_cache" / "clones"),
    )
    try:
        yield rk
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_parse_repo_url_rejects_traversal(knowledge):
    for bad in ("../evil", "https://github.com/../evil", "owner/../../etc"):
        with pytest.raises(ValueError):
            knowledge._parse_repo_url(bad)


@pytest.mark.asyncio
async def test_parse_repo_url_accepts_valid_forms(knowledge):
    assert knowledge._parse_repo_url("owner/repo") == ("owner", "repo")
    assert knowledge._parse_repo_url("https://github.com/owner/repo.git") == (
        "owner",
        "repo",
    )


@pytest.mark.asyncio
async def test_safe_clone_path_stays_under_root(knowledge):
    path = knowledge._safe_clone_path("owner", "repo")
    assert path.resolve().is_relative_to(knowledge.clone_dir.resolve())
    with pytest.raises(ValueError):
        knowledge._safe_clone_path("..", "repo")


@pytest.mark.asyncio
async def test_indexing_under_dotted_clone_root_indexes_files(knowledge, tmp_path):
    clone_path = knowledge.clone_dir / "owner" / "repo"
    clone_path.mkdir(parents=True)
    (clone_path / "main.py").write_text("def hello():\n    pass\n")
    (clone_path / ".hidden.py").write_text("secret = 1\n")
    hidden_dir = clone_path / ".github"
    hidden_dir.mkdir()
    (hidden_dir / "workflow.py").write_text("x = 1\n")

    file_count, _ = await knowledge._index_files_and_symbols(
        1, clone_path, "structure_only"
    )
    assert file_count == 1

    cursor = await knowledge.db.execute("SELECT file_path FROM repo_files")
    rows = [row[0] for row in await cursor.fetchall()]
    assert rows == ["main.py"]


@pytest.mark.asyncio
@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks unavailable")
async def test_indexing_skips_symlink_escaping_repo(knowledge, tmp_path):
    outside = tmp_path / "outside.py"
    outside.write_text("secret = 'outside'\n")

    clone_path = knowledge.clone_dir / "owner" / "repo"
    clone_path.mkdir(parents=True)
    (clone_path / "inside.py").write_text("x = 1\n")
    try:
        os.symlink(outside, clone_path / "escape.py")
    except OSError:
        pytest.skip("cannot create symlinks on this filesystem")

    file_count, _ = await knowledge._index_files_and_symbols(
        1, clone_path, "structure_only"
    )
    assert file_count == 1

    cursor = await knowledge.db.execute("SELECT file_path FROM repo_files")
    rows = [row[0] for row in await cursor.fetchall()]
    assert rows == ["inside.py"]


@pytest.mark.asyncio
async def test_aiignore_parsed_line_based(knowledge):
    clone_path = knowledge.clone_dir / "owner" / "repo"
    clone_path.mkdir(parents=True)
    (clone_path / ".aiignore").write_text(
        "# comment line\n"
        "\n"
        "*.secret\n"
        "vendor/*\n"
    )

    config = knowledge._load_repo_config(clone_path)
    assert config.ignore_patterns == ["*.secret", "vendor/*"]
    assert config.should_ignore("keys.secret")
    assert config.should_ignore("vendor/lib.py")
    assert not config.should_ignore("main.py")


@pytest.mark.asyncio
async def test_aiignore_patterns_applied_during_indexing(knowledge):
    clone_path = knowledge.clone_dir / "owner" / "repo"
    clone_path.mkdir(parents=True)
    (clone_path / ".aiignore").write_text("ignored.py\n")
    (clone_path / "ignored.py").write_text("x = 1\n")
    (clone_path / "kept.py").write_text("y = 2\n")

    file_count, _ = await knowledge._index_files_and_symbols(
        1, clone_path, "structure_only"
    )
    assert file_count == 1

    cursor = await knowledge.db.execute("SELECT file_path FROM repo_files")
    rows = [row[0] for row in await cursor.fetchall()]
    assert rows == ["kept.py"]
