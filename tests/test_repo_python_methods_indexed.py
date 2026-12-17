"""Python class methods are stored as symbol rows (ChatMaster-ops issue 152).

The parser nests a class's methods under its "methods" key; the writer used
to insert only the top-level entries, so a class with many methods counted
as one symbol and list_symbols never showed its methods."""
import aiosqlite
import pytest

from app.repo_cache import RepoCacheManager
from app.repo_knowledge import RepositoryKnowledge, _flatten_symbols
from tests.test_repo_path_safety import REPO_SCHEMA

SOURCE = '''
def top():
    pass


class Greeter:
    """Says hello."""

    def hello(self, name):
        """Greet someone."""
        return name

    async def wait(self):
        pass
'''


@pytest.fixture
async def knowledge(tmp_path):
    db = await aiosqlite.connect(":memory:")
    await db.executescript(REPO_SCHEMA)
    cache = RepoCacheManager(cache_dir=str(tmp_path / ".repo_cache"))
    rk = RepositoryKnowledge(
        db, cache, clone_dir=str(tmp_path / ".repo_cache" / "clones")
    )
    try:
        yield rk
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_indexing_python_file_stores_methods(knowledge):
    clone_path = knowledge.clone_dir / "owner" / "repo"
    clone_path.mkdir(parents=True)
    (clone_path / "greet.py").write_text(SOURCE)

    file_count, symbol_count = await knowledge._index_files_and_symbols(
        1, clone_path, "full"
    )
    assert file_count == 1

    cursor = await knowledge.db.execute(
        "SELECT symbol_type, symbol_name, qualified_name, signature, docstring "
        "FROM repo_symbols ORDER BY line_start"
    )
    rows = await cursor.fetchall()
    assert [(r[0], r[2]) for r in rows] == [
        ("function", "top"),
        ("class", "Greeter"),
        ("method", "Greeter.hello"),
        ("method", "Greeter.wait"),
    ]
    hello = rows[2]
    assert hello[1] == "hello"
    assert hello[3] == "def hello(self, name)"
    assert hello[4] == "Greet someone."
    assert symbol_count == 4


def test_flatten_symbols_keeps_order_and_drops_nesting():
    cls = {"type": "class", "name": "C", "methods": [{"type": "method", "name": "m"}]}
    fn = {"type": "function", "name": "f"}
    flat = _flatten_symbols([cls, fn])
    assert [s["name"] for s in flat] == ["C", "m", "f"]
    assert "methods" not in flat[0]
    # The parser's output is not modified
    assert cls["methods"] == [{"type": "method", "name": "m"}]
