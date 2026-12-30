from __future__ import annotations
from dataclasses import dataclass, field
from pathlib import Path
import logging
from typing import Any
import math
import os, yaml

from app.model_registry import resolve


def _optional_id(value: Any) -> int:
    """A Discord id from config, or 0 for none. Unset, null, 0, "0", "" and a
    whitespace-only string all mean none; a string is stripped first, so a
    blank value cannot stop startup (ops #147). Text that is not a whole
    number still raises, naming the value."""
    if value is None or isinstance(value, bool):
        return 0
    if isinstance(value, str):
        value = value.strip()
        if not value:
            return 0
    return int(value)


VALID_COMMAND_SCOPES = ("guild", "global")


def command_scope_problem(scope: Any, guild_id: Any) -> str | None:
    """Why this command scope and guild id cannot be used, or None.

    A server-only bot must never be published to every server by a config
    slip, so guild scope without a guild id is an error, not a quiet
    fallback to global (public issue 48)."""
    normalized = str(scope or "guild").strip().lower()
    if normalized not in VALID_COMMAND_SCOPES:
        return (f"discord.command_scope {scope!r} is not 'guild' or 'global'; "
                "refusing to start rather than publish commands to every server")
    if normalized == "guild" and not guild_id:
        return ("discord.command_scope is 'guild' but discord.guild_id is not set; "
                "set discord.guild_id, or set command_scope: global "
                "(or start with --scope global) to publish commands to every server")
    return None


def _report_categories(value: Any) -> list[str]:
    """``create_for_categories`` as a list. The retired "other" is read as
    "suggestion" (general feedback is filed as one now), as project rows are."""
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    for item in value:
        key = "suggestion" if item == "other" else item
        if isinstance(key, str) and key not in out:
            out.append(key)
    return out


