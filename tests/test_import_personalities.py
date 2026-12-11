"""Round-trip tests for Scripts/import_personalities.py.

Regression: export unpacked an 8-field tuple from Storage.get_personality,
which returns 11 fields, so any non-empty export raised ValueError; import
and update also dropped search_method/enable_search/enable_tools.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from app.storage import Storage

_MODULE_PATH = Path(__file__).resolve().parent.parent / "Scripts" / "import_personalities.py"
_spec = importlib.util.spec_from_file_location("import_personalities", _MODULE_PATH)
_module = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _module
_spec.loader.exec_module(_module)


async def _seed_personality(db_path: str) -> None:
    storage = Storage(db_path)
    await storage.init()
    await storage.create_personality(
        name="Roundtrip",
        system_prompt="You are a round-trip test personality.",
        created_by=1,
        description="Round-trip description",
        model_override="claude-opus-4-6",
        temperature=0.3,
        search_method="web",
        enable_search=True,
        enable_tools=False,
    )
    await storage.close_all_connections()


@pytest.mark.asyncio
async def test_export_includes_all_current_fields(tmp_path):
    db_path = str(tmp_path / "source.sqlite3")
    await _seed_personality(db_path)

    export_path = tmp_path / "export.json"
    await _module.export_personalities(str(export_path), db_path=db_path)

    data = json.loads(export_path.read_text(encoding="utf-8"))
    assert len(data["personalities"]) == 1
    entry = data["personalities"][0]
    assert entry == {
        "name": "Roundtrip",
        "description": "Round-trip description",
        "system_prompt": "You are a round-trip test personality.",
        "model_override": "claude-opus-4-6",
        "temperature": 0.3,
        "search_method": "web",
        "enable_search": True,
        "enable_tools": False,
    }


@pytest.mark.asyncio
async def test_export_import_round_trip_preserves_fields(tmp_path):
    source_db = str(tmp_path / "source.sqlite3")
    await _seed_personality(source_db)

    export_path = tmp_path / "export.json"
    await _module.export_personalities(str(export_path), db_path=source_db)

    target_db = str(tmp_path / "target.sqlite3")
    await _module.import_personalities(str(export_path), db_path=target_db)

    storage = Storage(target_db)
    await storage.init()
    row = await storage.get_personality_by_name("Roundtrip")
    await storage.close_all_connections()

    assert row is not None
    record = _module.PersonalityRecord(*row)
    assert record.name == "Roundtrip"
    assert record.description == "Round-trip description"
    assert record.system_prompt == "You are a round-trip test personality."
    assert record.model_override == "claude-opus-4-6"
    assert record.temperature == 0.3
    assert record.search_method == "web"
    assert record.enable_search is True
    assert record.enable_tools is False


@pytest.mark.asyncio
async def test_update_existing_applies_search_and_tool_fields(tmp_path):
    db_path = str(tmp_path / "update.sqlite3")
    storage = Storage(db_path)
    await storage.init()
    await storage.create_personality(
        name="Roundtrip",
        system_prompt="Old prompt.",
        created_by=1,
    )
    await storage.close_all_connections()

    import_path = tmp_path / "update.json"
    import_path.write_text(
        json.dumps(
            {
                "name": "Roundtrip",
                "system_prompt": "New prompt.",
                "search_method": "web",
                "enable_search": True,
                "enable_tools": False,
            }
        ),
        encoding="utf-8",
    )
    await _module.import_personalities(str(import_path), db_path=db_path, update_existing=True)

    storage = Storage(db_path)
    await storage.init()
    row = await storage.get_personality_by_name("Roundtrip")
    await storage.close_all_connections()

    assert row is not None
    record = _module.PersonalityRecord(*row)
    assert record.system_prompt == "New prompt."
    assert record.search_method == "web"
    assert record.enable_search is True
    assert record.enable_tools is False
