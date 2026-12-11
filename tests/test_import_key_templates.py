"""Tests for Scripts/import_key_templates.py input format handling."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

_MODULE_PATH = Path(__file__).resolve().parent.parent / "Scripts" / "import_key_templates.py"
_spec = importlib.util.spec_from_file_location("import_key_templates", _MODULE_PATH)
assert _spec is not None and _spec.loader is not None
_module = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _module
_spec.loader.exec_module(_module)

TEMPLATES = [
    {"key": "ansi", "description": "Allows uploading ANSI art", "uses": 0, "minutes": 0},
    {"key": "vip", "description": "VIP access key", "uses": 5, "minutes": 60},
]


@pytest.mark.asyncio
async def test_import_top_level_list(tmp_path, capsys):
    file_path = tmp_path / "templates.json"
    file_path.write_text(json.dumps(TEMPLATES), encoding="utf-8")

    await _module.import_templates(str(file_path), db_path=str(tmp_path / "test.sqlite3"))

    out = capsys.readouterr().out
    assert "ansi" in out
    assert "vip" in out
    assert "Unknown" in out


@pytest.mark.asyncio
async def test_import_mapping_with_metadata(tmp_path, capsys):
    file_path = tmp_path / "templates.json"
    file_path.write_text(
        json.dumps(
            {
                "name": "My Templates",
                "description": "Test set",
                "templates": TEMPLATES,
            }
        ),
        encoding="utf-8",
    )

    await _module.import_templates(str(file_path), db_path=str(tmp_path / "test.sqlite3"))

    out = capsys.readouterr().out
    assert "My Templates" in out
    assert "Test set" in out
    assert "ansi" in out
