"""Repository Configuration Parser.

Handles parsing and validation of .chatmaster.yaml configuration files
located in repository roots. This allows repository owners to define
security rules, exclusion patterns, and behavior customization.
"""
import fnmatch
import logging
import yaml
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Dict, Any

log = logging.getLogger("llm.repo_config")


class _ConfigRefused(Exception):
    """The config file was refused; the message is safe to log."""


class _ConfigLoader(yaml.SafeLoader):
    """SafeLoader that refuses a mapping with more than one ``<<`` merge key.

    PyYAML up to 6.0.4 applied every one; 6.0.5 silently keeps the last. A
    config that merges its ignore and redact lists from two sources would lose
    one of them without a word, so refuse it (load() then fails closed). One
    ``<<`` with a list of sources (``<<: [*a, *b]``) works in every release.
    """

    def flatten_mapping(self, node):
        merges = sum(key.tag == "tag:yaml.org,2002:merge" for key, _ in node.value)
        if merges > 1:
            raise _ConfigRefused("a mapping has more than one '<<' merge key")
        super().flatten_mapping(node)


@dataclass
class RepoConfig:
    """Repository configuration settings."""
    ignore_patterns: List[str] = field(default_factory=list)
    redact_patterns: List[str] = field(default_factory=list)
    strict_mode: bool = False
    
    def should_ignore(self, file_path: str) -> bool:
        """Check if a file path matches any ignore pattern."""
        return any(fnmatch.fnmatch(file_path, pattern) for pattern in self.ignore_patterns)

    def should_redact(self, file_path: str) -> bool:
        """Check if a file path matches any redact pattern."""
        return any(fnmatch.fnmatch(file_path, pattern) for pattern in self.redact_patterns)


class RepoConfigParser:
    """Parses and validates repository configuration files."""

    # .aiignore is line-based, not YAML; it is handled separately by
    # RepositoryKnowledge._load_repo_config, never by this parser.
    CONFIG_FILENAMES = [".chatmaster.yaml", ".chatmaster.yml"]

    # The config comes from the indexed repository's owner, so it is untrusted.
    # Before 6.0.5 PyYAML's int resolver was quadratic in the colon groups of a
    # sexagesimal scalar (SNYK-PYTHON-PYYAML-23352466): 64 KiB parsed in ~0.2 s,
    # 256 KiB in ~3 s. The requirements floor has the fix; the cap stays as
    # defence in depth. A real config is well under 1 KiB. Larger files are
    # refused before parsing and fail closed.
    MAX_CONFIG_BYTES = 64 * 1024

    @classmethod
    def load(cls, repo_root: Path) -> RepoConfig:
        """Load configuration from repository root.
        
        If no config file is found, returns default configuration.
        """
        config_path = cls._find_config_file(repo_root)
        if not config_path:
            return RepoConfig()

        try:
            # A symlink could point outside the checkout, at a host file the
            # bot can read; never follow it.
            if config_path.is_symlink():
                raise _ConfigRefused("it is a symlink")
            # Read at most one byte past the cap: the size check then holds
            # even if the file changes after any stat() would have run.
            with open(config_path, 'rb') as f:
                raw = f.read(cls.MAX_CONFIG_BYTES + 1)
            if len(raw) > cls.MAX_CONFIG_BYTES:
                raise _ConfigRefused(
                    f"it exceeds the {cls.MAX_CONFIG_BYTES}-byte limit"
                )
            # A SafeLoader subclass, so as safe as yaml.safe_load
            data = yaml.load(raw.decode('utf-8'), Loader=_ConfigLoader) or {}

            return cls._parse_config_data(data)
        except Exception as e:
            # The repo shipped a config we cannot read; its security rules are
            # unknown, so fail closed rather than index with no protections.
            # Parser errors quote the offending source line, so log only
            # their type.
            reason = str(e) if isinstance(e, _ConfigRefused) else type(e).__name__
            log.warning(
                f"Failed to parse {config_path.name}: {reason}; failing closed (all files ignored)"
            )
            return RepoConfig(ignore_patterns=["*"], strict_mode=True)

    @classmethod
    def _find_config_file(cls, repo_root: Path) -> Optional[Path]:
        """Find the first existing configuration file."""
        for filename in cls.CONFIG_FILENAMES:
            path = repo_root / filename
            # is_symlink() first: a symlink is "found" (and refused by load)
            # even when its target is missing or not a regular file.
            if path.is_symlink() or path.is_file():
                return path
        return None

    @classmethod
    def _parse_config_data(cls, data: Dict[str, Any]) -> RepoConfig:
        """Parse dictionary data into RepoConfig object."""
        security = data.get('security', {})
        if not isinstance(security, dict):
            log.warning("Invalid 'security' section in repo config; failing closed")
            return RepoConfig(ignore_patterns=["*"], strict_mode=True)

        strict = bool(security.get('strict_mode', False))

        ignore = security.get('ignore', [])
        redact = security.get('redact', [])
        if not isinstance(ignore, list) or not isinstance(redact, list):
            # strict_mode: a malformed rule list means the declared protections
            # cannot be applied, so refuse to index instead of ignoring them.
            if strict:
                log.warning(
                    "Invalid 'security.ignore'/'security.redact' in strict-mode repo config; failing closed"
                )
                return RepoConfig(ignore_patterns=["*"], strict_mode=True)
            ignore = ignore if isinstance(ignore, list) else []
            redact = redact if isinstance(redact, list) else []

        return RepoConfig(
            ignore_patterns=[str(p) for p in ignore],
            redact_patterns=[str(p) for p in redact],
            strict_mode=strict
        )
