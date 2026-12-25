"""RepoConfigParser: size cap on third-party `.chatmaster.yaml` files.

A repository's `.chatmaster.yaml` is written by whoever owns that repository,
so it is untrusted input. Before 6.0.5 PyYAML's int resolver was quadratic in
the number of colon-separated groups of a sexagesimal scalar
(SNYK-PYTHON-PYYAML-23352466), so an oversized file could hold the GIL for
minutes while the bot indexes the repository. The parser refuses files above
the cap and fails closed, like any other unreadable config.
"""
import logging
from pathlib import Path

import pytest

from app.repo_config_parser import RepoConfigParser


def _write(root: Path, text: str, name: str = ".chatmaster.yaml") -> None:
    # Bytes, so Windows newline translation cannot change the file's size.
    (root / name).write_bytes(text.encode("utf-8"))


def test_normal_config_is_parsed(tmp_path):
    _write(tmp_path, "security:\n  ignore: ['*.env']\n  redact: ['secrets/*']\n")

    cfg = RepoConfigParser.load(tmp_path)

    assert cfg.ignore_patterns == ["*.env"]
    assert cfg.redact_patterns == ["secrets/*"]
    assert cfg.strict_mode is False


def test_config_at_the_cap_is_still_parsed(tmp_path):
    head = "security:\n  ignore: ['*.env']\n"
    pad = "#" * (RepoConfigParser.MAX_CONFIG_BYTES - len(head) - 1) + "\n"
    _write(tmp_path, head + pad)
    assert (tmp_path / ".chatmaster.yaml").stat().st_size == RepoConfigParser.MAX_CONFIG_BYTES

    cfg = RepoConfigParser.load(tmp_path)

    assert cfg.ignore_patterns == ["*.env"]


def test_oversized_config_fails_closed_without_parsing(tmp_path, monkeypatch):
    # The quadratic sexagesimal scalar from the advisory, past the cap.
    groups = RepoConfigParser.MAX_CONFIG_BYTES // 2 + 1
    _write(tmp_path, "a: " + ":".join(["1"] * groups) + "\n")

    # load() catches every exception, so a raising sentinel would be
    # swallowed; count calls and assert afterwards instead.
    calls = []
    monkeypatch.setattr(
        "app.repo_config_parser.yaml.load", lambda *a, **k: calls.append(a) or {}
    )

    cfg = RepoConfigParser.load(tmp_path)

    assert calls == []
    assert cfg.ignore_patterns == ["*"]
    assert cfg.strict_mode is True
    assert cfg.should_ignore("README.md")


def test_long_sexagesimal_scalar_under_the_cap_fails_closed(tmp_path):
    # PyYAML 6.0.5 refuses more than 1000 places; this fails on 6.0.4, which
    # parses them, so it also guards the requirements floor.
    _write(tmp_path, "a: " + ":".join(["1"] * 2000) + "\n")

    cfg = RepoConfigParser.load(tmp_path)

    assert cfg.ignore_patterns == ["*"]
    assert cfg.strict_mode is True


_MERGE_SOURCES = "x-a: &a {ignore: ['*.env']}\nx-b: &b {redact: ['secrets/*']}\n"


def test_repeated_merge_keys_fail_closed(tmp_path):
    # PyYAML 6.0.5 would keep only *b and silently drop the ignore list.
    _write(tmp_path, _MERGE_SOURCES + "security:\n  <<: *a\n  <<: *b\n")

    cfg = RepoConfigParser.load(tmp_path)

    assert cfg.ignore_patterns == ["*"]
    assert cfg.strict_mode is True


def test_one_merge_key_with_several_sources_is_parsed(tmp_path):
    _write(tmp_path, _MERGE_SOURCES + "security:\n  <<: [*a, *b]\n")

    cfg = RepoConfigParser.load(tmp_path)

    assert cfg.ignore_patterns == ["*.env"]
    assert cfg.redact_patterns == ["secrets/*"]


