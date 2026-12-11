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

    @classmethod
    def load(cls, repo_root: Path) -> RepoConfig:
        """Load configuration from repository root.
        
        If no config file is found, returns default configuration.
        """
        config_path = cls._find_config_file(repo_root)
        if not config_path:
            return RepoConfig()

        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                # Use safe_load for security
                data = yaml.safe_load(f) or {}

            return cls._parse_config_data(data)
        except Exception as e:
            # The repo shipped a config we cannot read; its security rules are
            # unknown, so fail closed rather than index with no protections.
            log.warning(
                f"Failed to parse {config_path.name}: {e}; failing closed (all files ignored)"
            )
            return RepoConfig(ignore_patterns=["*"], strict_mode=True)

    @classmethod
    def _find_config_file(cls, repo_root: Path) -> Optional[Path]:
        """Find the first existing configuration file."""
        for filename in cls.CONFIG_FILENAMES:
            path = repo_root / filename
            if path.exists() and path.is_file():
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
