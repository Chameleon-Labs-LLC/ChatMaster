"""The bot knows its version (issue #69)."""
from pathlib import Path

from app import version


def test_version_matches_the_version_file():
    root = Path(__file__).resolve().parents[1]
    assert version.VERSION == (root / "VERSION").read_text(encoding="utf-8").strip()
    assert version.VERSION != "unknown"


def test_missing_or_empty_file_reads_as_unknown(tmp_path):
    assert version.read_version(tmp_path / "nope") == "unknown"
    empty = tmp_path / "VERSION"
    empty.write_text("  \n", encoding="utf-8")
    assert version.read_version(empty) == "unknown"


def test_the_bot_tells_the_model_and_time_shows_it():
    src = (Path(__file__).resolve().parents[1] / "app" / "discord_client.py").read_text(encoding="utf-8")
    assert "running ChatMaster version {CHATMASTER_VERSION}" in src
    assert "**Version:** ChatMaster v{CHATMASTER_VERSION}" in src


def test_docker_image_ships_the_version_file():
    dockerfile = (Path(__file__).resolve().parents[1] / "Scripts" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY VERSION ." in dockerfile