def test_first_merge_source_wins_for_a_shared_key(tmp_path):
    # The YAML merge rule, and what every PyYAML release does except 6.0.4,
    # where the last source won.
    _write(
        tmp_path,
        "x-a: &a {ignore: ['first/*']}\nx-b: &b {ignore: ['second/*']}\n"
        "security:\n  <<: [*a, *b]\n",
    )

    cfg = RepoConfigParser.load(tmp_path)

    assert cfg.ignore_patterns == ["first/*"]


def test_oversized_yml_variant_also_fails_closed(tmp_path):
    _write(tmp_path, "#" * (RepoConfigParser.MAX_CONFIG_BYTES + 1), name=".chatmaster.yml")

    cfg = RepoConfigParser.load(tmp_path)

    assert cfg.ignore_patterns == ["*"]
    assert cfg.strict_mode is True


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available here")


def test_symlinked_config_is_refused_without_reading_target(tmp_path, monkeypatch):
    outside = tmp_path / "outside.yaml"
    outside.write_bytes(b"security:\n  ignore: []\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    _symlink_or_skip(repo / ".chatmaster.yaml", outside)
    calls = []
    monkeypatch.setattr(
        "app.repo_config_parser.yaml.load", lambda *a, **k: calls.append(a) or {}
    )

    cfg = RepoConfigParser.load(repo)

    assert calls == []
    assert cfg.ignore_patterns == ["*"]
    assert cfg.strict_mode is True


def test_dangling_symlinked_config_still_fails_closed(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _symlink_or_skip(repo / ".chatmaster.yaml", tmp_path / "missing.yaml")

    cfg = RepoConfigParser.load(repo)

    assert cfg.ignore_patterns == ["*"]


def test_symlinked_aiignore_fails_closed(tmp_path):
    from app.repo_knowledge import RepositoryKnowledge

    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"secret-looking-line\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    _symlink_or_skip(repo / ".aiignore", outside)

    rk = object.__new__(RepositoryKnowledge)
    cfg = rk._load_repo_config(repo)

    assert cfg.ignore_patterns == ["*"]
    assert cfg.strict_mode is True


def test_aiignore_is_parsed(tmp_path):
    from app.repo_knowledge import RepositoryKnowledge

    (tmp_path / ".aiignore").write_bytes(b"# comment\n*.env\n\nsecrets/*\n")
    cfg = object.__new__(RepositoryKnowledge)._load_repo_config(tmp_path)

    assert cfg.ignore_patterns == ["*.env", "secrets/*"]


def test_oversized_aiignore_fails_closed(tmp_path):
    from app.repo_knowledge import RepositoryKnowledge

    (tmp_path / ".aiignore").write_bytes(b"a\n" * (RepoConfigParser.MAX_CONFIG_BYTES // 2 + 1))
    cfg = object.__new__(RepositoryKnowledge)._load_repo_config(tmp_path)

    assert cfg.ignore_patterns == ["*"]
    assert cfg.strict_mode is True


def test_unreadable_aiignore_fails_closed(tmp_path, monkeypatch):
    import builtins

    from app.repo_knowledge import RepositoryKnowledge

    (tmp_path / ".aiignore").write_bytes(b"*.env\n")
    real_open = builtins.open

    def _open(path, *a, **k):
        if str(path).endswith(".aiignore"):
            raise PermissionError("denied")
        return real_open(path, *a, **k)

    monkeypatch.setattr(builtins, "open", _open)
    cfg = object.__new__(RepositoryKnowledge)._load_repo_config(tmp_path)

    assert cfg.ignore_patterns == ["*"]
    assert cfg.strict_mode is True


def test_parse_error_log_does_not_quote_file_content(tmp_path, caplog):
    secret_line = "TOKEN_VALUE_should_not_be_logged: [unclosed"
    _write(tmp_path, secret_line + "\n")

    with caplog.at_level(logging.WARNING, logger="llm.repo_config"):
        cfg = RepoConfigParser.load(tmp_path)

    assert cfg.ignore_patterns == ["*"]
    assert "TOKEN_VALUE_should_not_be_logged" not in caplog.text
    assert "failing closed" in caplog.text
