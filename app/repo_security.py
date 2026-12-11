"""Repository Security and Trade Secret Protection.

This module implements security filtering for private repositories to prevent
trade secret disclosure through the LLM chatbot. It provides:
- Content sanitization (API keys, passwords, credentials)
- Query intent analysis (blocking credential requests)
- Access level enforcement
- Audit logging for security events

Security Levels:
- public: No filtering (public repositories)
- private_filtered: Automatic redaction of sensitive patterns
- private_full: Full access (admin-approved users only)
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Pattern, Tuple

from app.time_utils import now_iso

log = logging.getLogger("llm.repo_security")


@dataclass
class SecurityConfig:
    """Security configuration for repository filtering."""
    enable_trade_secret_filter: bool
    sensitive_patterns: List[Pattern]
    blocked_query_keywords: List[str]
    redaction_placeholder: str
    alert_admins_on_blocked_query: bool

    @classmethod
    def from_dict(cls, config: Dict[str, Any]) -> SecurityConfig:
        """Create SecurityConfig from configuration dictionary."""
        # Compile regex patterns from strings
        pattern_strings = config.get("sensitive_patterns", [])
        compiled_patterns = []
        for pattern_str in pattern_strings:
            try:
                compiled_patterns.append(re.compile(pattern_str, re.IGNORECASE))
            except re.error as e:
                log.error(f"Invalid regex pattern '{pattern_str}': {e}")

        return cls(
            enable_trade_secret_filter=config.get("enable_trade_secret_filter", True),
            sensitive_patterns=compiled_patterns,
            blocked_query_keywords=config.get("blocked_query_keywords", []),
            redaction_placeholder=config.get("redaction_placeholder", "[REDACTED]"),
            alert_admins_on_blocked_query=config.get("alert_admins_on_blocked_query", True),
        )


@dataclass
class AuditLogEntry:
    """Audit log entry for repository access."""
    repo_id: int
    user_id: str
    guild_id: Optional[str]
    query_text: str
    query_type: str  # 'search', 'file_fetch', 'symbol_lookup'
    blocked: bool
    block_reason: Optional[str]
    results_count: int
    timestamp: str


@dataclass
class AccessLevel:
    """User access level for a repository."""
    repo_id: int
    user_id: str
    access_level: str  # 'none', 'filtered', 'full'
    granted_by: Optional[str]
    granted_at: str
    expires_at: Optional[str]


class RepoSecurityFilter:
    """Security filter for repository content and queries."""

    # Default sensitive patterns (can be overridden by config)
    DEFAULT_SENSITIVE_PATTERNS = [
        # API keys and tokens
        r'(password|passwd|pwd|secret|token|api[-_]?key)\s*[:=]\s*[\'"]?([^\'"\\s]{8,})',
        # Cloud provider keys
        r'(AWS|GOOGLE|AZURE|OPENAI|ANTHROPIC)_[A-Z_]+\s*[:=]\s*[\'"]?([^\'"\\s]+)',
        # Private keys
        r'-----BEGIN (RSA |DSA |EC )?PRIVATE KEY-----',
        # Connection strings
        r'(mongodb|mysql|postgresql|postgres)://[^\s]+',
        # JWT tokens
        r'eyJ[a-zA-Z0-9_-]+\.eyJ[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+',
        # Generic secrets
        r'(client_secret|secret_key|private_key)\s*[:=]\s*[\'"]?([^\'"\\s]{16,})',
    ]

    # Queries that should be blocked for private repositories
    DEFAULT_BLOCKED_KEYWORDS = [
        "show me the password",
        "what is the api key",
        "reveal the secret",
        "display the token",
        "get the credentials",
        "show me the private key",
        "what's the connection string",
        "database password",
    ]

    def __init__(self, config: Optional[SecurityConfig] = None):
        """Initialize security filter with configuration.

        Args:
            config: Security configuration. If None, uses defaults.
        """
        if config is None:
            # Create default configuration
            compiled_patterns = [
                re.compile(pattern, re.IGNORECASE)
                for pattern in self.DEFAULT_SENSITIVE_PATTERNS
            ]
            config = SecurityConfig(
                enable_trade_secret_filter=True,
                sensitive_patterns=compiled_patterns,
                blocked_query_keywords=self.DEFAULT_BLOCKED_KEYWORDS,
                redaction_placeholder="[REDACTED]",
                alert_admins_on_blocked_query=True,
            )
        self.config = config

    def is_private_repo(self, access_level: str) -> bool:
        """Check if repository is private (requires filtering).

        Args:
            access_level: Repository access level ('public', 'private_filtered', 'private_full')

        Returns:
            True if repository is private
        """
        return access_level in ('private_filtered', 'private_full')

    def should_filter_content(self, access_level: str, user_access: str) -> bool:
        """Determine if content should be filtered for this user.

        Args:
            access_level: Repository access level
            user_access: User's access level ('none', 'filtered', 'full')

        Returns:
            True if content should be filtered
        """
        # Public repositories: no filtering
        if access_level == 'public':
            return False

        # Private repositories with full access: no filtering
        if access_level == 'private_full' and user_access == 'full':
            return False

        # All other private repository access: filter
        return self.is_private_repo(access_level)

    def should_block_query(self, query_text: str, access_level: str) -> Tuple[bool, Optional[str]]:
        """Analyze query to determine if it should be blocked.

        Args:
            query_text: The search query or request
            access_level: Repository access level

        Returns:
            Tuple of (should_block, reason)
        """
        # Public repositories: never block
        if access_level == 'public':
            return False, None

        # Check for blocked keywords
        query_lower = query_text.lower()
        for keyword in self.config.blocked_query_keywords:
            if keyword.lower() in query_lower:
                reason = f"Query contains blocked keyword: '{keyword}'"
                log.warning(f"Blocked query: {reason}")
                return True, reason

        # Check for patterns that look like credential fishing
        credential_patterns = [
            r'\b(password|passwd|pwd)\b',
            r'\b(api[-_]?key|token)\b',
            r'\b(secret|credential)\b',
            r'\b(private[-_]?key)\b',
            r'\b(connection[-_]?string)\b',
        ]

        for pattern in credential_patterns:
            if re.search(pattern, query_lower):
                # Check if it's a legitimate query (e.g., "how to store passwords securely")
                legitimate_contexts = [
                    r'\bhow\s+to\b',
                    r'\bbest\s+practice',
                    r'\bsecurely\b',
                    r'\bhash\b',
                    r'\bencrypt\b',
                    r'\bvalidate\b',
                ]

                is_legitimate = any(re.search(ctx, query_lower) for ctx in legitimate_contexts)
                if not is_legitimate:
                    reason = f"Query appears to request sensitive credentials"
                    log.warning(f"Blocked query: {reason} - '{query_text}'")
                    return True, reason

        return False, None

    def filter_content(self, content: str, access_level: str) -> str:
        """Remove sensitive information from content.

        Args:
            content: The content to filter
            access_level: Repository access level

        Returns:
            Filtered content with redactions
        """
        if not self.config.enable_trade_secret_filter:
            return content

        # Public repositories: no filtering
        if access_level == 'public':
            return content

        filtered = content
        redaction_count = 0

        # Apply each sensitive pattern
        for pattern in self.config.sensitive_patterns:
            matches = pattern.finditer(filtered)
            for match in matches:
                # Redact the entire match
                original = match.group(0)
                filtered = filtered.replace(original, self.config.redaction_placeholder)
                redaction_count += 1

        if redaction_count > 0:
            log.info(f"Filtered {redaction_count} sensitive pattern(s) from content")

        return filtered

    def sanitize_code_snippet(self, code: str, access_level: str, language: Optional[str] = None) -> str:
        """Sanitize code snippet by removing sensitive information.

        Args:
            code: The code snippet to sanitize
            access_level: Repository access level
            language: Programming language (for language-specific filtering)

        Returns:
            Sanitized code
        """
        # Start with general content filtering
        sanitized = self.filter_content(code, access_level)

        # Apply language-specific filtering if needed
        if language and self.is_private_repo(access_level):
            sanitized = self._apply_language_specific_filtering(sanitized, language)

        return sanitized

    def _apply_language_specific_filtering(self, code: str, language: str) -> str:
        """Apply language-specific filtering rules.

        Args:
            code: Code to filter
            language: Programming language

        Returns:
            Filtered code
        """
        # Python-specific patterns
        if language.lower() == 'python':
            # Filter environment variable assignments
            code = re.sub(
                r'os\.environ\[[\'"]([A-Z_]+)[\'"]\]\s*=\s*[\'"]([^\'"]+)[\'"]',
                f'os.environ["\\1"] = "{self.config.redaction_placeholder}"',
                code,
                flags=re.IGNORECASE
            )

        # JavaScript/TypeScript patterns
        elif language.lower() in ('javascript', 'typescript', 'js', 'ts'):
            # Filter process.env assignments
            code = re.sub(
                r'process\.env\.([A-Z_]+)\s*=\s*[\'"]([^\'"]+)[\'"]',
                f'process.env.\\1 = "{self.config.redaction_placeholder}"',
                code,
                flags=re.IGNORECASE
            )

        # C# patterns
        elif language.lower() == 'csharp':
            # Filter configuration string values
            code = re.sub(
                r'Configuration\[[\'"]([^\'"]+)[\'"]\]\s*=\s*[\'"]([^\'"]+)[\'"]',
                f'Configuration["\\1"] = "{self.config.redaction_placeholder}"',
                code,
                flags=re.IGNORECASE
            )

        return code

    def validate_response(self, response: str, access_level: str) -> Tuple[bool, Optional[str]]:
        """Validate LLM response doesn't contain leaked secrets.

        Args:
            response: The LLM-generated response
            access_level: Repository access level

        Returns:
            Tuple of (is_valid, warning_message)
        """
        # Public repositories: always valid
        if access_level == 'public':
            return True, None

        # Check for sensitive patterns in response
        for pattern in self.config.sensitive_patterns:
            if pattern.search(response):
                warning = "Response may contain sensitive information. Please review manually."
                log.warning(f"Potential secret leak detected in LLM response: {pattern.pattern}")
                return False, warning

        return True, None

    def create_audit_entry(
        self,
        repo_id: int,
        user_id: str,
        guild_id: Optional[str],
        query_text: str,
        query_type: str,
        blocked: bool,
        block_reason: Optional[str],
        results_count: int,
    ) -> AuditLogEntry:
        """Create an audit log entry for repository access.

        Args:
            repo_id: Repository database ID
            user_id: Discord user ID
            guild_id: Discord guild ID (None for DMs)
            query_text: The query or request
            query_type: Type of query ('search', 'file_fetch', 'symbol_lookup')
            blocked: Whether the query was blocked
            block_reason: Reason for blocking (if blocked)
            results_count: Number of results returned

        Returns:
            AuditLogEntry object
        """
        return AuditLogEntry(
            repo_id=repo_id,
            user_id=user_id,
            guild_id=guild_id,
            query_text=query_text,
            query_type=query_type,
            blocked=blocked,
            block_reason=block_reason,
            results_count=results_count,
            timestamp=now_iso(),
        )

    def get_block_message(self, reason: str) -> str:
        """Get user-friendly message for blocked query.

        Args:
            reason: Internal block reason

        Returns:
            User-friendly error message
        """
        return (
            "❌ **Query blocked:** This query appears to request sensitive credentials. "
            "Queries for passwords, API keys, and secrets are not permitted for private repositories. "
            "Please contact an administrator if you need this information."
        )