def _probability_or_nan(value: object) -> float:
    """``public_max_probability`` as a float. A bool (YAML ``true`` is not
    1.0), a non-number or a value that cannot be converted becomes NaN, which
    the report decision treats as ``bad_threshold`` and startup logs as an
    ERROR; it never raises."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return float("nan")
    try:
        return float(value)
    except (OverflowError, ValueError):
        return float("nan")


log = logging.getLogger(__name__)

_DEFAULT_DECISION_TIMEOUT_S = 8.0


def _decision_timeout(value: object) -> float:
    """``decision_model.timeout_s``: a positive finite number. Anything else
    (a bool, text, zero, a negative number, infinity) logs an ERROR and
    gives the default, never an exception."""
    if value is None:
        return _DEFAULT_DECISION_TIMEOUT_S
    if not isinstance(value, bool) and isinstance(value, (int, float)):
        try:
            number = float(value)
        except (OverflowError, ValueError):
            number = float("nan")
        if math.isfinite(number) and number > 0:
            return number
    log.error(
        "decision_model.timeout_s %r is not a positive number; using %.0f seconds",
        value, _DEFAULT_DECISION_TIMEOUT_S,
    )
    return _DEFAULT_DECISION_TIMEOUT_S


def _strict_bool(value: object) -> tuple[bool, bool]:
    """``(value, invalid)`` for a YAML flag that must be true or false.
    Absent or null is False. Any other type (the string "false", 1, a list)
    is invalid, never converted: ``bool("false")`` is True."""
    if value is None:
        return False, False
    if isinstance(value, bool):
        return value, False
    return False, True


def _strict_text(value: object) -> tuple[str, bool]:
    """``(value, invalid)`` for a YAML setting that must be a string. Absent
    or null is "". Any other type (false, 0, a list, a mapping) is invalid,
    never converted: ``str(False or "")`` would read as "not set"."""
    if value is None:
        return "", False
    if isinstance(value, str):
        return value, False
    return "", True


_DEFAULT_SUSPICIOUS_CALLS_PER_HOUR = 60


def _suspicious_enabled(value: object) -> bool:
    """``anti_spam.suspicious_posters.enabled``: absent or null is on. A value
    that is not a YAML boolean logs an ERROR and turns the checks off, so a
    typo never sends posts out that the operator meant to keep in."""
    if value is None:
        return True
    if isinstance(value, bool):
        return value
    log.error("anti_spam.suspicious_posters.enabled %r is not true or false; "
              "suspicious-poster checks are off", value)
    return False


def _suspicious_calls_per_hour(value: object) -> int:
    """``anti_spam.suspicious_posters.calls_per_hour``: a whole number, 0 or
    more (0 = no limit). Anything else logs an ERROR and gives the default."""
    if value is None:
        return _DEFAULT_SUSPICIOUS_CALLS_PER_HOUR
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    log.error("anti_spam.suspicious_posters.calls_per_hour %r is not a whole number "
              "of 0 or more; using %d", value, _DEFAULT_SUSPICIOUS_CALLS_PER_HOUR)
    return _DEFAULT_SUSPICIOUS_CALLS_PER_HOUR


def _thinking_enabled(value: object) -> bool:
    """``llm.thinking_messages_enabled``: absent or null is on. A value that is
    not a YAML boolean (the string "false" would read as true) logs an ERROR
    and keeps the built-in default, on."""
    if value is None:
        return True
    if isinstance(value, bool):
        return value
    log.error("llm.thinking_messages_enabled %r is not true or false; using true", value)
    return True


def _show_tool_progress(value: object) -> bool:
    """``llm.show_tool_progress``: absent or null is on (a line per tool call
    and result). A value that is not a YAML boolean logs an ERROR and keeps
    the built-in default, on."""
    if value is None:
        return True
    if isinstance(value, bool):
        return value
    log.error("llm.show_tool_progress %r is not true or false; using true", value)
    return True


def _thinking_delay(value: object) -> float:
    """``llm.thinking_delay_seconds``: seconds to pause before the answer when a
    thinking message is shown. 0 means no pause; values above 10 are capped at
    10. A bool, text, negative or non-finite value logs an ERROR and gives the
    built-in 1.0, never an exception."""
    if value is None:
        return 1.0
    if not isinstance(value, bool) and isinstance(value, (int, float)):
        try:
            number = float(value)
        except (OverflowError, ValueError):
            number = float("nan")
        if math.isfinite(number) and number >= 0:
            return min(number, 10.0)
    log.error("llm.thinking_delay_seconds %r is not a number from 0 to 10; using 1.0", value)
    return 1.0

@dataclass
class BotCommandBridgeSettings:
    enabled: bool
    allowed_bot_ids: list[int]
    allowed_channel_ids: list[int]
    allowed_requester_ids: list[int]
    require_mention: bool
    allow_prefix_without_mention_for_allowed_bots: bool
    prefix: str
    allowed_commands: list[str]
    # Test-instance only: let the allowlisted bot run admin commands. It takes
    # effect only while this bot's own user id equals admin_commands_bot_id,
    # so a config copied to another bot (production) keeps them blocked.
    allow_admin_commands: bool = False
    admin_commands_bot_id: int = 0


@dataclass
class EphemeralMirrorSettings:
    enabled: bool
    allowed_bot_ids: list[int]
    allowed_channel_ids: list[int]
    allowed_commands: list[str]


@dataclass
class DiscordSettings:
    # repr=False: never expose the bot token in repr/logs/assertion output
    token: str = field(repr=False)
    guild_id: int
    presence_role_filter: list[int]
    board_channel_ids: list[int]
    access_role_id: int
    chatting_role_id: int | None
    # Role that may see the Moderator docs link in /help; 0/null disables
    help_moderator_role_id: int | None
    private_category_id: int
    welcome_channel_id: int
    command_scope: str  # 'guild' or 'global'
    # Name of the key that grants ANSI upload permissions (via user_keys)
    ansi_key_name: str
    bot_command_bridge: BotCommandBridgeSettings
    ephemeral_mirror: EphemeralMirrorSettings

@dataclass
class ThemeSettings:
    font_mono: str
    base_bg: str
    base_fg: str
    accent1: str
    accent2: str

@dataclass
class AppSettings:
    db_path: str
    log_path: str
    theme: ThemeSettings

@dataclass
class LLMSettings:
    # Generic model name understood by litellm
    model: str
    # Optional API base override (Azure/OpenRouter, etc.)
    api_base: str | None
    # API keys (also read from env if not set); repr=False keeps them out of
    # repr/logs/assertion output
    openai_api_key: str = field(repr=False)
    anthropic_api_key: str = field(repr=False)
    gemini_api_key: str = field(repr=False)
    serper_api_key: str = field(repr=False)
    # Request behavior
    timeout_s: int
    system_prompt: str
    # Maximum tokens for LLM responses
    max_tokens: int
    # Chat/rate limiting/admin policies
    per_minute_limit: int
    admin_user_ids: list[int]
    require_online: bool
    # Interaction logging controls
    log_interactions_to_file: bool
    max_log_chars: int
    log_sample_rate: float
    # Maximum characters per message in LLM conversation history (prevents memory bloat)
    max_history_chars: int
    # Multi-LLM thread pool size
    pool_size: int
    # Context compression threshold (number of messages before compression)
    context_compression_threshold: int
    # Maximum context messages to keep after compression
    max_context_messages: int
    # Memory system settings
    enable_memory: bool
    max_cache_size_kb: float
    session_timeout_minutes: int
    # Tool calling settings (for Claude/OpenAI native search)
    enable_tools: bool
    max_tool_iterations: int
    # Context Intelligence settings (human-like memory retrieval)
    enable_context_intelligence: bool
    context_mini_model: str
    # Model used for /feedback classification (defaults to registry anthropic/haiku)
    feedback_model: str
    # Report model - cheaper/faster model for report conversations (issue #44)
    report_model: str | None
    context_cache_ttl: int
    context_max_chars: int
    # Group conversation settings
    group_context_enabled: bool
    group_context_buffer_size: int
    group_context_timeout_minutes: int
    # Response actions: let the LLM react with an emoji or stay silent instead
    # of being forced into a text reply when a message has no clear request
    enable_response_actions: bool = True
    # Ops #89: chance (0-1) that a chat reply ends with a retro computing
    # emoji; 0 turns it off.
    retro_flair_probability: float = 0.15
    # Channel history: max Discord messages to fetch for conversation context
    channel_history_fetch_limit: int = 150
    # Bot-wide default for /claude thinking messages; a user's own /claude
    # setting wins (ops #159). Delay is the pause before the answer, 0-10 s.
    thinking_messages_enabled: bool = True
    thinking_delay_seconds: float = 1.0
    # Progress message: list every tool call and result (True) or show one
    # line with a running count of lookups (False)
    show_tool_progress: bool = True
    # Cost auditing (issue 10): one row of tokens and cost per model call.
    # Bot admins and server administrators can always read it; these add
    # more users and roles. Rows older than the retention are deleted.
    cost_audit_enabled: bool = True
    cost_audit_viewer_user_ids: list[int] = field(default_factory=list)
    # Viewers for one server only: {server id: [user ids]}.
    cost_audit_viewer_user_ids_by_server: dict[int, list[int]] = field(default_factory=dict)
    cost_audit_viewer_role_ids: list[int] = field(default_factory=list)
    cost_audit_retention_days: int = 365

@dataclass
class AntiSpamSettings:
    enabled: bool = True
    window_seconds: int = 1  # single-channel flood window (tight)
    cross_channel_window_seconds: int = 30  # paced cross-channel raid window (wide)
    cross_channel_min_channels: int = 3
    single_channel_min_messages: int = 5
    similarity_threshold: float = 0.9
    coordination_window_seconds: int = 10
    buffer_retention_minutes: int = 10
    timeout_days: int = 7
    ban_delete_history_days: int = 7
    alert_channel_id: int = 0  # 0 = none; set per guild or in config
    trusted_bot_ids: list[int] = field(default_factory=list)
    # Suspicious-poster alerts (/antispam suspicious): a bot-wide switch, and
    # the most decision-model calls one server may make in a rolling hour
    # (0 = no limit). The per-server /antispam suspicious switch still applies.
    suspicious_enabled: bool = True
    suspicious_calls_per_hour: int = _DEFAULT_SUSPICIOUS_CALLS_PER_HOUR

@dataclass
class SemanticSearchSettings:
    """Settings for embedding-based semantic search."""
    enabled: bool
    embedding_model: str  # e.g. "text-embedding-3-small"
    embedding_dimensions: int
    similarity_threshold: float
    batch_size: int
    index_on_store: bool  # Auto-index new messages
    hybrid_search: bool  # Combine FTS5 + semantic
    rerank_with_llm: bool  # Optional LLM re-ranking

@dataclass
class AIDisclosureSettings:
    enabled: bool
    default_language: str
    show_on_first_dm: bool
    show_on_first_guild: bool
    show_on_persona_switch: bool
    include_in_help: bool

@dataclass
class CrisisProtocolSettings:
    enabled: bool
    enable_keyword_detection: bool
    enable_llm_classification: bool
    threshold_low: float
    threshold_medium: float
    threshold_high: float
    auto_escalate: bool
    default_region: str
    escalation_admin_ids: list[int]
    block_forbidden_methods: bool

@dataclass
class HealthFilterSettings:
    enabled: bool
    block_health_titles: bool
    auto_show_disclaimer: bool
    validate_system_prompts: bool
    block_impersonation_responses: bool

@dataclass
class MinorProtectionSettings:
    enabled: bool
    show_daily_warning: bool
    break_reminder_minutes: int
    long_session_warning_minutes: int
    filter_adult_content: bool

@dataclass
class PrivacySettings:
    enable_gpc: bool
    data_retention_days: int
    log_anonymization_days: int
    dpo_email: str
    privacy_policy_url: str
    # IANA time zone whose midnight starts the nightly privacy compaction
    # (ops #183); empty uses the server's local time.
    compaction_timezone: str = ""

@dataclass
class MetricsSettings:
    enabled: bool
    track_disclosures: bool
    track_crisis_events: bool
    track_health_filters: bool
    monthly_reports: bool
    enable_export: bool

@dataclass
class ChameleonLabsSettings:
    """Settings for ChameleonLabs external database integration."""
    database_url: str | None
    customer_channel_id: int
    customer_key: str
    registration_url: str
    help_docs_url: str

@dataclass
class GitHubIssuesSettings:
    """Settings for GitHub issue integration with /report command."""
    enabled: bool
    repo: str  # owner/repo format
    create_for_categories: list[str]  # e.g. ["error", "suggestion"]
    public: bool = False  # the configured repo is public: file redacted issues
    private_repo: str = ""  # owner/repo that receives the full report
    public_max_probability: float = 0.2  # decision model: highest "sensitive" odds allowed in public
    # The YAML gave a value of the wrong type (``public`` not true/false,
    # ``private_repo`` not a string). Reports to this target are then saved
    # and not posted to GitHub: a wrong type never reads as "not set".
    public_invalid: bool = False
    private_repo_invalid: bool = False

@dataclass
class DecisionModelSettings:
    """Settings for the decision model service (yes/no questions about a text)."""
    enabled: bool
    provider: str      # "jev"
    model: str         # default "jev-latest"
    timeout_s: float   # default 8

@dataclass
class ReportAutomationSettings:
    """Settings for relaying software report starts to Hermes."""
    enabled: bool
    relay_channel_id: int
    relay_thread_id: int | None
    hermes_user_id: int | None
    timezone: str
    notify_only_verified_software_reports: bool

@dataclass
class FeedbackSettings:
    """Settings for /feedback delivery to the ChameleonLabs VOC ingest API."""
    enabled: bool
    ingest_url: str

@dataclass
class ComplianceSettings:
    enabled: bool
    ai_disclosure: AIDisclosureSettings
    crisis_protocol: CrisisProtocolSettings
    health_filter: HealthFilterSettings
    minor_protection: MinorProtectionSettings
    privacy: PrivacySettings
    metrics: MetricsSettings

@dataclass
class SupportSettings:
    """Settings for auto-threaded support workflows."""
    enabled: bool
    support_channels: list[str]       # Channel IDs where auto-threading activates
    support_categories: list[str]     # Category IDs (all channels under these)
    confidence_threshold: float       # Min confidence to auto-thread (default 0.7)
    classifier_model: str             # Model for intent classification
    debounce_seconds: int             # Min gap between threads per user
    thread_name_prefix: bool          # Prepend [BUG]/[HELP]/etc.
    auto_similar_search: bool         # Post related threads on creation
    max_similar_results: int          # How many similar threads to show
    projects: list[str]               # Known project names for classification

@dataclass
class RetrievalSettings:
    """Settings for unified retrieval service."""
    enabled: bool
    min_results_before_next_layer: int  # Early exit threshold
    max_results: int                    # Cap total results
    index_support_messages: bool        # Auto-index messages in support channels
    index_all_messages: bool            # Index all channels
    semantic_enabled: bool              # Use embeddings if available
    discord_fallback_enabled: bool      # Use live Discord history as last resort
    discord_fallback_limit: int         # Max messages to scan
    retrieval_model: str                # Mini-LLM for intent classification

@dataclass
class ThreadOnAddressSettings:
    enabled: bool
    channel_ids: list[str]
    category_ids: list[str]
    reply_in_parent_on_create: bool

def _cost_audit_settings(raw: object) -> dict:
    """``llm.cost_audit`` as LLMSettings fields. A wrong type is logged and
    the built-in default kept, so a typo cannot stop the bot."""
    out: dict = {}
    if raw is None:
        return out
    if not isinstance(raw, dict):
        logging.getLogger(__name__).error("llm.cost_audit must be a mapping; using defaults")
        return out
    if "enabled" in raw:
        if isinstance(raw["enabled"], bool):
            out["cost_audit_enabled"] = raw["enabled"]
        else:
            logging.getLogger(__name__).error("llm.cost_audit.enabled must be true or false; using true")
    users = raw.get("viewer_user_ids")
    if isinstance(users, dict):
        # {server id: [user ids]}: each user reads only the servers listed for them.
        try:
            by_server = {}
            for guild, ids in users.items():
                # Only a missing list means none: 0, "" or false is a typo.
                ids = [] if ids is None else ids
                if (isinstance(guild, bool) or not isinstance(ids, (list, tuple))
                        or any(isinstance(u, bool) for u in ids)):
                    raise TypeError("viewer_user_ids")
                by_server[int(guild)] = [int(u) for u in ids]
            out["cost_audit_viewer_user_ids_by_server"] = by_server
        except (TypeError, ValueError, OverflowError):
            logging.getLogger(__name__).error(
                "llm.cost_audit.viewer_user_ids must map server ids to lists of user ids; ignoring it")
    for key in ("viewer_user_ids", "viewer_role_ids"):
        # A mapping is read above for users only; for roles it is an error.
        if raw.get(key) is None or (key == "viewer_user_ids" and isinstance(raw.get(key), dict)):
            continue
        try:
            # Only a list: a string would be read one character at a time,
            # and a true/false is not an id (council review of PR 81).
            if not isinstance(raw[key], (list, tuple)) or any(
                isinstance(x, bool) for x in raw[key]
            ):
                raise TypeError(key)
            out[f"cost_audit_{key}"] = [int(x) for x in raw[key]]
        except (TypeError, ValueError, OverflowError):
            # OverflowError: YAML's .inf as an id.
            logging.getLogger(__name__).error("llm.cost_audit.%s must be a list of ids; ignoring it", key)
    days = raw.get("retention_days")
    if days is not None:
        if isinstance(days, int) and not isinstance(days, bool) and days >= 1:
            out["cost_audit_retention_days"] = days
        else:
            logging.getLogger(__name__).error(
                "llm.cost_audit.retention_days must be a whole number of days, 1 or more; using 365")
    return out


def _probability(value: Any, default: float) -> float:
    """A 0-1 chance from config; anything else is logged and the default used."""
    if value is None:
        return default
    try:
        p = float(value)
    except (TypeError, ValueError, OverflowError):
        p = float("nan")
    if isinstance(value, bool) or not math.isfinite(p) or not 0.0 <= p <= 1.0:
        logging.getLogger(__name__).error(
            "A probability setting must be a number from 0 to 1 (got %r); using %s", value, default)
        return default
    return p


def _default_repo_aliases() -> dict:
    from app.repo_aliases import DEFAULT_EXTRA_ALIASES

    return dict(DEFAULT_EXTRA_ALIASES)


@dataclass
class AppConfig:
    discord: DiscordSettings
    app: AppSettings
    llm: LLMSettings
    compliance: ComplianceSettings | None
    chameleon_labs: ChameleonLabsSettings | None
    github_issues: GitHubIssuesSettings | None
    decision_model: DecisionModelSettings | None
    report_automation: ReportAutomationSettings | None
    feedback: FeedbackSettings | None
    semantic_search: SemanticSearchSettings | None
    support: SupportSettings | None
    retrieval: RetrievalSettings | None
    thread_on_address: ThreadOnAddressSettings
    anti_spam: AntiSpamSettings
    # Extra names for indexed repositories: alias -> acronym or repository
    # name (ops #64). See app/repo_aliases.py.
    repo_aliases: dict = field(default_factory=lambda: _default_repo_aliases())

    @staticmethod
    def load(path: str | None = None) -> "AppConfig":
        path = path or "config.yaml"
        if not Path(path).exists():
            path = "config.example.yaml"
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        d = data.get("discord", {})
        a = data.get("app", {})
        l = data.get("llm", {})
        c = data.get("compliance", {})
        cl = data.get("chameleon_labs", {})

        # Parse compliance settings if present
        compliance = None
        if c and c.get("enabled", False):
            ai_disc = c.get("ai_disclosure", {})
            crisis = c.get("crisis_protocol", {})
            health = c.get("health_filter", {})
            minor = c.get("minor_protection", {})
            privacy = c.get("privacy", {})
            metrics = c.get("metrics", {})

            compliance = ComplianceSettings(
                enabled=bool(c.get("enabled", True)),
                ai_disclosure=AIDisclosureSettings(
                    enabled=bool(ai_disc.get("enabled", True)),
                    default_language=str(ai_disc.get("default_language", "en")),
                    show_on_first_dm=bool(ai_disc.get("show_on_first_dm", True)),
                    show_on_first_guild=bool(ai_disc.get("show_on_first_guild", True)),
                    show_on_persona_switch=bool(ai_disc.get("show_on_persona_switch", False)),
                    include_in_help=bool(ai_disc.get("include_in_help", True)),
                ),
                crisis_protocol=CrisisProtocolSettings(
                    enabled=bool(crisis.get("enabled", True)),
                    enable_keyword_detection=bool(crisis.get("enable_keyword_detection", True)),
                    enable_llm_classification=bool(crisis.get("enable_llm_classification", True)),
                    threshold_low=float(crisis.get("thresholds", {}).get("low", 0.2)),
                    threshold_medium=float(crisis.get("thresholds", {}).get("medium", 0.4)),
                    threshold_high=float(crisis.get("thresholds", {}).get("high", 0.7)),
                    auto_escalate=bool(crisis.get("auto_escalate", True)),
                    default_region=str(crisis.get("default_region", "us")),
                    escalation_admin_ids=[int(x) for x in crisis.get("escalation_admin_ids", [])],
                    block_forbidden_methods=bool(crisis.get("block_forbidden_methods", True)),
                ),
                health_filter=HealthFilterSettings(
                    enabled=bool(health.get("enabled", True)),
                    block_health_titles=bool(health.get("block_health_titles", True)),
                    auto_show_disclaimer=bool(health.get("auto_show_disclaimer", True)),
                    validate_system_prompts=bool(health.get("validate_system_prompts", True)),
                    block_impersonation_responses=bool(health.get("block_impersonation_responses", True)),
                ),
                minor_protection=MinorProtectionSettings(
                    enabled=bool(minor.get("enabled", False)),
                    show_daily_warning=bool(minor.get("show_daily_warning", True)),
                    break_reminder_minutes=int(minor.get("break_reminder_minutes", 45)),
                    long_session_warning_minutes=int(minor.get("long_session_warning_minutes", 90)),
                    filter_adult_content=bool(minor.get("filter_adult_content", True)),
                ),
                privacy=PrivacySettings(
                    enable_gpc=bool(privacy.get("enable_gpc", True)),
                    data_retention_days=int(privacy.get("data_retention_days", 30)),
                    log_anonymization_days=int(privacy.get("log_anonymization_days", 7)),
                    dpo_email=str(privacy.get("dpo_email") or ""),
                    privacy_policy_url=str(privacy.get("privacy_policy_url", "")),
                    compaction_timezone=str(privacy.get("compaction_timezone") or "").strip(),
                ),
                metrics=MetricsSettings(
                    enabled=bool(metrics.get("enabled", True)),
                    track_disclosures=bool(metrics.get("track_disclosures", True)),
                    track_crisis_events=bool(metrics.get("track_crisis_events", True)),
                    track_health_filters=bool(metrics.get("track_health_filters", True)),
                    monthly_reports=bool(metrics.get("monthly_reports", True)),
                    enable_export=bool(metrics.get("enable_export", True)),
                )
            )

        # Parse ChameleonLabs settings if present
        chameleon_labs = None
        if cl and cl.get("database_url"):
            chameleon_labs = ChameleonLabsSettings(
                database_url=os.environ.get("CHAMELEON_DATABASE_URL", cl.get("database_url")),
                customer_channel_id=_optional_id(cl.get("customer_channel_id")),
                customer_key=str(cl.get("customer_key", "customer")),
                registration_url=str(cl.get("registration_url", "https://chameleonlabs.ai/auth/signin")),
                help_docs_url=str(cl.get("help_docs_url", "https://docs.chameleonlabs.ai")),
            )

        # Parse GitHub Issues settings if present
        gi = data.get("github_issues", {})
        github_issues = None
        if gi and gi.get("enabled", False):
            public, public_invalid = _strict_bool(gi.get("public"))
            private_repo, private_repo_invalid = _strict_text(gi.get("private_repo"))
            github_issues = GitHubIssuesSettings(
                enabled=True,
                repo=str(gi.get("repo", "")),
                create_for_categories=_report_categories(gi.get("create_for_categories", ["error"])),
                public=public,
                private_repo=private_repo,
                public_max_probability=_probability_or_nan(gi.get("public_max_probability", 0.2)),
                public_invalid=public_invalid,
                private_repo_invalid=private_repo_invalid,
            )

        # Parse decision model settings if present (API key comes from env only)
        dm = data.get("decision_model", {})
        decision_model = None
        dm_enabled, dm_enabled_invalid = _strict_bool(dm.get("enabled") if isinstance(dm, dict) else None)
        if dm_enabled_invalid:
            log.error(
                "decision_model.enabled is not true or false; the decision model is off, so "
                "reports to public targets are filed privately"
            )
        if dm and dm_enabled:
            decision_model = DecisionModelSettings(
                enabled=True,
                provider=str(dm.get("provider", "jev")),
                model=str(dm.get("model", "jev-latest")),
                timeout_s=_decision_timeout(dm.get("timeout_s")),
            )

        # Parse report automation settings if present
        ra = data.get("report_automation", {})
        report_automation = None
        if ra and ra.get("enabled", False):
            report_automation = ReportAutomationSettings(
                enabled=True,
                relay_channel_id=_optional_id(ra.get("relay_channel_id")),
                relay_thread_id=int(ra["relay_thread_id"]) if ra.get("relay_thread_id") not in (None, "", 0) else None,
                hermes_user_id=int(ra["hermes_user_id"]) if ra.get("hermes_user_id") not in (None, "", 0) else None,
                timezone=str(ra.get("timezone", "America/Chicago")),
                notify_only_verified_software_reports=bool(ra.get("notify_only_verified_software_reports", True)),
            )

        # Parse feedback (VOC) settings if present
        fb = data.get("feedback", {})
        feedback = None
        if fb and fb.get("enabled", False):
            feedback = FeedbackSettings(
                enabled=True,
                ingest_url=str(fb.get("ingest_url", "https://chameleonlabs.ai/api/suggestions/ingest")),
            )

        # Parse Semantic Search settings if present
        ss = data.get("semantic_search", {})
        semantic_search = None
        if ss and ss.get("enabled", False):
            semantic_search = SemanticSearchSettings(
                enabled=True,
                embedding_model=str(ss.get("embedding_model", "text-embedding-3-small")),
                embedding_dimensions=int(ss.get("embedding_dimensions", 1536)),
                similarity_threshold=float(ss.get("similarity_threshold", 0.7)),
                batch_size=int(ss.get("batch_size", 50)),
                index_on_store=bool(ss.get("index_on_store", True)),
                hybrid_search=bool(ss.get("hybrid_search", True)),
                rerank_with_llm=bool(ss.get("rerank_with_llm", False)),
            )

        # Parse Support settings if present
        su = data.get("support", {})
        support = None
        if su and su.get("enabled", False):
            support = SupportSettings(
                enabled=True,
                support_channels=[str(x) for x in su.get("support_channels", [])],
                support_categories=[str(x) for x in su.get("support_categories", [])],
                confidence_threshold=float(su.get("confidence_threshold", 0.7)),
                classifier_model=str(su.get("classifier_model", resolve("openai", "gpt-mini"))),
                debounce_seconds=int(su.get("debounce_seconds", 120)),
                thread_name_prefix=bool(su.get("thread_name_prefix", True)),
                auto_similar_search=bool(su.get("auto_similar_search", True)),
                max_similar_results=int(su.get("max_similar_results", 3)),
                projects=su.get("projects", []),
            )

        # Parse Retrieval settings if present
        rt = data.get("retrieval", {})
        retrieval = None
        if rt and rt.get("enabled", False):
            retrieval = RetrievalSettings(
                enabled=True,
                min_results_before_next_layer=int(rt.get("min_results_before_next_layer", 3)),
                max_results=int(rt.get("max_results", 10)),
                index_support_messages=bool(rt.get("index_support_messages", True)),
                index_all_messages=bool(rt.get("index_all_messages", False)),
                semantic_enabled=bool(rt.get("semantic_enabled", False)),
                discord_fallback_enabled=bool(rt.get("discord_fallback_enabled", True)),
                discord_fallback_limit=int(rt.get("discord_fallback_limit", 200)),
                retrieval_model=str(rt.get("retrieval_model", resolve("openai", "gpt-mini"))),
            )

        toa = data.get("thread_on_address", {}) or {}
        thread_on_address = ThreadOnAddressSettings(
            enabled=bool(toa.get("enabled", False)),
            channel_ids=[str(x) for x in toa.get("channel_ids", [])],
            category_ids=[str(x) for x in toa.get("category_ids", [])],
            reply_in_parent_on_create=bool(toa.get("reply_in_parent_on_create", False)),
        )

        asp = data.get("anti_spam", {}) or {}
        sus = asp.get("suspicious_posters")
        if sus is None:
            sus = {}
        elif not isinstance(sus, dict):
            # Fail closed, as enabled does: "suspicious_posters: false" (or any
            # other non-mapping) must never leave the checks on (PR council).
            log.error("anti_spam.suspicious_posters %r is not a mapping; "
                      "suspicious-poster checks are off", sus)
            sus = {"enabled": False}
        anti_spam = AntiSpamSettings(
            enabled=bool(asp.get("enabled", True)),
            window_seconds=int(asp.get("window_seconds", 1)),
            cross_channel_window_seconds=int(asp.get("cross_channel_window_seconds", 30)),
            cross_channel_min_channels=int(asp.get("cross_channel_min_channels", 3)),
            single_channel_min_messages=int(asp.get("single_channel_min_messages", 5)),
            similarity_threshold=float(asp.get("similarity_threshold", 0.9)),
            coordination_window_seconds=int(asp.get("coordination_window_seconds", 10)),
            buffer_retention_minutes=int(asp.get("buffer_retention_minutes", 10)),
            timeout_days=int(asp.get("timeout_days", 7)),
            ban_delete_history_days=int(asp.get("ban_delete_history_days", 7)),
            alert_channel_id=_optional_id(asp.get("alert_channel_id")),
            trusted_bot_ids=[int(x) for x in asp.get("trusted_bot_ids", [])],
            suspicious_enabled=_suspicious_enabled(sus.get("enabled")),
            suspicious_calls_per_hour=_suspicious_calls_per_hour(sus.get("calls_per_hour")),
        )

        repo_aliases = _default_repo_aliases()
        if "repo_aliases" in data:
            from app.repo_aliases import parse_extra_aliases

            parsed = parse_extra_aliases(data.get("repo_aliases"))
            if parsed is None:
                logging.getLogger(__name__).error(
                    "repo_aliases must map short names to an acronym or repository "
                    "name; using the defaults")
            else:
                repo_aliases = parsed

        # Unset, 0 or null: elevated help links show to Administrators only
        raw_help_mod_role = d.get("help_moderator_role_id")
        help_moderator_role_id = _optional_id(raw_help_mod_role) or None

        return AppConfig(
            discord=DiscordSettings(
                token=os.environ.get("DISCORD_TOKEN", d.get("token", "")),
                guild_id=_optional_id(d.get("guild_id")),
                presence_role_filter=[int(x) for x in d.get("presence_role_filter", [])],
                board_channel_ids=[int(x) for x in d.get("board_channel_ids", [])],
                access_role_id=_optional_id(d.get("access_role_id")),
                chatting_role_id=int(d["chatting_role_id"]) if d.get("chatting_role_id") is not None else None,
                help_moderator_role_id=help_moderator_role_id,
                private_category_id=_optional_id(d.get("private_category_id")),
                welcome_channel_id=_optional_id(d.get("welcome_channel_id")),
                command_scope=str(d.get("command_scope") or "guild").strip().lower(),
                ansi_key_name=str(d.get("ansi_key_name", "ansi")),
                bot_command_bridge=BotCommandBridgeSettings(
                    enabled=bool(d.get("bot_command_bridge", {}).get("enabled", False)),
                    allowed_bot_ids=[int(x) for x in d.get("bot_command_bridge", {}).get("allowed_bot_ids", [])],
                    allowed_channel_ids=[int(x) for x in d.get("bot_command_bridge", {}).get("allowed_channel_ids", [])],
                    allowed_requester_ids=[int(x) for x in d.get("bot_command_bridge", {}).get("allowed_requester_ids", [])],
                    require_mention=bool(d.get("bot_command_bridge", {}).get("require_mention", True)),
                    allow_prefix_without_mention_for_allowed_bots=bool(d.get("bot_command_bridge", {}).get("allow_prefix_without_mention_for_allowed_bots", False)),
                    prefix=str(d.get("bot_command_bridge", {}).get("prefix", "cmd")),
                    allowed_commands=[str(x) for x in d.get("bot_command_bridge", {}).get("allowed_commands", [])],
                    allow_admin_commands=d.get("bot_command_bridge", {}).get("allow_admin_commands", False) is True,
                    admin_commands_bot_id=_optional_id(d.get("bot_command_bridge", {}).get("admin_commands_bot_id")),
                ),
                ephemeral_mirror=EphemeralMirrorSettings(
                    enabled=bool(d.get("ephemeral_mirror", {}).get("enabled", False)),
                    allowed_bot_ids=[int(x) for x in d.get("ephemeral_mirror", {}).get("allowed_bot_ids", [])],
                    allowed_channel_ids=[int(x) for x in d.get("ephemeral_mirror", {}).get("allowed_channel_ids", [])],
                    allowed_commands=[str(x) for x in d.get("ephemeral_mirror", {}).get("allowed_commands", [])],
                ),
            ),
            app=AppSettings(
                db_path=a.get("db_path", "bbs_app.sqlite3"),
                log_path=a.get("log_path", "bbs_app.log"),
                theme=ThemeSettings(**a.get("theme", {}))
            ),
            llm=LLMSettings(
                model=str(l.get("model")) if l.get("model") else resolve("openai", "gpt"),
                api_base=str(l.get("api_base")) if l.get("api_base") else None,
                openai_api_key=os.environ.get("OPENAI_API_KEY", l.get("openai_api_key", "")),
                anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY", l.get("anthropic_api_key", "")),
                gemini_api_key=os.environ.get("GEMINI_API_KEY", l.get("gemini_api_key", "")),
                serper_api_key=os.environ.get("SERPER_API_KEY", l.get("serper_api_key", "")),
                timeout_s=int(l.get("timeout_s", 120)),
                system_prompt=str(l.get("system_prompt", "You are ChatMaster, a helpful Discord assistant for the Chameleon Labs community. Be concise.")),
                max_tokens=int(l.get("max_tokens", 800)),
                per_minute_limit=int(l.get("per_minute_limit", 4)),
                admin_user_ids=[int(x) for x in l.get("admin_user_ids", [])],
                require_online=bool(l.get("require_online", True)),
                log_interactions_to_file=bool(l.get("log_interactions_to_file", False)),
                max_log_chars=int(l.get("max_log_chars", 600)),
                log_sample_rate=float(l.get("log_sample_rate", 1.0)),
                max_history_chars=int(l.get("max_history_chars", 2000)),
                pool_size=int(l.get("pool_size", 10)),
                context_compression_threshold=int(l.get("context_compression_threshold", 10)),
                max_context_messages=int(l.get("max_context_messages", 20)),
                enable_memory=bool(l.get("enable_memory", True)),
                max_cache_size_kb=float(l.get("max_cache_size_kb", 1024.0)),
                session_timeout_minutes=int(l.get("session_timeout_minutes", 30)),
                enable_tools=bool(l.get("enable_tools", True)),
                max_tool_iterations=int(l.get("max_tool_iterations", 5)),
                show_tool_progress=_show_tool_progress(l.get("show_tool_progress")),
                enable_context_intelligence=bool(l.get("enable_context_intelligence", False)),
                context_mini_model=str(l.get("context_mini_model")) if l.get("context_mini_model") else resolve("openai", "gpt-mini"),
                feedback_model=str(l.get("feedback_model")) if l.get("feedback_model") else resolve("anthropic", "haiku"),
                context_cache_ttl=int(l.get("context_cache_ttl", 300)),
                context_max_chars=int(l.get("context_max_chars", 1500)),
                report_model=str(l.get("report_model")) if l.get("report_model") else f"gemini/{resolve('gemini', 'flash')}",
                group_context_enabled=bool(l.get("group_context_enabled", False)),
                group_context_buffer_size=int(l.get("group_context_buffer_size", 30)),
                group_context_timeout_minutes=int(l.get("group_context_timeout_minutes", 20)),
                enable_response_actions=bool(l.get("enable_response_actions", True)),
                retro_flair_probability=_probability(l.get("retro_flair_probability"), 0.15),
                channel_history_fetch_limit=int(l.get("channel_history_fetch_limit", 150)),
                thinking_messages_enabled=_thinking_enabled(l.get("thinking_messages_enabled")),
                thinking_delay_seconds=_thinking_delay(l.get("thinking_delay_seconds")),
                **_cost_audit_settings(l.get("cost_audit")),
            ),
            compliance=compliance,
            chameleon_labs=chameleon_labs,
            github_issues=github_issues,
            decision_model=decision_model,
            report_automation=report_automation,
            feedback=feedback,
            semantic_search=semantic_search,
            support=support,
            retrieval=retrieval,
            thread_on_address=thread_on_address,
            anti_spam=anti_spam,
            repo_aliases=repo_aliases,
        )
