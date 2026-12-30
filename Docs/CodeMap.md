# ChatMaster Code Map

*Last Updated: 2026-12-12 10:02:32*

## Table of Contents

| Section | Line Number |
|---------|-------------|
| [Quick Navigation](#quick-navigation) | 19 |
| [Visual Architecture Overview](#visual-architecture-overview) | 36 |
| [Project Structure](#project-structure) | 66 |
| [Detailed Component Documentation](#detailed-component-documentation) | 138 |
| [Cross-File Dependencies](#cross-file-dependencies) | 2389 |
| [Configuration Files](#configuration-files) | 2466 |
| [Architecture Patterns](#architecture-patterns) | 2486 |
| [Development Guidelines](#development-guidelines) | 2508 |
| [Performance Considerations](#performance-considerations) | 2538 |

## Quick Navigation

### Primary Entry Points
- **Main Entry**: `main.py:15` — `amain()` startup coroutine
- **Discord Bot**: `app/discord_client.py:339` — `BBSBot` class (commands.Bot); `setup_hook()` at line 3109
- **Bot Startup**: `app/discord_client.py:21920` — `start_discord_bot(cfg)`
- **Configuration**: `app/config.py:290` — `AppConfig`, with `load()` at line 306

### Key Components
- **Storage/DB**: `app/storage.py:1089` — `Storage` class; `SCHEMA` DDL at line 71; `get_connection()` at line 1405
- **LLM Client**: `app/llm_client.py:29` — `LLMClient`; `complete()` at line 229
- **Model Registry**: `app/model_config.py:47` — `MODEL_CONFIGS`; `get_thinking_params()` at line 1072
- **Context Intelligence**: `app/context_intelligence.py:177` — `ContextIntelligence` mini-LLM memory retrieval
- **Memory Manager**: `app/memory_manager.py:99` — `MemoryManager` session memory
- **Multi-LLM Pool**: `app/multi_llm_pool.py:30` — `MultiLLMPool` personality orchestrator
- **Command Validation**: `app/command_validator.py:6` — `AVAILABLE_COMMANDS`
- **Per-server command access (#112)**: `app/command_access.py` — `command_usable()` applies Discord's command permission rules (administrator, channel, member, role, `@everyone`, default member permissions); `CommandAccessCache` holds each server's settings, read in the background by `BBSBot._load_command_access` (startup, `on_guild_join`) and updated by `on_raw_app_command_permissions_update`; `BBSBot._hidden_commands` feeds `hidden=` to `get_command_awareness_prompt`, `build_command_context` and `filter_unauthorized_commands`, and `_entry_visible_for_user` hides the same commands in `/help`
- **Cost Auditing**: `app/cost_audit.py` — one litellm callback (`install`, `usage_row`) stores a `llm_usage` row per model call, attributed through `set_usage_scope`; `/llm cost` and `/llm cost_export` in `app/discord_client.py`; reads in `Storage.llm_usage_summary` / `llm_usage_totals` / `llm_usage_rows`; prices from the model registry's `pricing/latest.json` in `app/model_prices.py` (`refresh`, `lookup`, `Price.cost`), litellm's estimate as the fallback
- **Mention Guard**: `app/mention_guard.py` — the bot never pings `@everyone`/`@here`: `install()` (called in `BBSBot.__init__`) wraps discord.py's `handle_message_parameters` and `interaction_message_response_params` so every send, edit, interaction reply and webhook payload drops `everyone` from `allowed_mentions` and gets the `@` of `@everyone`/`@here` swapped for a same-length `＠` (links and emails untouched); `unpatched_references()` / `is_installed()` check every discord.* module; `SAFE_ALLOWED_MENTIONS` is the client default (no everyone or role pings)
- **Bot Status**: `app/bot_status.py` — `bot_status_text(active_chats)` gives the "Watching ..." activity text set by `BBSBot._update_bot_status`; it names no server, since every server sees the one presence and the count spans every server. `BotStatusPublisher` skips unchanged text and limits chat-path changes to one per 15 s; the chat path starts the update as a background task (`_schedule_bot_status_update`)
- **PETSCII Tiles**: `app/petscii.py` — tile catalogue, code parser, PNG tiles, `{p:xx}` placeholder expansion, app-emoji sync, `InstallView` for `/bbs_admin petscii_install`; pictures taken out of a reply by `extract_screens`: plain ones up to a 40x25 screen posted as tiles in embeds (`emoji_picture_messages`, `pack_rows`), coloured or larger ones drawn as one PNG by `screen_png` / `screen_file_bytes`; both posted by `_send_petscii_screens` in `app/discord_client.py`
- **Math in Replies**: `app/discord_math.py` — `convert_latex_math` turns LaTeX math outside code into Unicode text in code spans or blocks (`tex_to_text`), run by `_format_discord_markdown` and the multi-personality `on_response`; `MATH_FORMAT_GUIDANCE` is the chat prompt line (ops #197)

## Visual Architecture Overview

```
┌────────────────────────────────────────────────────────────────────┐
│                         main.py                                    │
│                    amain() → start_discord_bot()                   │
└──────────────────────────────┬─────────────────────────────────────┘
                               │
                               ▼
┌────────────────────────────────────────────────────────────────────┐
│                    discord_client.py (BBSBot)                      │
│         120+ slash commands │ on_message │ event handlers          │
└───┬──────────┬──────────┬───┴──────┬──────────┬───────────────┬────┘
    │          │          │          │          │               │
    ▼          ▼          ▼          ▼          ▼               ▼
┌────────┐┌────────┐┌─────────┐┌─────────┐┌──────────┐┌───────────┐
│ LLM    ││ Multi  ││ Context ││ Command ││ Compli-  ││ Storage   │
│ Client ││ LLM    ││ Intel   ││ Valid.  ││ ance     ││ (SQLite)  │
│        ││ Pool   ││         ││         ││          ││           │
│ llm_   ││ multi_ ││context_ ││command_ ││compliance││storage.py │
│client  ││llm_pool││intel.   ││valid.   ││/*.py     ││ 80+ tables│
└───┬────┘└───┬────┘└────┬────┘└─────────┘└──────────┘└───────────┘
    │         │          │
    ▼         ▼          ▼
┌────────────────────────────────────────────────────────────────────┐
│                      model_config.py                               │
│        ModelConfig registry │ thinking detection │ tokens          │
└────────────────────────────────────────────────────────────────────┘
```

## Project Structure

```
ChatMaster/
├── main.py                        # Entry point (109 lines)
├── app/                           # Core application package
│   ├── __init__.py                    # 1 lines
│   ├── anti_spam.py                   # 234 lines
│   ├── attachment_memory.py           # 376 lines
│   ├── auto_thread_manager.py         # 376 lines
│   ├── chameleon_db.py                # 235 lines
│   ├── channel_search.py              # 534 lines
│   ├── command_access.py              # 288 lines
│   ├── command_validator.py           # 427 lines
│   ├── config.py                      # 593 lines
│   ├── context_intelligence.py        # 883 lines
│   ├── conversation_context.py        # 133 lines
│   ├── conversation_router.py         # 99 lines
│   ├── decision_model.py              # 159 lines
│   ├── discord_client.py              # 21971 lines
│   ├── embedding_service.py           # 498 lines
│   ├── errors.py                      # 24 lines
│   ├── github_issues.py               # 636 lines
│   ├── help_generator.py              # 1593 lines
│   ├── html_guide_generator.py        # 573 lines
│   ├── image_utils.py                 # 646 lines
│   ├── intent_classifier.py           # 249 lines
│   ├── llm_auth.py                    # 250 lines
│   ├── llm_classifier.py              # 164 lines
│   ├── llm_client.py                  # 712 lines
│   ├── llm_models.py                  # 1239 lines
│   ├── llm_pool.py                    # 124 lines
│   ├── logging_setup.py               # 116 lines
│   ├── memory_manager.py              # 704 lines
│   ├── message_intent.py              # 434 lines
│   ├── model_config.py                # 1257 lines
│   ├── model_registry.py              # 64 lines
│   ├── model_registry_client.py       # 142 lines
│   ├── model_upgrade.py               # 178 lines
│   ├── multi_llm_client.py            # 188 lines
│   ├── multi_llm_pool.py              # 589 lines
│   ├── native_search.py               # 101 lines
│   ├── pdf_guard.py                   # 201 lines
│   ├── pdf_worker.py                  # 197 lines
│   ├── personality_export.py          # 853 lines
│   ├── poll_utils.py                  # 184 lines
│   ├── preference_manager.py          # 531 lines
│   ├── repo_cache.py                  # 380 lines
│   ├── repo_config_parser.py          # 92 lines
│   ├── repo_knowledge.py              # 974 lines
│   ├── repo_parsers.py                # 350 lines
│   ├── repo_search.py                 # 429 lines
│   ├── repo_security.py               # 389 lines
│   ├── report_consent.py              # 129 lines
│   ├── report_filing.py               # 184 lines
│   ├── report_interview.py            # 539 lines
│   ├── report_visibility.py           # 278 lines
│   ├── retrieval_service.py           # 486 lines
│   ├── screenshot_describer.py        # 333 lines
│   ├── session_state.py               # 271 lines
│   ├── storage.py                     # 9322 lines
│   ├── thinking_phrases.py            # 167 lines
│   ├── thinking_settings.py           # 69 lines
│   ├── time_utils.py                  # 250 lines
│   ├── tool_pipeline.py               # 385 lines
│   ├── tools.py                       # 1536 lines
│   └── compliance/                # Regulatory compliance subsystem
│       ├── __init__.py                # 23 lines
│       ├── ai_disclosure.py           # 361 lines
│       ├── crisis_protocol.py         # 533 lines
│       ├── health_filter.py           # 337 lines
│       ├── metrics_collector.py       # 423 lines
├── tests/                         # Test suite (31 files, 7318 lines)
├── Scripts/                       # Utility scripts (15 python files)
├── Docs/                          # Documentation
├── Plans/                         # Planning documents
├── config.example.yaml            # Example configuration
├── requirements.in                # Direct Python dependencies (edit this)
└── requirements.txt               # Generated hashed lock (Scripts/lock_requirements.sh)
```

## Detailed Component Documentation

### Entry Points & Root Scripts

Root-level entry points, standalone utility scripts, and one prototype under `Plans/`.

---

#### main.py — Application Entry Point
**Path**: `main.py` - 109 lines
**Purpose**: Bot startup — loads `AppConfig`, sets up logging and global exception hooks, initializes the LLM thread pool, and launches the Discord client. Sets `LITELLM_MODE=PRODUCTION` before any litellm import so a local `.env` can never override real environment variables (e.g. `DISCORD_TOKEN`).
**Language**: Python

##### Functions
| Function | Line | Scope | Async | Description |
|----------|------|-------|-------|-------------|
| amain | 15 | public | Yes | Main coroutine: load config (with optional `--scope` override), init logging + LLM pool, install exception hooks, validate token, call `start_discord_bot(cfg)` |
| _excepthook | 39 | private (nested) | No | Logs uncaught main-thread exceptions via `sys.excepthook` |
| _thread_excepthook | 45 | private (nested) | No | Routes uncaught thread exceptions into logging (`threading.excepthook`) |
| _unraisablehook | 56 | private (nested) | No | Logs unraisable exceptions (e.g. in `__del__`) via `sys.unraisablehook` |

**CLI**: `--scope guild|global` overrides command scope for a run; `--headless` is accepted for launcher compatibility.

---

#### role_toggle_bot.py — Standalone Role-Toggle Bot (DEPRECATED)
**Path**: `role_toggle_bot.py` - 96 lines
**Purpose**: Minimal standalone Discord bot for toggling a private-channel access role. Deprecated — features are now in ChatMaster proper; kept for compatibility. Config via `.env` (`GUILD_ID`, `ROLE_ID`, `DISCORD_TOKEN`), validated at import.
**Language**: Python

##### Module-Level Elements
| Element | Line | Type | Description |
|---------|------|------|-------------|
| GUILD_ID | 14 | constant | Target guild ID from env |
| ROLE_ID | 15 | constant | Access role ID from env |
| TOKEN | 16 | constant | Bot token from env |

##### Functions
| Function | Line | Scope | Async | Description |
|----------|------|-------|-------|-------------|
| on_ready | 30 | event | Yes | Syncs the guild command tree on login |
| toggleaccess | 43 | slash command | Yes | `/toggleaccess` — adds/removes the access role for the invoking member |
| createprivatechannel | 74 | slash command | Yes | `/createprivatechannel` — creates a text channel visible only to the access role (requires Manage Channels) |

---

#### reorder_commands.py — Slash-Command Reorder Utility
**Path**: `reorder_commands.py` - 163 lines
**Purpose**: One-off maintenance script that alphabetizes slash-command blocks inside `app/discord_client.py`, preserving decorators and dependencies.
**Language**: Python

##### Functions
| Function | Line | Scope | Async | Description |
|----------|------|-------|-------|-------------|
| find_command_blocks | 10 | public | No | Regex-scans lines for `@self.tree.command(...)` / `deco_* =` decorators; returns `(name, start_line, end_line)` tuples using indentation to find block ends |
| main | 66 | public | No | Reads `app/discord_client.py`, sorts command blocks alphabetically, rewrites the file |

---

#### reset_ai_disclosure.py — AI-Disclosure Reset Tool
**Path**: `reset_ai_disclosure.py` - 121 lines
**Purpose**: Admin/testing script that clears a user's rows from the `ai_disclosures` table in `bbs_app.sqlite3` so the AI disclosure notice shows again on next LLM interaction. Usage: `python reset_ai_disclosure.py [user_id]` (defaults to the admin user from `config.yaml`).
**Language**: Python

##### Functions
| Function | Line | Scope | Async | Description |
|----------|------|-------|-------|-------------|
| reset_disclosure | 20 | public | Yes | Deletes all AI disclosure records for `user_id` from the SQLite DB (verifies DB and table exist first) |
| get_admin_user_id | 86 | public | No | Reads the admin user ID from `config.yaml` as the default target |

---

#### test_timestamps.py — Timezone Utility Smoke Test
**Path**: `test_timestamps.py` - 152 lines
**Purpose**: Root-level manual test script (not in `tests/`) exercising `app/time_utils.py`: timezone-aware datetimes, ISO formatting, Discord timestamp markup, parsing, and relative/unix conversions. Run directly via its `main()`.
**Language**: Python

##### Functions
| Function | Line | Scope | Async | Description |
|----------|------|-------|-------|-------------|
| test_utcnow | 19 | test | No | Asserts `utcnow()` returns timezone-aware UTC |
| test_now_iso | 28 | test | No | Verifies ISO-string formatting of current time |
| test_discord_timestamps | 37 | test | No | Checks `to_discord_timestamp()` `<t:...>` markup styles |
| test_parse_timestamps | 59 | test | No | Verifies `parse_stored_timestamp()` on DB-stored formats |
| test_format_timestamp | 82 | test | No | Checks `format_timestamp()` output |
| test_relative_time | 97 | test | No | Checks `format_relative()` human-readable deltas |
| test_unix_timestamp | 114 | test | No | Checks `to_unix_timestamp()` conversion |
| main | 124 | public | No | Runs all tests sequentially with printed results |

---

#### Plans/UniversalSearchLLM.py — Search+LLM Prototype
**Path**: `Plans/UniversalSearchLLM.py` - 40 lines
**Purpose**: Standalone prototype (planning artifact, not wired into the bot): augments any LiteLLM-supported model with Serper.dev web-search snippets as context.
**Language**: Python

##### Module-Level Elements
| Element | Line | Type | Description |
|---------|------|------|-------------|
| SEARCH_API_URL | 6 | constant | Serper.dev search endpoint |
| SEARCH_API_KEY | 7 | constant | API key from `SEARCH_API_KEY` env |
| DEFAULT_MODEL | 8 | constant | Default LLM model ID |
| MAX_SNIPPETS | 9 | constant | Max search snippets to include |

##### Functions
| Function | Line | Scope | Async | Description |
|----------|------|-------|-------|-------------|
| web_search | 12 | public | No | POSTs query to Serper.dev; returns title+snippet strings |
| ask_with_search | 25 | public | No | Injects search snippets as context and calls `litellm.completion` |

### Discord Bot Core (`app/discord_client.py`)
**Path**: `app/discord_client.py` - 21,970 lines
**Purpose**: The bot's central hub — a `commands.Bot` subclass (`BBSBot`) registering all slash commands, Discord event handlers, the LLM chat pipeline (mention-gated chat, tool loop, thinking/progress messages), the bot-to-bot command bridge, anti-spam handling, the report interview flow, and startup via `start_discord_bot()`.
**Language**: Python

#### Table of Contents (functional areas)
| Area | First Line |
|------|-----------|
| Module-level helpers & classes | 84 |
| `BBSBot.__init__` & permission/visibility helpers | 339 |
| Anti-spam pipeline | 642 |
| Bot-to-bot command bridge | 849 |
| Chat context, repo awareness & thinking messages | 1861 |
| Channel search & report creation tools | 2392 |
| `setup_hook` & slash-command registration | 3109 |
| Slash commands (by category) | 3217 |
| Lifecycle, background tasks & event handlers | 16853 |
| Report relay & interview flow | 17473 |
| LLM chat message pipeline (`on_message`) | 18184 |
| Rate limiting, admin notifications & auto error reports | 20905 |
| Chatting role, presence & runtime state | 21306 |
| Permissions, poll embeds & stats rendering | 21599 |
| Module entry point | 21920 |

#### Module-Level Functions
| Function | Line | Async | Description |
|----------|------|-------|-------------|
| `_sanitize` | 84 | No | Strips surrogate code points (U+D800–U+DFFF) that make Discord API JSON invalid |
| `_format_markdown_table` | 96 | No | Wraps a markdown table in a code block (Discord doesn't render table syntax) |
| `_format_discord_markdown` | 114 | No | Fixes code fences and converts tables for Discord rendering (nested `convert_tables` 135, `fix_code_block` 169) |
| `_ephemeral_msg` | 195 | No | Prefixes 💨 to mark an ephemeral (user-only) message |
| `_chunk` | 21868 | No | Splits long text into Discord-sized chunks at paragraph/newline/word boundaries |
| `start_discord_bot` | 21920 | Yes | Entry point: inits `Storage` + `BBSBot`, runs the bot (nested `ui_queries_task` 21952) |

Module constant `ALLOWED_BOT_IDS` (line 80) allowlists external bots (Hermes) past the `on_message` bot filter.

#### Module-Level Classes
| Class | Line | Type | Description |
|-------|------|------|-------------|
| `_Session` | 207 | @dataclass | Per-conversation chat state: history, hush flags, bot-loop budget, `in_report` flag |
| `ChatPersonality` | 220 | @dataclass | Active personality applied to a chat message (prompt, search method, tools, `model_override`) |
| `_ChannelContext` | 231 | @dataclass | Rolling buffer of recent channel messages for group-conversation awareness |
| `_ChannelOverrideMessageProxy` | 237 | class | Proxies a message while routing `reply()` (244) to an alternate channel (thread handoff) |
| `SpamBanProposalView` | 252 | discord.ui.View | Persistent ban/dismiss buttons for an anti-spam incident: `interaction_check` 262, `_load` 269, `ban_btn` 286, `dismiss_btn` 314 |

#### `BBSBot` (line 339) — `commands.Bot` subclass

##### Construction & help/permission helpers
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| `__init__` | 340 | No | Sets intents; wires storage, `SpamDetector`, `LLMClient`/`LLMClassifier`, tool registry, `ConversationRouter`, multi-LLM orchestrator, preference/search/context-intelligence managers, rate & emulation state |
| `_normalize_command_name` | 566 | No | Canonicalizes a command name for help lookups |
| `_legacy_help_entry_permission_overrides` | 569 | No | Back-compat permission flags for older help entries |
| `_entry_visible_for_user` | 588 | No | Whether a help entry is visible given user roles/permissions |
| `_is_channel_allowed` | 635 | No | Checks a channel against an allowed-channel-ID list |
| `_get_help_entry` | 858 | No | Fetches a registered help entry by name |
| `_message_mentions_bot` | 861 | No | True if a message mentions the bot |
| `_help_docs_url` | 1338 | No | URL of the hosted help docs site |

##### Anti-spam pipeline
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| `_spam_detector_is_exempt` | 642 | No | Exemption check by author ID (fed to `SpamDetector`) |
| `_is_spam_exempt` | 645 | No | Member-level exemption (roles/permissions) |
| `_record_and_detect_spam` | 662 | Yes | Records each message into the spam buffer and runs detection |
| `_handle_spam_detection` | 698 | Yes | On detection: deletes spam, timeouts author, posts ban proposal to alert channel |
| `_spam_discord_ts` | 820 | No | Formats a datetime as a Discord timestamp for spam alerts |
| `_resolve_spam_alert_channel` | 824 | Yes | Resolves the configured anti-spam alert channel |
| `_safe_fetch_channel` | 833 | Yes | Channel fetch that swallows errors |
| `_register_pending_spam_views` | 840 | Yes | Re-registers persistent `SpamBanProposalView`s after restart |

##### Bot-to-bot command bridge (Hermes integration)
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| `_sanitize_bridge_text` | 849 | No | Truncates/sanitizes text relayed over the bridge |
| `_is_allowlisted_bot_author` | 869 | No | Author is in `ALLOWED_BOT_IDS` / bridge allowlist |
| `_get_allowlisted_bot_conversation_round_limit` | 878 | Yes | Round budget for bot↔bot conversations in a channel |
| `_consume_allowlisted_bot_conversation_turn` | 898 | No | Decrements the bot-loop round budget on a session |
| `_send_chat_response` | 906 | Yes | Sends a chat reply, optionally re-mentioning the allowlisted bot |
| `_log_assistant_reply` | 917 | Yes | Persists the assistant reply to `llm_messages` |
| `_extract_bridge_requester_id` | 951 | No | Pulls the human requester ID out of bridge args |
| `_split_bridge_args` | 958 | No | Splits bridge tokens into named vs positional args |
| `_resolve_bridge_requester` | 974 | Yes | Resolves the requester ID to a guild member |
| `_coerce_bridge_parameter_value` | 1006 | No | Coerces raw arg strings to app-command parameter types |
| `_build_bridge_command_kwargs` | 1024 | No | Builds kwargs for invoking a slash command via the bridge |
| `_resolve_generic_bridge_command` | 1061 | No | Maps bridge tokens to a registered app command |
| `_bridge_render_message_parts` | 1088 | No | Renders content/embeds/files from a bridged command response |
| `_build_bridge_interaction` | 1113 | No | Fakes a `discord.Interaction` (with nested `_BridgeResponse` 1123 / `_BridgeFollowup` 1151) so slash handlers run from a bot message |
| `_invoke_generic_bridge_command` | 1203 | Yes | Executes any bridge-safe slash command through the fake interaction |
| `_is_bridge_requester_allowed` | 1227 | No | Requester/bot allowlist gate for bridge invocations |
| `_format_untrusted_relay_message` | 1245 | No | Wraps relayed output with an untrusted-source banner |
| `_send_bot_bridge_response` | 1266 | Yes | Sends the bridged command's rendered output |
| `_maybe_mirror_for_hermes` | 1287 | Yes | Mirrors mirror-safe command output to Hermes-visible channels |
| `_render_discord_context_text` | 1362 | No | Renders guild/channel/requester context text (used by `/context` and bridge) |
| `_render_help_bridge_text` | 1444 | No | Text rendering of `/help` for the bridge (also `_render_help_inline_bridge_text` 1486) |
| `_render_llm_stats_bridge_text` | 1509 | Yes | Text rendering of LLM stats for the bridge (models variant 1527, semantic status 1544) |
| `_bridge_command_context` | 1564 | Yes | Bridge handler for `cmd context` |
| `_embed_to_text` | 1578 | No | Flattens an embed to plain text |
| `_parse_bridge_args` | 1590 | No | Tokenizes a bridge command line |
| `_maybe_handle_bot_command_bridge` | 1604 | Yes | Main bridge dispatcher: parses `cmd <name> ...` from allowlisted bots and routes to handlers |
| `_bridge_command_ping` / `_help` / `_help_inline` / `_llm_stats` / `_llm_models` / `_semantic_status` | 1736 / 1745 / 1761 / 1771 / 1782 / 1791 | Yes | Dedicated bridge command handlers |

##### Chat context, repo awareness & thinking messages
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| `_extract_mentioned_personalities` | 1801 | Yes | Detects personality names mentioned in a message (multi-LLM routing) |
| `_bbs_hint` | 1861 | No | Appends a random BBS-style command hint to responses |
| `_is_private_channel` | 1885 | Yes | Whether a channel is a user's private channel |
| `_fetch_channel_context` | 1896 | Yes | Fetches recent channel history for context |
| `_build_conversation_from_channel` | 1929 | Yes | Builds the LLM message list from channel history within token budget |
| `_build_group_context` | 2063 | No | Summarizes the rolling `_ChannelContext` buffer for group awareness |
| `_get_indexed_repos_context` | 2113 | Yes | System-context listing of repos indexed via `/repo index` |
| `_detect_repo_reference` | 2159 | No | Detects indexed-repo names mentioned in message content |
| `_send_thinking_message` | 2191 | Yes | Posts a Claude-tribute "thinking" message (delete: 2210) |
| `_format_tool_call_preview` | 2218 | No | One-line preview of a tool call for progress display |
| `_classify_preference_progress` | 2235 | No | Classifies preference-context state for progress phrasing (normalize: 2263) |
| `_build_progress_message` | 2277 | No | Builds the live tool-progress message (update: 2324) |
| `_message_requests_broad_public_search` | 2348 | No | Heuristic: user asked for a broad cross-channel search |
| `_with_target_channel` | 2364 | No | Wraps a message in `_ChannelOverrideMessageProxy` for thread handoff (notice: 2369, resolve: 2376) |

##### Channel search & report creation tools
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| `_get_user_accessible_channel_ids` | 2392 | No | Channels the requesting member can read (privacy gate for search) |
| `_get_tool_settings` | 2414 | Yes | Per-guild tool-loop settings (max iterations/timeouts) |
| `_execute_channel_search` | 2425 | Yes | Runs an LLM-requested cross-channel search with permission filtering |
| `_search_github_duplicates` | 2639 | Yes | Searches GitHub for likely duplicate issues before filing |
| `_execute_report_creation` | 2708 | Yes | Creates a GitHub issue from an LLM report request; `_ReportConfirmView` 2857 (confirm 2881 / cancel 2993 buttons) gates submission |

##### Public-safe report filing (`app/discord_client.py`)
Methods that decide and file a `/report` issue publicly (redacted) or privately; see `app/report_visibility.py`, `app/report_filing.py`, `app/report_consent.py`.

| Method | Line | Async | Description |
|--------|------|-------|-------------|
| `_report_target` | 19347 | Yes | Interview, thread and chat paths: `_resolve_report_target` without a category; a removed row gives a blocked target (`target_changed`) |
| `_resolve_report_target` | 19372 | Yes | The effective `ReportTarget` from one snapshot of the guild's targets (`list_report_target_rows`); with a category, the row or else the `github_issues` fallback (`/report project`); a legacy target, row or fallback, whose repository another server protects is blocked (`target_protected_elsewhere`) |
| `_binding_report_target` | 19466 | No | Applies the policy binding a repository within the guild's snapshot: a private repository configured for it by a row of that guild or the config wins; returns the adopted row's `enabled` too |
| `_unless_protected_elsewhere` | 19450 | Yes | Blocks a legacy target (`target_protected_elsewhere`) when any server protects its repository |
| `_report_target_resolver` | 19521 | No | An async callable that resolves the same target again at filing time; a disabled public target comes back blocked (`target_disabled`) |
| `_report_target_guard` | 19542 | No | The bot-wide lock serialising report target writes with filing |
| `_report_target_refusal` | 19551 | Yes | Reason text when an admin may not save a target: a public flag without a usable private repository, a repository GitHub does not confirm, a plain result that takes protection away from a repository GitHub does not say is private, or a plain target for a repository protected in another server |
| `_with_own_report_issues` | 19696 | Yes | `/reports list by:me`: adds the user's public redacted issues from the main repository |
| `_log_report_target_config` | 19748 | No | Startup log lines for an unusable config private repository, misconfigured public targets and thresholds |
| `_verify_config_private_repo` | 19797 | Yes | Startup check that the fallback target's private repository, whenever one is set, is private |
| `_config_report_target` | 19837 | No | The `github_issues` config as a `ReportTarget` |
| `_ask_report_consent` | 19852 | Yes | Asks the reporter (ephemeral, `ReportConsentView`) to post publicly, file privately or cancel |
| `_decide_report` | 19894 | Yes | Fixed rules, decision model and consent: returns visibility, reason, probabilities |
| `_file_decided_report` | 19949 | Yes | Re-resolves the target, then files the decided report through `file_report_issue` and builds the reporter's reply; a changed target never files publicly; holds the report target lock from the final read through the filing; the 60 s bound covers the read and the GitHub calls, and an answered POST's bookkeeping is let finish (`filing_timeout` otherwise) |
| `_resolve_and_file_locked` | 20054 | Yes | The locked part of `_file_decided_report`: final target read, re-decision without asking (a protected target downgraded to the legacy one files nothing, `target_changed`), `file_report_issue` |
| `_decide_and_file_report` | 20138 | Yes | `_decide_report` then `_file_decided_report`; consent declined files nothing |
| `_file_chat_report_issue` | 20215 | Yes | AI chat report tool filing (Confirm press: screened, may publish with consent; quick path: private, `no_consent`) |
| `_submit_interview_with_consent` | 20590 | Yes | Interview Submit: files the stored draft after the visibility decision |

Module constant `_NOT_POSTED_NOTE` (159): shared "saved here and not posted to GitHub" wording.

##### `setup_hook` & command registration (line 3109)
`setup_hook` (3109) pre-warms model registry caches off the event loop (`_prewarm_model_caches` 3118), then registers every slash command on `self.tree`. Shared closures: `check_bot_permissions` (3136) verifies bot guild permissions, `_add_help` (3177) populates the `help_entries` registry (category + permission + bridge/mirror-safe flags), `_has_access` (3210) filters help visibility, `_is_admin_or_mod` 3266, `_is_admin_user` 3475, `_is_mod_or_admin` 4159.

##### Slash commands (all nested in `setup_hook`; async handlers)
**General / utility**
| Command handler | Line | Description |
|-----------------|------|-------------|
| `ping_cmd` | 3217 | Health check |
| `context_cmd` | 3238 | Shows guild/channel/user context |
| `options_cmd` | 8772 | Per-user display options (full-width tables) |
| `claude_cmd` | 8829 | Toggle/tune Claude-tribute thinking messages |
| `time_cmd` | 8934 | Server time display |
| `emulate_cmd` | 3971 | Admin/mod emulates lower permission level for testing |
| `relay_cmd` | 3784 | Configures report relay mode/audience |
| `toolconfig_cmd` | 3843 | Admin tuning of the tool-loop iteration limit |

**Assets (ANSI art etc.)**: `asset_upload_cmd` 3318, `asset_send_cmd` 3369, `asset_info_cmd` 3432 (helpers `_has_ansi_key` 3275, `_can_upload_ansi` 3285, `_infer_type_and_filename` 3290).

**Admin lifecycle**: `admin_restart_cmd` 3492 (`_do_restart` 3502), `admin_fast_restart_cmd` 3591, `admin_shutdown_cmd` 3623 (`_do_shutdown` 3633), `admin_resync_commands_cmd` 3677.

**Reports (GitHub issue filing)**
| Command handler | Line | Description |
|-----------------|------|-------------|
| `report_project_cmd` | 4215 | File a project report (autocomplete 4164; `_PickView` 4327 screenshot/comment picker with `_CommentModal` 4366) |
| `report_start_cmd` | 4609 | Start interactive report interview (`ContinueOrNewView` 4636) |
| `report_resume_cmd` / `report_preview_cmd` / `report_pause_cmd` | 4705 / 4745 / 4774 | Draft lifecycle |
| `report_drafts_cmd` / `report_abandon_cmd` | 4813 / 4850 | List/abandon drafts |
| `report_from_thread_cmd` | 4900 | Build a report from a thread's messages |
| `report_labels_cmd` | 5019 | List available labels |
| `report_user_cmd` | 5052 | Report a user to moderators |
| `report_list_cmd` | 5182 | List filed issues (autocomplete 5135; `_get_issue_type_and_emoji` 5307) |
| `report_search_cmd` / `report_export_cmd` / `report_resolve_cmd` | 5430 / 5550 / 5634 | Search, export, resolve issues |
| `reports_alerts_cmd` | 5742 | Configure report alert routing |
| `report_admin_add_repo` / `_remove_repo` / `_list_repos` / `_edit_repo` | 7027 / 7139 / 7170 / 7235 | Admin repo registry for reports |
| `report_admin_user_list` / `_user_view` / `_user_resolve` | 7455 / 7531 / 7618 | Admin handling of user reports |


**BBS & contests**
| Command handler | Line | Description |
|-----------------|------|-------------|
| `bbs_location` / `bbs_where` | 6334 / 6343 | Set/view user location |
| `bbs_post` | 6355 | Post to a bound board channel |
| `bbs_leaders` | 6415 | Leaderboard (table builders `build_table` 6516, `make_line` 6555; `_get_admin_mod_ids_for_leaders` 6384) |
| `contest_list` / `contest_view` / `contest_standing` / `contest_progress` | 6667 / 6719 / 6800 / 6944 | Contest browsing (autocompletes 6938, 7046) |
| `contest_create` / `contest_create_goal` | 7064 / 7146 | Create contests (target autocomplete 7214, contest autocomplete 7222) |
| `contest_edit` / `contest_end` | 7247 / 7320 | Manage contests (autocompletes 7299, 7427; `_get_admin_mod_user_ids` 7303) |
| `bbs_streaks` / `bbs_category` / `bbs_badges` | 7432 / 7501 / 7576 | Streaks, category boards, badges |
| `recurring_create` / `recurring_list` / `recurring_delete` | 7653 / 7688 / 7727 | Recurring contest templates |

**Profiles & messaging (BBS social)**
| Command handler | Line | Description |
|-----------------|------|-------------|
| `plan_cmd` / `plans_cmd` | 7829 / 7849 | Set/list user .plan |
| `finger_cmd` / `who_cmd` / `profile_cmd` | 7878 / 7956 / 8017 | User info, online list, profile |
| `away_cmd` / `page_cmd` / `reply_cmd` / `tell_cmd` | 8088 / 8113 / 8145 / 8184 | Away status and paging |
| `whisper_cmd` / `whispers_cmd` | 8211 / 8351 | Private whispers and inbox |
| `wall_cmd` / `search_cmd` | 8502 / 8557 | Public wall; message search |
| `fortune_cmd` / `stats_cmd` | 8681 / 8732 | Daily fortune; user stats |

**News & polls**
| Command handler | Line | Description |
|-----------------|------|-------------|
| `motd_cmd` / `news_view_cmd` / `news_edit_cmd` / `news_delete_cmd` / `news_list_cmd` | 8968 / 9032 / 9084 / 9190 / 9228 | MOTD and news CRUD (`NewsModal` 9100, submit 9126) |
| `poll_create_cmd` | 9303 | Create a poll (standard/ranked/anonymous options) |
| `poll_add_image_cmd` / `poll_remove_image_cmd` | 9420 / 9493 | Option images |
| `poll_publish_cmd` / `poll_close_cmd` / `poll_results_cmd` | 9523 / 9579 / 9619 | Publish/close/results |
| `poll_list_cmd` / `poll_delete_cmd` / `poll_edit_cmd` | 9675 / 9713 / 9750 | Manage polls |
| `vote_cmd` / `polls_list_cmd` | 9820 / 9915 | Vote (with rank support); list open polls |

**Games**: `roll_cmd` 9944, `eightball_cmd` 9995, `quote_cmd` 10025.

**Private channels, keys & roles**
| Command handler | Line | Description |
|-----------------|------|-------------|
| `toggleaccess` | 10145 | Toggle the guild access role |
| `set_private_category` / `get_private_category` | 10214 / 10246 | Private-channel category config |
| `exclude_channel_cmd` / `include_channel_cmd` | 10269 / 10312 | Exclude/include channels from bot features |
| `list_excluded_channels_cmd` / `list_included_channels_cmd` | 10353 / 10445 | List exclusion state |
| `createprivatechannel` / `reclaim` | 10538 / 10687 | Create private channel; reassign ownership |
| `key_grant` / `key_revoke` / `key_list` / `mykeys` | 10766 / 10811 / 10834 / 10860 | Capability-key management |
| `role_list` / `role_join` / `role_leave` | 10885 / 10937 / 11013 | Self-service role toggles (autocomplete 10922) |
| `role_add` / `role_remove` | 11102 / 11175 | Admin joinable-role registry (autocomplete 11086) |
| `channel_require_key` / `channel_remove_requirement` / `channel_check_access` | 11219 / 11258 / 11281 | Key-gated channels |
| `join_channel` | 11307 | Join a key-gated channel |
| `invite_channel` / `uninvite_channel` | 12605 / 12697 | Invite/remove a user to/from a private channel |

**Privacy, compliance & customer**
| Command handler | Line | Description |
|-----------------|------|-------------|
| `register_customer` | 11362 | Link a Discord user to a customer email |
| `invite_server` | 11494 | Server invite link |
| `privacy_info` / `privacy_export` / `privacy_delete` | 11522 / 11600 / 11690 | GDPR-style info/export/delete |
| `compliance_status` | 11775 | AI-compliance status report |
| `data_guild_stats` / `data_export_guild` | 12523 / 12557 | Guild data stats and export |

**Repository indexing**: `repo_index_cmd` 12792, `repo_list_cmd` 12850, `repo_remove_cmd` 12888, `repo_status_cmd` 12940, `repo_access_cmd` 12995, `repo_audit_cmd` 13050.

**Help**: `_visible_entries` 13162, `_build_help_embeds` 13165, `_get_help_docs_url` 13272, `help_cmd` 13285 (`_detail_embed` 13287), autocompletes 13588 / 13617, `help_inline_cmd` 13647.

**AI personalities & LLM management**
| Command handler | Line | Description |
|-----------------|------|-------------|
| `hush_cmd` | 13689 | Silence the bot in the current session |
| `be_cmd` | 13932 | Switch active personality (autocomplete 13747; core `_personality_select` 13786) |
| `personality_create_cmd` | 14097 | Create a personality (autocompletes: personality 13974, model 14012) |
| `personality_show_cmd` | 14313 | Show personality details (autocomplete 14263) |
| `personality_edit_cmd` / `personality_delete_cmd` / `personality_restore_cmd` | 14553 / 14767 / 14819 | Edit/soft-delete/restore |
| `personality_default_cmd` / `personality_select_cmd` | 14873 / 14935 | Guild default; user selection |
| `llm_stats_cmd` / `llm_history_cmd` / `llm_export_cmd` | 14980 / 15033 / 15148 | Usage stats, history, export |
| `llm_models_cmd` / `llm_models_search_cmd` / `llm_models_capabilities_cmd` / `llm_models_refresh_cmd` | 15214 / 15331 / 15382 / 15424 | Model catalog browsing/refresh |
| `llm_upgrade_cmd` | 15482 | Preview/apply model-registry upgrades to personalities |
| `memory_list_cmd` / `memory_delete_cmd` / `memory_export_cmd` | 15624 / 15678 / 15716 | User memory management |
| `chat_export_cmd` | 15819 | Export chat history |

**Multi-LLM channels**: `multi_llm_add` 16003, `multi_llm_remove` 16185, `channel_personalities` 16238, `multi_llm_list` 16288, `multi_llm_clear` 16321, `multi_llm_channels` 16349, `multi_llm_guide_cmd` 16387, `continue_cmd` 16427 (extend bot↔bot rounds), `stop_cmd` 16462.

**Semantic search & anti-spam admin**: `semantic_status` 16511, `semantic_reindex` 16556, `semantic_toggle` 16596; `antispam_status_cmd` 16645, `antispam_enabled_cmd` 16678, `antispam_channel_cmd` 16688.

##### Lifecycle, background tasks & event handlers
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| `on_ready` | 16853 | Yes | Post-login init: syncs commands, restores state, starts loops |
| `close` | 16907 | Yes | Graceful shutdown (saves runtime state) |
| `_cleanup_chatting_roles` | 16922 | Yes | Removes stale "Chatting" roles at startup |
| `_data_retention_cleanup` | 16971 | Yes | Periodic retention purge (tasks loop) |
| `_process_recurring_contests` | 17031 | Yes | Spawns due recurring contests (tasks loop) |
| `_check_expired_polls` | 17107 | Yes | Auto-closes expired polls (before-hook 17154) |
| `on_presence_update` | 17158 | Yes | Tracks presence for `/who` |
| `on_member_join` / `on_member_remove` | 17199 / 17246 | Yes | Welcome/cleanup on membership change |
| `on_app_command_completion` | 17257 | Yes | Logs usage, updates BBS stats, checks goal contests (17309, winner announce 17349) |
| `on_app_command_error` | 17403 | Yes | Central slash-command error handler → auto error report |
| `on_message_edit` | 18383 | Yes | Handles edits re-triggering chat (`_prefix_fallback` 18396) |
| `on_reaction_add` | 21580 | Yes | Builds per-user reaction profiles (`_choose_reaction_for_user` 21559) |

##### Report relay & interview flow
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| `_get_report_relay_destination` | 17473 | Yes | Resolves where report-start notifications relay |
| `_format_report_start_notification` | 17489 | No | Formats the relay notice (notify 17527, chat-log 17593) |
| `_handle_interview_message` | 17636 | Yes | Advances an in-progress report interview from a chat message |
| `_show_interview_submit_preview` | 17760 | Yes | Preview + `SubmitView` 17788 (submit 17793 / edit 17800 / save 17808 / cancel 17816) |
| `_submit_interview_draft` | 17824 | Yes | Files the finished draft as a GitHub issue |
| `_offer_interview_mode` | 17917 | Yes | Offers interview vs quick report (`OfferView` 17929) |
| `_handle_invite_request` | 17963 | Yes | Natural-language private-channel invite detection |
| `_handle_hush_request` | 18042 | Yes | Natural-language hush handling |

##### LLM chat message pipeline
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| `_handle_personality_comparison` | 18095 | Yes | Runs one prompt across multiple personalities side by side |
| `_handle_multi_llm_message` | 18184 | Yes | Orchestrates multi-personality conversations (`on_response` callback 18292) |
| `_resolve_chat_personality` | 18424 | Yes | Resolves the effective `ChatPersonality` (honors `model_override`) |
| `_notify_empty_llm_response` | 18474 | Yes | Notifies user when the LLM returned nothing (see commit 4641f45) |
| `on_message` | 18515 | Yes | **Main chat entry**: bot/bridge gating, spam recording, exclusion checks, mention gating, session routing, context build, thinking message, `AgentLoop` tool execution, response chunking/sending |
| `discord_search_callback` | 19670 | Yes | Nested in `on_message`: executes LLM-requested Discord searches |
| `_on_tool_start` / `_on_tool_end` | 20081 / 20092 | Yes | Nested tool-loop progress hooks updating the progress message |
| `find_json_objects` | 20419 | No | Nested helper extracting JSON tool/action objects from LLM output |

##### Rate limiting, notifications & auto error reports
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| `_consume_rate` | 20905 | Yes | Per-user per-guild rate limiter for chat |
| `_notify_admins` | 20936 | Yes | DMs configured admins |
| `_auto_report_error` | 20948 | Yes | Files an automatic GitHub issue for unhandled errors (admin notice 21031) |
| `_notify_admins_mods_report` | 21078 | Yes | Notifies staff of a new project report (user-report variant 21207) |

##### Chatting role, presence & runtime state
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| `_ensure_chatting_role` | 21306 | Yes | Creates the "Chatting" role if missing (assign 21357, remove 21382) |
| `_update_bot_status` | 21414 | Yes | Updates bot presence/status text |
| `_save_runtime_state` / `_restore_runtime_state` | 21459 / 21489 | Yes | Persists/restores sessions across restarts |

##### Permissions & rendering helpers
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| `_is_admin_user_real` / `_is_moderator_real` | 21599 / 21610 | No | True permission checks ignoring emulation |
| `get_effective_permissions` | 21624 | No | Permissions after applying `/emulate` state (`_is_moderator` wrapper 21662) |
| `_build_poll_embed` | 21675 | Yes | Renders a poll embed (results variant 21748) |
| `_render_user_stats_embed` | 21841 | Yes | Renders `/stats` embed for a user |

> Note: `report_project_cmd` is registered at line **4243** per inventory ordering between `_project_autocomplete` (4164) and `_PickView` (4327); trivial nested formatting helpers (e.g. `medal` 6485, `get_title` 6492, `truncate` 6500, `sanitize_for_table` 6504, `get_member_name` 6508, `get_member_ref` 7372/7444/7523, `strip_for_sort` 10387/10484, `format_goal` 6674, `_parse_dt` 15038/15153, `_fmt` 15552, `label` 15058, `short_desc` 13200, `check` 18229) are omitted from the tables above as non-load-bearing.

### Storage Layer (`app/storage.py`) — 8,953 lines

Async SQLite persistence layer (aiosqlite) — a single `Storage` class exposing all database operations for the bot, plus the embedded schema and command-classification constants. All methods acquire connections from an internal pool via `get_connection()`.

**Module-level constants**

| Constant | Line | Purpose |
|---|---|---|
| `COMMAND_GROUPS` | 13 | Maps category names ("bbs", "social", "games", …) to user-command lists for category leaderboards |
| `MOD_ADMIN_ONLY_COMMANDS` | 39 | Commands excluded from contest stats (mod/admin-only + private-channel commands) |
| `MILESTONE_THRESHOLDS` | 66 | Command-count achievement milestones (100 … 10000) |
| `STREAK_MILESTONES` | 69 | Daily-streak achievement milestones (7 … 365) |
| `SCHEMA` | 71 | Full `CREATE TABLE IF NOT EXISTS` DDL for every table (lines 71–1087) |

**`Storage` class** (line 1089–8951) — methods grouped by the file's own section markers:

#### Initialization, Migrations & Connection Pool (1090–1465)

| Method | Line | Purpose |
|---|---|---|
| `__init__` | 1090 | Stores db_path; sets up 5-connection pool state and optional embedding service hook |
| `init` | 1098 | Creates schema and runs all migrations, preserving existing data |
| `_backup_tables` | 1145 | Snapshots tables before destructive migrations |
| `_migrate_user_keys` / `_migrate_personality_profiles` / `_migrate_contest_events` | 1155 / 1185 / 1221 | Table-shape migrations |
| `_migrate_reports_github_issue` / `_migrate_llm_messages_report_context` / `_migrate_memories_deprecated` | 1244 / 1259 / 1272 | Column-add migrations |
| `_migrate_conversation_isolation` | 1286 | Adds conversation_id isolation to LLM tables |
| `_migrate_profiles_for_guild` / `_migrate_rate_limits_for_guild` / `_migrate_fortune_cache_for_guild` | 1307 / 1340 / 1364 | Retrofit `guild_id` columns for multi-guild isolation |
| `_cleanup_old_rate_limits` | 1387 | Startup purge of stale rate-limit rows |
| `_create_connection` | 1395 | Opens a new aiosqlite connection |
| `get_connection` | 1405 | Async context manager: reuse pooled connection (validated with `SELECT 1`) or create one |
| `close_all_connections` | 1449 | Drains and closes the pool at shutdown |

#### Rate Limiting (1468–1494)

| Method | Line | Purpose |
|---|---|---|
| `record_rate_limit` | 1468 | Records a per-user per-guild LLM request |
| `get_rate_limit_count` | 1478 | Counts requests in a sliding window |
| `cleanup_old_rate_limits` | 1489 | Deletes expired rows |

#### Versioned Assets & Runtime KV (1497–1676)

| Method | Line | Purpose |
|---|---|---|
| `upsert_asset_version` | 1497 | Stores a new version of a named guild asset |
| `get_asset_latest` / `get_asset_version` / `get_asset_meta_and_versions` / `list_assets` | 1548 / 1614 / 1628 / 1579 | Asset retrieval and listing |
| `set_runtime_kv` / `get_runtime_kv` / `del_runtime_kv` | 1658 / 1667 / 1673 | Transient key-value state (survives restarts) |

#### Reports & Suggestions (1679–2701)

| Method | Line | Purpose |
|---|---|---|
| `create_report` | 2030 | Files a project report/suggestion |
| `add_report_comment` / `add_report_support` | 2051 / 2062 | Comments and +1 support votes |
| `update_report_status` / `update_report_github_url` / `update_report_target_repo` | 2074 / 2083 / 2610 | Status, linked GitHub issue, target repo |
| `get_report` / `get_report_comment_count` / `get_report_support_count` / `list_report_comments` | 2112 / 2123 / 2129 / 2135 | Single-report reads |
| `search_reports` / `list_reports` | 2144 / 2197 | Filtered search and listing |
| `add_report_repo` / `remove_report_repo` / `list_report_repos` / `get_report_repo` / `update_report_repo` | 2239 / 2276 / 2286 / 2300 / 2313 | Per-guild GitHub repo configuration for report filing |
| `set_report_visibility` | 2092 | Records a report's visibility decision and reason code |
| `get_report_repo_visibility_or_none` / `get_report_repo_visibility` | 2365 / 2437 | `(public, private_repo)` for a target; the first returns None when there is no row |
| `list_report_target_rows` / `report_repo_protected_anywhere` | 2383 / 2411 | Every target of a guild `(name, repo, enabled, categories, public, private_repo)` in one query; a yes/no cross-guild check that any server (optionally leaving one out) protects a repository |
| `add_report_attachment` / `get_report_attachments` | 2574 / 2597 | Screenshot attachments with AI descriptions |
| `create_user_report` / `get_user_report` / `list_user_reports` / `update_user_report_status` / `count_user_reports` | 2631 / 2651 / 2676 / 2713 / 2738 | Reporting other users (moderation) |
| `get_report_notification_prefs` / `set_report_notification_pref` / `reset_report_notification_pref` | 2756 / 2778 / 2821 | Per-user report-notification opt-outs |
| `create_report_draft` / `get_report_draft` / `update_report_draft` / `get_active_draft_for_user` | 2962 / 3003 / 3043 / 3116 | Interview-system report drafts |
| `add_draft_attachment` / `list_user_drafts` / `update_draft_status` / `delete_report_draft` | 2420 / 2456 / 2513 / 2527 | Draft attachments and lifecycle |
| `create_report_start_event` / `get_report_start_event_for_draft` / `mark_report_start_event_notified` / `list_recent_report_start_events` | 2537 / 2586 / 2621 / 2648 | Auto-detected "report started" events with relevance classification |

#### LLM Sessions, Messages & FTS Search (2704–3341)

| Method | Line | Purpose |
|---|---|---|
| `create_llm_session` / `end_llm_session` | 2704 / 2715 | Session lifecycle per user/scope/channel/conversation |
| `incr_llm_user_chat` / `incr_llm_bot_reply` | 2725 / 2733 | Per-session counters |
| `get_llm_user_totals` / `get_llm_user_recent_sessions` / `get_llm_all_user_totals` / `get_llm_global_totals` | 2741 / 2752 / 2770 / 2785 | Usage stats |
| `log_llm_message` | 2795 | Persists a chat message (with report-context and conversation_id flags) |
| `get_llm_messages_for_channel` | 2840 | Channel history with timestamp/conversation filters |
| `get_llm_messages_for_user` / `get_llm_messages_for_user_range` | 2882 / 2900 | Per-user history reads |
| `get_chat_export_data` | 2925 | Rows for `/chat_export` |
| `_prepare_fts_query` | 2955 | Escapes user text into FTS5 phrase + OR-fallback queries |
| `search_messages_fts` | 2989 | Multi-strategy FTS5/BM25 memory search: exact phrase → OR keywords → cross-scope (core of Context Intelligence) |
| `_execute_fts_search` | 3091 | Single FTS query execution with all filters |
| `search_memories_fts` | 3206 | FTS search over stored memories |
| `migrate_to_fts` | 3244 | Idempotent backfill of FTS tables from existing data |
| `log_bot_interaction` / `get_bot_interactions_for_user` | 3293 / 3325 | Command-usage audit log |

#### Profiles, Boards, Private Channels, Settings, Spam & Keys (3343–3710)

| Method | Line | Purpose |
|---|---|---|
| `set_location` / `get_location` | 3343 / 3352 | BBS user location per guild |
| `bind_board` / `list_boards` / `unbind_board` | 3361 / 3370 / 3375 | Board channel bindings |
| `record_private_channel` / `list_private_channels` / `get_all_private_channel_ids` / `count_private_channels` / `is_owner` / `get_private_owner` | 3385 / 3394 / 3402 / 3412 / 3421 / 3703 | Private-channel ownership records |
| `set_setting` / `get_setting` | 3430 / 3439 | Per-guild settings KV |
| `create_spam_incident` / `set_spam_incident_alert_message` / `get_spam_incident` / `resolve_spam_incident` / `get_pending_spam_incidents` | 3449 / 3473 / 3503 / 3515 / 3523 | Anti-spam incident tracking (`_row_to_incident` helper at 3483); `get_unreported_spam_incidents` / `count_unreported_spam_incidents` list one guild's pending incidents with no review message, posted by `BBSBot._post_unreported_spam_incidents` from `/antispam channel` |
| `exclude_channel` / `include_channel` / `is_channel_excluded` / `list_excluded_channels` | 3536 / 3549 / 3573 / 3582 | Bot channel exclusion list |
| `grant_key` / `revoke_key` / `list_keys` / `has_key` / `use_key` | 3591 / 3600 / 3608 / 3637 / 3660* | Capability keys with uses/expiry (`use_key` at 3662; validity check `_is_key_valid_row` at 3627) |
| `set_channel_requirement` / `get_channel_requirement` / `remove_channel_requirement` / `check_channel_access` | 3821 / 3831 / 3841 / 3847 | Key-gated channel access |

\* `use_key` is at line 3662.

#### Personalities & Multi-LLM (3713–4424)

| Method | Line | Purpose |
|---|---|---|
| `resolve_personality_id` | 3713 | Resolves name/ID/"default" alias to a profile ID (guild-aware) |
| `get_personality_prompt` | 3793 | Fetches system prompt for a profile |
| `get_or_create_invite` / `get_invite_url` | 3804 / 3816 | Cached guild invite URL |
| `register_customer` / `get_registered_customer` / `get_customer_by_email` / `update_customer_verification` | 3863 / 3902 / 3930 / 3958 | ChameleonLabs customer registration linkage |
| `set_multi_llm_config` / `get_multi_llm_config` / `remove_multi_llm_config` / `list_multi_llm_channels` | 3969 / 3989 / 4009 / 4015 | Per-channel multi-LLM model rosters |
| `create_personality` / `update_personality` / `delete_personality` / `restore_personality` | 4036 / 4067 / 4128 / 4143 | Personality CRUD (soft delete/restore) |
| `get_personality` / `get_personality_by_name` / `list_personalities` / `list_personalities_with_models` | 4157 / 4178 / 4212 / 4259 | Personality reads (model_override, temperature, search flags) |
| `start_multi_llm_conversation` / `get_conversation_state` / `update_conversation_round` / `add_user_to_conversation` / `stop_multi_llm_conversation` | 4287 / 4321 / 4347 / 4357 / 4382 | Multi-LLM round-robin conversation state |
| `set_conversation_settings` / `get_conversation_settings` | 4391 / 4407 | Max rounds and compression threshold per channel |

#### Memory System & User Preferences (4427–4809)

| Method | Line | Purpose |
|---|---|---|
| `store_memory` | 4427 | Stores explicit/implicit memories per user/channel/scope/personality |
| `get_memories_for_user` / `get_all_memories` / `delete_memory` / `delete_all_memories` / `get_memory_stats` | 4472 / 4516 / 4566 / 4580 / 4594 | Memory reads and deletion |
| `log_cache_stats` / `get_cache_stats` | 4610 / 4635 | Memory-cache telemetry |
| `store_preference` / `get_user_preferences` / `get_preference` / `delete_preference` / `delete_all_preferences` | 4668 / 4701 / 4740 / 4762 / 4776 | User preference KV per scope |
| `get_preference_context` | 4790 | Formats preferences for injection into LLM context |

#### BBS Social Features (4812–5240)

| Method | Line | Purpose |
|---|---|---|
| `set_user_plan` / `get_user_plan` / `get_all_plans` / `delete_user_plan` | 4812 / 4826 / 4836 / 4846 | `.plan`-style user plans |
| `set_away` / `get_away` / `clear_away` / `get_all_away` | 4856 / 4870 / 4880 / 4889 | Away messages |
| `add_page` / `get_unread_pages` / `get_last_pager` / `mark_page_read` | 4900 / 4914 / 4929 / 4944 | User paging |
| `add_whisper` / `get_unread_whispers` / `mark_whisper_read` / `mark_all_whispers_read` | 4954 / 4968 / 4983 / 4993 | Private whispers |
| `get_unnotified_whispers` / `get_unnotified_whispers_detail` / `mark_whispers_notified` / `count_unread_whispers` / `get_sent_whispers` | 5003 / 5016 / 5031 / 5043 / 5053 | Whisper notification tracking |
| `get_motd` / `set_motd` | 5070 / 5080 | Message-of-the-day cache |
| `add_news` / `get_recent_news` / `get_news_item` / `update_news` / `delete_news` / `get_all_news` | 5095 / 5109 / 5125 / 5135 / 5149 / 5159 | Guild news items |
| `get_todays_fortune` / `set_todays_fortune` | 5175 / 5186 | Daily fortune cache per user/guild |
| `subscribe_to_board` / `unsubscribe_from_board` / `get_user_board_subscriptions` / `get_board_subscribers` | 5197 / 5211 / 5220 / 5230 | Board subscriptions |

#### BBS Stats, Leaderboards & User Options (5243–5530)

| Method | Line | Purpose |
|---|---|---|
| `record_bbs_stat` | 5243 | Logs a command usage event for stats/contests |
| `get_bbs_leaderboard_users` / `_commands` / `_channels` / `_bots` | 5255 / 5290 / 5301 / 5312 | Top-N leaderboards |
| `get_bbs_leaderboard_commands_with_users` / `_channels_with_users` / `_bots_with_users` | 5323 / 5371 / 5419 | Leaderboards with per-user breakdowns |
| `get_bbs_user_rank` | 5467 | A user's rank in the guild |
| `set_user_option` / `get_user_option` / `get_user_options` / `delete_user_option` | 5486 / 5499 / 5510 / 5521 | Per-user option KV |

#### Contests, Goals, Streaks & Achievements (5540–6545)

| Method | Line | Purpose |
|---|---|---|
| `create_contest` / `get_active_contests` / `get_contest` / `update_contest` / `update_contest_status` / `get_contest_by_title` / `get_all_contests_for_guild` | 5540 / 5561 / 5582 / 5603 / 5631 / 5639 / 5657 | Contest CRUD |
| `get_contest_winners` / `get_user_contest_standing` / `get_all_contest_standings` | 5668 / 5723 / 5817 | Standings computed from bbs_stats (mod/admin commands excludable) |
| `get_user_commands_in_group` / `get_all_user_commands` | 5875 / 5881 | Sync helpers over `COMMAND_GROUPS` |
| `get_user_unique_commands` / `check_goal_achieved` / `get_goal_progress` / `complete_goal_contest` / `get_active_goal_contests` | 5890 / 5919 / 5988 / 6063 / 6078 | Goal-based contests (e.g. "use N unique commands") |
| `update_user_streak` / `get_user_streak` / `get_streak_leaderboard` | 6100 / 6183 / 6200 | Daily activity streaks |
| `award_achievement` / `get_user_achievements` / `check_and_award_milestones` | 6220 / 6242 / 6264 | Achievements against `MILESTONE_THRESHOLDS` / `STREAK_MILESTONES` |
| `get_category_leaderboard` / `get_user_category_stats` / `get_category_masters` | 6304 / 6349 / 6370 | Category leaderboards via `COMMAND_GROUPS` |
| `create_recurring_contest` / `get_active_recurring_contests` / `get_due_recurring_contests` / `update_recurring_contest_run` / `deactivate_recurring_contest` / `get_recurring_contest` | 6393 / 6437 / 6459 / 6482 / 6511 / 6521 | Auto-recreated (weekly/monthly) contests |

#### Data Retention & Privacy (6551–6779)

| Method | Line | Purpose |
|---|---|---|
| `purge_old_messages` / `purge_old_interactions` / `purge_old_sessions` | 6551 / 6591 / 6629 | GDPR/CCPA retention purges |
| `anonymize_old_crisis_events` | 6668 | Strips PII from aged crisis events |
| `run_full_data_retention_cleanup` | 6692 | Orchestrates all purge/anonymize steps |
| `get_data_retention_stats` | 6722 | Row counts / oldest-record stats for compliance reporting |

#### Repository Indexing & GitHub Auth (6785–7177)

| Method | Line | Purpose |
|---|---|---|
| `get_repo_knowledge` | 6785 | Returns a `RepositoryKnowledge` instance for repo operations |
| `list_indexed_repositories` / `get_repository_by_url` | 6807 / 6860 | Indexed-repo reads per guild |
| `log_repo_access` / `get_repo_audit_log` | 6905 / 6941 | Repo query audit trail (incl. blocked queries) |
| `set_repo_access` / `get_repo_access` / `revoke_repo_access` / `list_repo_access` | 7005 / 7039 / 7072 / 7086 | Repo access grants with expiry. The `user_id` column holds the principal: a user id, `role:<id>` or `channel:<id>` (`app/repo_access.py`); `get_repo_access_entries` reads every entry a requester's principals hold |
| `store_github_token` / `get_github_token` / `delete_github_token` | 7123 / 7145 / 7162 | Encrypted per-user GitHub tokens |

#### Guild Export, Roles & Polls (7861–8565)

| Method | Line | Purpose |
|---|---|---|
| `export_guild_data` / `get_guild_stats` | 7861 / 7925 | Multi-guild data export and summary stats |
| `add_self_assignable_role` / `remove_self_assignable_role` / `list_self_assignable_roles` / `is_self_assignable` | 7954 / 7972 / 7982 / 8006 | Self-assignable role registry |
| `create_poll` / `get_poll` / `get_polls_for_guild` / `get_published_polls_for_guild` / `get_poll_by_title` | 8017 / 8074 / 8135 / 8175 / 8551 | Poll CRUD/reads |
| `update_poll_option_image` / `get_poll_option_image` / `set_poll_option_url` | 8179 / 8199 / 8215 | Option images (BLOB or URL) |
| `publish_poll` / `close_poll` / `delete_poll` / `update_poll` / `get_expired_polls` | 8229 / 8243 / 8257 / 8510 / 8489 | Poll lifecycle |
| `cast_vote` / `change_vote` / `get_user_votes` | 8266 / 8324 / 8360 | Voting (rank support for ranked choice) |
| `get_poll_results` / `get_poll_voters` | 8384 / 8476 | Result tallying per poll type |

#### Support Bot: Threads, Summaries & Message Index (8569–8951)

| Method | Line | Purpose |
|---|---|---|
| `store_support_thread` / `get_support_thread` / `update_support_thread` / `get_support_threads_by_guild` | 8569 / 8604 / 8636 / 8664 | Support-thread tracking (status, suspected project) |
| `store_thread_summary` / `get_thread_summary` | 8715 / 8749 | Rolling problem/fix/next-step summaries |
| `index_message` | 8779 | Indexes a Discord message (content, jump URL, attachments) for search |
| `search_message_index` | 8819 | FTS5 search over the message index with guild/channel/thread filters |
| `store_duplicate_link` / `get_similar_threads` | 8894 / 8923 | Duplicate/similar-thread linkage with similarity scores |

### LLM & Intelligence Stack (`app/`) — part 1

Core LLM plumbing: the litellm client wrapper, model catalog/registry resolution, multi-LLM orchestration, and the memory/context-retrieval subsystem. Note: `context_intelligence.py` and `memory_manager.py` are **deprecated** (replaced by `retrieval_service.py` and `session_state.py` respectively as of 2026-04-13) but remain wired for reference.

#### llm_client
**Path**: `app/llm_client.py` - 712 lines
**Purpose**: Thin async wrapper around litellm — the single chat-completion path with tool loop, thinking modes, multimodal content, and safety handling.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `LLMBlockedError` (class) | 25 | — | Raised when the provider returns a safety/content-policy block |
| `LLMClient` (class) | 29 | — | Configurable-provider litellm wrapper |
| `__init__` | 39 | No | Reads `LLMSettings`, checks provider auth (Anthropic/Gemini), sets model + api_base |
| `_acompletion_compat` | 117 | Yes | `litellm.acompletion` with self-healing retry for params newer providers reject |
| `build_system_messages` | 147 | No | Builds system messages; strips system entries out of user history |
| `build_llm_kwargs` | 168 | No | Assembles the `litellm.acompletion(**kwargs)` dict: model resolution, temperature, max_tokens, thinking params, api_base |
| `complete` | 229 | Yes | Main completion entry: OpenAI-style messages (str or multimodal arrays), auto-detected plain-language thinking triggers, search/tool execution, returns assistant text |
| `format_content_preview` | 412 | No | Formats message content for logging, handling multimodal parts |
| `chat_simple` | 671 | Yes | Lightweight one-shot call for extraction/classification (no history, tools, or tracking) |

#### llm_pool
**Path**: `app/llm_pool.py` - 124 lines
**Purpose**: Fixed-size thread pool so blocking LLM API calls run concurrently without stalling the asyncio event loop.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `LLMRequestPool` (class) | 15 | — | `ThreadPoolExecutor`-backed pool (default 10 workers) with queueing at capacity |
| `submit` | 35 | Yes | Submit a blocking function to the pool and await its result |
| `shutdown` | 66 | No | Shut down the executor |
| `initialize_pool` | 80 | No | Create the global pool singleton |
| `get_pool` | 98 | No | Fetch the global pool instance |
| `shutdown_pool` | 114 | No | Tear down the global pool |

#### llm_auth
**Path**: `app/llm_auth.py` - 250 lines
**Purpose**: Provider authentication checks: API keys, or gcloud ADC for Vertex AI. API keys only for Anthropic (the Claude Code OAuth path was removed 2026-12-07 for open source).

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `find_gcloud_command` | 21 | No | Locate the `gcloud` binary across platforms |
| `check_anthropic_auth` | 99 | No | Check Anthropic auth (API key or Vertex AI ADC) is configured |
| `check_gemini_auth` | 132 | No | Check Gemini auth (API key or Google ADC) |
| `setup_gemini_auth_headless` | 191 | No | Attempt headless Gemini auth setup |
| `setup_anthropic_auth_headless` | 215 | No | Attempt headless Anthropic auth setup |
| `log_auth_status` | 232 | No | Log auth status for all providers at startup |

#### llm_classifier
**Path**: `app/llm_classifier.py` - 164 lines
**Purpose**: Neutral yes/no/maybe LLM classification without the main chatbot's personality coloring.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `LLMClassifier` (class) | 16 | — | Wraps a small model with a strict YES/NO/MAYBE system prompt |
| `classify` | 57 | Yes | Classify a question (+context) → `"yes" \| "no" \| "maybe"` |
| `query` | 118 | Yes | Raw LLM query returning free-form response text |

#### model_config
**Path**: `app/model_config.py` - 1257 lines
**Purpose**: Per-model configuration — max output tokens, extended thinking/reasoning parameters, family-ref resolution, and token budgeting.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `ModelConfig` (dataclass) | 21 | — | Model ID, provider, token limits, thinking capability flags |
| `EFFORT_MAPPING` (constant) | 758 | — | Maps effort levels to provider-specific thinking parameters |
| `parse_family_ref` | 834 | No | Parse a registry family reference string (e.g. `anthropic/opus`) |
| `resolve_family_ref` | 862 | No | Resolve a family ref to the current concrete model ID in litellm format |
| `resolve_model_name` | 884 | No | Resolve aliases and ensure proper provider prefixes |
| `_config_from_catalog` | 945 | No | Build a `ModelConfig` from the registry-synced catalog (`app.llm_models`) |
| `get_model_config` | 980 | No | Get a model's config, with sensible fallback for unknown models |
| `detect_thinking_request` | 1056 | No | Detect plain-language thinking triggers ("ultrathink", "think hard", …) |
| `get_thinking_params` | 1072 | No | Provider-specific thinking-mode params (`reasoning_effort`, `thinkingBudget`, …) |
| `get_max_tokens_for_model` | 1120 | No | Appropriate max output tokens for a model (default or maximum) |
| `supports_thinking` | 1136 | No | Whether a model supports extended thinking |
| `get_model_info` | 1149 | No | Human-readable capability description |
| `get_input_context_budget` | 1168 | No | Available input-context budget after system prompt + conversation + safety margin |
| `estimate_tokens` | 1212 | No | Rough token estimate (~4 chars/token) |
| `truncate_to_token_budget` | 1230 | No | Truncate text to a token budget, optionally preserving the head |

#### llm_models
**Path**: `app/llm_models.py` - 1239 lines
**Purpose**: Central model/provider catalog (single source of truth) synced from the ChameleonLabs model registry, persisted to `data/llm_models.json`; backs `/llm models` commands.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `ModelCapabilities` (dataclass) | 39 | — | Per-model capability flags (vision, tools, thinking, …) |
| `ModelInfo` (dataclass) | 52 | — | Model metadata: ID, display name, provider, capabilities |
| `LLMProvider` (dataclass) | 67 | — | Provider with its available models |
| `_load_from_file` / `_save_to_file` | 587 / 650 | No | JSON persistence for the catalog |
| `_init_defaults` | 701 | No | Last-resort hand-written defaults when registry + snapshot are unavailable |
| `ensure_loaded` | 727 | No | Lazy-load the catalog (file or defaults); triggers 24h auto-refresh |
| `get_all_providers` / `get_provider` | 755 / 761 | No | Provider accessors |
| `get_all_models` / `get_model` / `get_models_by_provider` | 767 / 773 / 779 | No | Model accessors |
| `search_models` | 788 | No | Regex search with optional provider/capability filters |
| `get_models_with_capability` | 831 | No | Filter models by capability |
| `format_model_table` / `format_capabilities_table` | 861 / 930 | No | Text tables for Discord display |
| `_display_name_from_id` | 972 | No | Derive a human display name from a model ID |
| `refresh_models_from_registry` | 1008 | No | Sync catalog from the ChameleonLabs registry (IDs + capabilities) |
| `refresh_models_from_web` | 1124 | Yes | Legacy refresh entry point (delegates to registry sync) |
| `LLM_MODELS` / `PROVIDER_ALIASES` (constants) | 1142 / 1164 | — | Legacy static validation maps |
| `normalize_provider` / `resolve_provider_filter` | 1169 / 1177 | No | Provider alias/prefix resolution |
| `is_valid_provider` / `is_valid_model` / `validate_provider_model` | 1202 / 1209 / 1217 | No | Provider/model validation for command input |

#### model_registry
**Path**: `app/model_registry.py` - 64 lines
**Purpose**: Project-wired accessor for the ChameleonLabs model registry — resolves current model IDs at runtime with a bundled `model-registry.fallback.json` so calls never raise offline.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `resolve` | 43 | No | `(provider, family)` → current concrete model ID (e.g. `("anthropic","opus")`) |
| `context_window` | 48 | No | Model's context window in tokens, or None |
| `available` | 53 | No | Full curated model-ID list for a provider |
| `get_registry` | 58 | No | Parsed registry dict (live, cached, or bundled fallback) |

#### model_registry_client
**Path**: `app/model_registry_client.py` - 142 lines
**Purpose**: Stdlib-only, vendorable registry client (schema v2) with TTL cache and graceful degradation: fetch → stale cache → bundled fallback → `RegistryError`.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `RegistryError` (class) | 41 | — | Raised only when fetch fails and no fallback is configured |
| `clear_cache` | 65 | No | Drop the in-memory cache (test seam) |
| `get_registry` | 70 | No | Fetch/cache the registry JSON (honors `MODEL_REGISTRY_URL`, 1h TTL) |
| `resolve` | 108 | No | Resolve `(provider, family[, channel])` to the current model ID |
| `context_window` | 132 | No | Context window lookup |
| `available` | 138 | No | Curated model list per provider |

#### model_upgrade
**Path**: `app/model_upgrade.py` - 178 lines
**Purpose**: Pure functions mapping stored concrete model IDs to registry family refs for `/llm upgrade` (dry-run plan + apply), unit-testable without Discord/storage.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `_infer_provider` | 29 | No | Infer registry provider from a bare model ID |
| `family_ref_for_model` | 44 | No | Map a concrete model string to its registry family ref |
| `classify_model` | 97 | No | Classify one stored model string (already-ref / upgradable / unknown) |
| `UpgradeItem` (dataclass) | 116 | — | One planned rewrite (source row, old ID, new family ref) |
| `plan_upgrades` | 126 | No | Build the upgrade plan across personalities + multi-LLM configs |
| `apply_upgrades_to_models_list` | 153 | No | Rewrite a multi-LLM `models_json` list per approved upgrade items |

#### multi_llm_client
**Path**: `app/multi_llm_client.py` - 188 lines
**Purpose**: Fans one request out to multiple providers simultaneously via per-provider `LLMClient` instances and the thread pool.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `MultiLLMClient` (class) | 21 | — | Holds separate OpenAI/Anthropic/Gemini clients |
| `__init__` | 28 | No | Instantiates per-provider `LLMClient`s from settings |
| `complete_multi` | 76 | Yes | Async generator: runs the same messages against a list of `{provider, model, alias}` configs concurrently, yielding `(alias, response, error)` tuples as each finishes (inner `_call_llm` at 160) |

#### multi_llm_pool
**Path**: `app/multi_llm_pool.py` - 589 lines
**Purpose**: Orchestrates multi-round conversations between multiple AI personalities in a channel, with context compression and live user-message injection.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `PersonalityConfig` (dataclass) | 19 | — | One personality: name, system prompt, model override, temperature, search method |
| `MultiLLMPool` (class) | 30 | — | Pool of per-personality LLM clients |
| `compress_context` | 40 | Yes | Summarize long conversation history via LLM to stay under budget |
| `_get_personality_client` | 108 | Yes | Get or lazily create the client for a personality |
| `get_response` | 130 | Yes | One personality's rate-limited response to the current messages |
| `orchestrate_conversation_round` | 169 | Yes | Run one round across all personalities, invoking `on_response` per reply |
| `ConversationOrchestrator` (class) | 271 | — | Manages active multi-personality conversations per channel |
| `load_personalities` | 281 | Yes | Load `PersonalityConfig`s by name from storage (per guild) |
| `queue_user_message` | 313 | Yes | Inject a user message into an active conversation between rounds |
| `start_conversation` | 347 | Yes | Kick off a new conversation for mentioned personalities |
| `_conversation_loop` | 439 | Yes | Internal loop running rounds until max_rounds or stop |
| `continue_conversation` | 534 | Yes | Extend an active conversation by additional rounds |
| `stop_conversation` | 564 | Yes | Cancel the loop and mark the channel conversation stopped |

#### conversation_router
**Path**: `app/conversation_router.py` - 99 lines
**Purpose**: Routes messages into isolated conversation tracks with per-conversation asyncio locks.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `ConversationKey` (frozen dataclass) | 15 | — | Composite key: guild_id / channel_id / thread_id / user_id; `to_db_string` (28) yields the DB `conversation_id` |
| `ConversationRouter` (class) | 33 | — | Lock registry keyed by `ConversationKey` |
| `get_lock` | 40 | Yes | Get or create the lock for a conversation key |
| `get_key` | 47 | No | Derive the `ConversationKey` for a Discord message (DM/thread/channel rules) |
| `cleanup_locks` | 86 | No | Drop locks for conversations no longer active |

#### embedding_service
**Path**: `app/embedding_service.py` - 498 lines
**Purpose**: Semantic search — OpenAI embeddings (via litellm) stored as BLOB numpy arrays in SQLite, with cosine-similarity and FTS5+semantic hybrid search.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `SemanticResult` (dataclass) | 21 | — | One result: message_id, content, role, cosine score |
| `EmbeddingService` (class) | 30 | — | Embedding lifecycle: index, queue, search, stats |
| `ensure_table` | 55 | Yes | Create `message_embeddings` table if missing |
| `embed_text` / `embed_batch` | 80 / 88 | Yes | Generate embeddings for one text / a batch |
| `store_embedding` / `index_message` | 133 / 154 | Yes | Persist an embedding / embed+store a message |
| `queue_message` | 173 | No | Queue a message for background embedding |
| `start_worker` / `stop_worker` | 179 / 231 | Yes | Background batch-embedding worker lifecycle (`_worker` at 184) |
| `reindex_all` | 241 | Yes | Bulk reindex all messages for a guild |
| `search_similar` | 278 | Yes | Cosine-similarity search scoped by guild/channel/threshold |
| `hybrid_search` | 356 | Yes | FTS5 + semantic results merged via `_reciprocal_rank_fusion` (432) |
| `get_stats` | 463 | Yes | Indexing statistics per scope |

#### attachment_memory
**Path**: `app/attachment_memory.py` - 376 lines
**Purpose**: Recalls previously shared images/files when users reference them later ("change the background on that image") by searching Discord history and the DB.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `REFERENCE_PATTERNS` / `CONTINUATION_PATTERNS` / `CROSS_CHANNEL_PATTERNS` (constants) | 18 / 33 / 50 | — | Regexes that gate attachment recall |
| `AttachmentRef` (dataclass) | 60 | — | Reference to a previously shared attachment |
| `message_references_attachment` | 72 | No | Does the message text imply a prior attachment? |
| `is_continuation_message` | 83 | No | Short continuation/choice that may relate to a prior attachment |
| `wants_cross_channel_search` | 97 | No | User asked to search across all channels |
| `find_recent_attachments` | 127 | Yes | Search recent channel messages for attachments |
| `find_attachments_cross_channel` | 179 | Yes | Search across guild channels (bounded per-channel/total) |
| `find_recent_attachments_from_db` | 247 | Yes | DB search scoped to a conversation track |
| `get_referenced_attachments` | 278 | Yes | Top-level entry: resolve which attachments the user likely means |

#### context_intelligence (DEPRECATED)
**Path**: `app/context_intelligence.py` - 883 lines
**Purpose**: Mini-LLM powered "human-like" memory retrieval — deprecated 2026-04-13 in favor of `app/retrieval_service.py` (logs a warning on import); no new features here.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `QueryCache` (class) | 86 | — | TTL'd LRU cache of mini-LLM results keyed by user + message hash + operation |
| `ReferenceDetection` (dataclass) | 166 | — | Result of past-reference detection |
| `ContextIntelligence` (class) | 177 | — | Detection → query generation → FTS search → relevance filtering pipeline |
| `build_smart_context` | 211 | Yes | Main entry: builds injected context (DB first, Discord history fallback) |
| `_detect_past_references` | 339 | Yes | Mini-LLM check for references to past conversations |
| `_might_need_context` | 411 | No | Cheap heuristic pre-filter before LLM calls |
| `_generate_search_queries` | 447 | Yes | Hybrid keyword + mini-LLM semantic query generation (`_extract_keyword_queries` at 503) |
| `_search_for_candidates` | 601 | Yes | Multi-strategy FTS search (exact phrase → OR → cross-channel, permission-scoped) |
| `_filter_relevant_context` | 700 | Yes | Mini-LLM relevance filter over candidates |
| `_format_context_subtly` | 813 | No | Format retrieved context for unobtrusive injection |
| `_call_mini_llm` | 858 | Yes | Shared mini-LLM call for classification/generation subtasks |

#### memory_manager (DEPRECATED)
**Path**: `app/memory_manager.py` - 704 lines
**Purpose**: In-memory session memory cache with "remember"/preference/goodbye detection — deprecated 2026-04-13 in favor of `app/session_state.py` (logs a warning on import).

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `Memory` (class) | 31 | — | One memory entry (user, personality, channel, type, content) |
| `UserSession` (class) | 61 | — | Per-user session with timeout tracking and memory cache |
| `MemoryManager` (class) | 99 | — | Session lifecycle + memory storage/retrieval |
| `start` / `stop` | 171 / 177 | Yes | Background cleanup task lifecycle (`_cleanup_loop` at 193; `_flush_session` at 215 persists to DB) |
| `detect_remember_intent` | 269 | No | Regex detection of explicit "remember this" requests |
| `detect_preference_memory` | 284 | No | Detects preference statements ("always call me X") |
| `detect_goodbye` | 299 | No | Detects the user leaving |
| `should_include_preferences` | 314 | No | Decide when to inject stored preferences |
| `store_memory` | 344 | Yes | Persist a memory (explicit or implicit) |
| `get_relevant_memories` | 400 | Yes | Retrieve memories scored against current context |
| `build_memory_context` | 498 | Yes | Build the memory context string for LLM injection |
| `_calculate_relevance` / `_calculate_word_overlap` | 594 / 619 | No | Relevance scoring (weighted / raw word overlap) |
| `should_send_admin_summary` / `get_memory_summary` | 663 / 681 | No/Yes | Daily admin uncertainty summary gate / per-user stats |

#### intent_classifier
**Path**: `app/intent_classifier.py` - 249 lines
**Purpose**: LLM-first classification of support-channel messages into intents (bug_report, feature_request, help…) with confidence and entity extraction, driving auto-thread creation.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `CLASSIFICATION_SYSTEM_PROMPT` (constant) | 26 | — | ~200-token JSON-only classification prompt |
| `IntentResult` (dataclass) | 69 | — | Intent, confidence, entities; `should_thread` property (77) and `should_thread_at` (81) gate auto-threading |
| `_casual_fallback` | 88 | No | Safe fallback result when classification fails |
| `IntentClassifier` (class) | 97 | — | litellm-based classifier configured per project list |
| `classify` | 137 | Yes | Classify a message (with author + channel context) into an `IntentResult` |
| `_build_user_prompt` / `_parse_response` | 187 / 212 | No | Prompt assembly / strict JSON extraction and validation |

#### message_intent
**Path**: `app/message_intent.py` - 434 lines
**Purpose**: Keyword + LLM-classifier detection of specific user intents: report submissions, invites, hush requests, and interview offers.

| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| `INVITE_KEYWORDS` / `HUSH_KEYWORDS` / `REPORT_START_PATTERNS` (constants) | 19 / 29 / 51 | — | Regex trigger sets |
| `detect_new_report_request` | 61 | No | Does the message start a NEW report request? |
| `classify_report_topic` | 126 | No | Software/product vs non-software report classification (uses `PROJECT_ALIASES` at 88) |
| `detect_complete_report` | 171 | No | Does the message contain a complete report with all required info? |
| `detect_invite_intent` | 303 | Yes | Invite-intent detection; escalates ambiguous cases to `LLMClassifier` |
| `detect_hush_intent` | 354 | Yes | "Be quiet" detection with LLM fallback for ambiguity |
| `detect_interview_offer_opportunity` | 413 | No | Detects messages that suggest offering interview mode (`INTERVIEW_OFFER_PATTERNS` at 398) |

### LLM & Intelligence Stack (`app/`) — part 2

#### Personality Export
**Path**: `app/personality_export.py` - 853 lines
**Purpose**: Generates HTML/PDF exports of personality profiles with ChameleonLabs branding, plus Discord-friendly formatting helpers.
**Language**: Python

##### Functions
| Function | Line | Async | Description |
|----------|------|-------|-------------|
| model_display_with_resolution | 15 | No | Renders a stored model value, resolving family refs (e.g. `anthropic/opus → claude-opus-4-8 (tracks latest)`) |
| _get_logo_base64 | 31 | No | Loads the ChameleonLabs logo as a base64 data URI |
| _get_css_styles | 40 | No | Returns the full themed CSS block (light/dark) for exports |
| _get_theme_script | 422 | No | Returns the JS snippet powering the HTML theme toggle |
| generate_personalities_html | 450 | No | Builds a complete branded HTML document from personality DB tuples |
| generate_personalities_pdf | 595 | No | Renders the export to PDF bytes via weasyprint/reportlab; None on failure |
| split_for_discord | 763 | No | Splits text into ≤1900-char chunks at natural break points (paragraphs > newlines > words) |
| format_personality_for_discord | 814 | No | Formats one personality tuple for Discord display, optionally truncating the system prompt |

#### Preference Manager
**Path**: `app/preference_manager.py` - 531 lines
**Purpose**: User preference storage (name, pronouns, etc.) with semantic intent detection — distinguishes explicit "remember X" (STORE) from casual mentions (INFORMATIONAL) and recall questions (RETRIEVE).
**Language**: Python

##### Data Structures
| Name | Line | Type | Description |
|------|------|------|-------------|
| PreferenceIntent | 24 | Enum | STORE / RETRIEVE / INFORMATIONAL / UNKNOWN intent classification |
| Preference | 33 | @dataclass | A stored preference record (key, value, user/scope) |
| PreferenceIntentResult | 45 | @dataclass | Intent detection result with extracted key/value |

##### `PreferenceManager` (line 53)
Regex-first, LLM-fallback preference engine; only STORE intent writes to the database. Class-level `STORE_PATTERNS` / `PREFERENCE_PATTERNS` regex tables drive detection.

| Method | Line | Async | Description |
|--------|------|-------|-------------|
| __init__ | 132 | No | Binds the Storage backend |
| detect_preference | 141 | No | Regex-extracts a (key, value) preference statement from a message |
| detect_intent | 161 | No | Semantic regex classification into STORE/RETRIEVE/INFORMATIONAL/UNKNOWN |
| detect_intent_with_llm | 230 | Yes | Regex first, then LLMClassifier fallback for ambiguous preference-shaped messages |
| handle_intent | 323 | Yes | Full pipeline: stores on STORE, returns context string for RETRIEVE/INFORMATIONAL |
| detect_and_store | 399 | Yes | Detects and persists a preference from a message |
| get_context | 449 | Yes | Formatted preference string for LLM system-prompt injection |
| list_preferences | 463 | Yes | Lists all of a user's preferences (optionally scoped) |
| delete_preference | 491 | Yes | Deletes one preference by id |
| delete_all | 503 | Yes | Deletes all of a user's preferences |
| get_preference | 514 | Yes | Fetches a single preference value by key |

#### Retrieval Service
**Path**: `app/retrieval_service.py` - 486 lines
**Purpose**: Unified ranked retrieval replacing ContextIntelligence/ChannelSearchManager — a 5-layer cascade (thread → channel → guild FTS5 → semantic placeholder → live Discord history) that stops once `min_results` are found.
**Language**: Python

##### Data Structures
| Name | Line | Type | Description |
|------|------|------|-------------|
| RetrievalIntent | 36 | Enum | Query intent categories for retrieval routing |
| SearchResult | 53 | @dataclass | One ranked hit (content, author, source, relevance_score) |
| RetrievalContext | 65 | @dataclass | Scope for a retrieval call (guild/channel/thread, live channel) |
| ThreadSummary | 74 | @dataclass | Persisted LLM summary of a support thread |
| _CLASSIFY_INTENT_SYSTEM | 87 | constant | System prompt for the intent-classification mini-LLM call |
| _SUMMARIZE_THREAD_SYSTEM | 94 | constant | System prompt for thread summarization |

##### `RetrievalService` (line 105)
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| __init__ | 108 | No | Configures storage, retrieval model, min/max results, fallback toggles |
| retrieve | 130 | Yes | Cascading layers 1–5 until min_results; returns ≤max_results sorted by relevance desc |
| classify_intent | 187 | Yes | Classifies a query into a RetrievalIntent via a short litellm call |
| summarize_thread | 209 | Yes | Summarizes all indexed thread messages via LLM and persists the ThreadSummary |
| index_message | 248 | Yes | Extracts fields from a discord.Message and writes to `message_index` |
| should_index | 288 | No | Policy gate: whether a message belongs in the index (support channels/categories vs index_all) |
| _finalise | 338 | No | Dedupes, sorts, and caps the accumulated results |
| _search_index | 350 | Yes | FTS query against `message_index` scoped by guild/channel/thread/source_type |
| _search_discord_live | 396 | Yes | Layer-5 fallback: keyword-matches live `channel.history()` |
| _fetch_thread_messages | 437 | Yes | Collects indexed thread messages as text for summarization |
| _llm_summarize | 461 | Yes | Raw LLM summarization call over the collected text |

#### Screenshot Describer
**Path**: `app/screenshot_describer.py` - 333 lines
**Purpose**: AI descriptions of screenshots for bug reports using fast multimodal models (2–3 sentences on UI elements/errors), with size/type validation and per-user rate limiting.
**Language**: Python

##### Module-Level Elements
| Element | Line | Type | Description |
|---------|------|------|-------------|
| SUPPORTED_IMAGE_TYPES | 21 | constant | Allowed content types (png/jpeg/gif/webp) |
| MAX_FILE_SIZE | 30 | constant | 10 MB attachment cap |
| RATE_LIMIT_WINDOW / RATE_LIMIT_MAX | 35–36 | constant | Sliding-window rate limit for descriptions |
| get_screenshot_describer | 319 | function | Singleton accessor bound to an LLM client |

##### `ScreenshotDescriber` (line 39)
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| __init__ | 42 | No | Binds the LLM client and initializes rate-limit state |
| _build_prompt | 51 | No | Assembles the description prompt from project/category/title/details |
| _check_rate_limit | 86 | No | Enforces the per-user sliding-window limit |
| validate_attachment | 112 | No | Checks content type, size, and filename before download |
| download_image | 146 | Yes | Fetches image bytes over aiohttp with size guard |
| describe_screenshot | 179 | Yes | Core call: base64-encodes image and gets a (description, error) tuple from the multimodal LLM |
| describe_from_url | 267 | Yes | Convenience wrapper: download then describe |

#### Tool Pipeline
**Path**: `app/tool_pipeline.py` - 385 lines
**Purpose**: Event-driven tool infrastructure — decorator-based tool registry plus a multi-round agentic loop (LLM → tool calls → results → LLM) with iteration and wall-clock safety limits.
**Language**: Python

##### Data Structures
| Name | Line | Type | Description |
|------|------|------|-------------|
| ToolResult | 21 | @dataclass | Standard tool return: content, success/error status, optional deferred_action |
| ToolContext | 31 | @dataclass | Runtime context handed to handlers (channel/guild/user, discord channel, storage, attachment cache) |
| ToolCallRecord | 43 | @dataclass | Audit record per invocation (name, args, status, duration_ms) |
| AgentLoopResult | 53 | @dataclass | Loop outcome: final text, deferred actions, iterations, tool calls, hit_limit, thinking |
| ToolDefinition | 70 | @dataclass | Registered tool: name, description, JSON-schema params, inline/deferred mode, handler |

##### `ToolRegistry` (line 80)
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| register | 86 | No | Decorator factory registering a handler with schema + execution mode (inner `decorator` at 106) |
| get_openai_schemas | 118 | No | Emits OpenAI-style function schemas for litellm |
| execute | 132 | Yes | Runs a named tool with ToolContext under a timeout, normalizing errors to ToolResult |

##### `AgentLoop` (line 177)
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| __init__ | 185 | No | Wires registry, litellm client, max_iterations (5), timeouts, and tool start/end callbacks |
| run | 203 | Yes | The full multi-round loop: call LLM, execute requested tools, feed results back until final text or a safety limit — returns AgentLoopResult |

#### LLM Tools
**Path**: `app/tools.py` - 1536 lines
**Purpose**: Tool-calling support for LLM chatbots: web search, GitHub repo access, file generation, channel/thread/support-history search, and bug-report creation. Split between the new pipeline registry (`get_pipeline_registry`) and legacy litellm definitions (`get_available_tools` + `execute_tool`).
**Language**: Python

##### Module-Level Elements & Attachment Cache
| Element | Line | Type | Description |
|---------|------|------|-------------|
| ALLOWED_BOT_IDS | 21 | constant | Bot IDs permitted to interact (mirrors discord_client) |
| ATTACHMENT_CACHE_TTL | 31 | constant | TTL for the in-memory attachment cache |
| get_cache_manager | 34 | function | Lazy singleton RepoCacheManager |
| cache_attachment | 45 | function | Stores (channel_id, filename) → bytes/mime for lazy tool reads |
| get_cached_attachment | 59 | function | TTL-checked cache lookup |
| list_cached_attachments | 71 | function | Lists cached filenames for a channel |
| ToolExecutionError | 80 | class | Raised when a tool call fails |
| FileGenerationRequest / ChannelSearchRequest / ReportCreationRequest | 84 / 92 / 109 | class | Deferred-action payloads returned to discord_client for it to fulfill |

##### GitHub & Web Helpers
| Function | Line | Async | Description |
|----------|------|-------|-------------|
| web_search | 124 | Yes | Serper-API web search returning formatted snippets |
| validate_repo_url | 173 | No | Validates/normalizes a GitHub repo URL |
| check_github_rate_limit | 212 | Yes | Preflight GitHub API rate-limit check |
| fetch_github_info | 238 | Yes | Fetches README, file tree, and metadata for a repo |
| get_github_file_content | 352 | Yes | Fetches a file (optionally a line range) from a repo |
| search_repository | 464 | Yes | Searches an indexed repo's code/symbols with file-pattern filters |
| list_repository_symbols | 1409 | Yes | Lists functions/classes/methods from an indexed repo, filtered by type/name |

##### Pipeline Registry — `get_pipeline_registry()` (line 558)
Builds a fresh `ToolRegistry` with 8 migrated tools; each handler is an inner closure registered with schema + execution mode.

| Tool (handler) | Line | Mode | Description |
|----------------|------|------|-------------|
| web_search (`_web_search_handler`) | 596 | inline | Serper web search |
| search_channel_messages (`_search_channel_messages_handler`) | 643 | inline | Search current channel history via RetrievalService |
| create_file (`_create_file_handler`) | 720 | deferred | Generate a file attachment (deferred to discord_client) |
| read_attachment_content (`_read_attachment_handler`) | 757 | inline | Read a cached attachment's content |
| create_report (`_create_report_handler`) | 830 | deferred | File a bug report / feature suggestion |
| search_thread_messages (`_search_thread_messages_handler`) | 878 | inline | Search the current thread's indexed messages |
| search_support_history (`_search_support_history_handler`) | 944 | inline | Guild-wide search of past support threads |
| update_thread_status (`_update_thread_status_handler`) | 1010 | inline | Set a support thread's status (open/investigating/waiting/resolved/closed) |

##### Legacy Tool Path
| Function | Line | Async | Description |
|----------|------|-------|-------------|
| get_available_tools | 1043 | No | OpenAI-style definitions for the 4 non-migrated GitHub tools (fetch_github_repo, get_file_content, search_codebase, list_symbols) |
| execute_tool | 1168 | Yes | Legacy dispatcher for LLM tool calls — branches on tool name (still handles create_file/search/report names for back-compat); raises ToolExecutionError on failure |

### Bot Features & Utilities (`app/`) — part 1

Feature modules, compliance subsystem, configuration, and utility helpers under `app/` (alphabetical, `__init__.py` through `image_utils.py`).

#### Package Marker
**Path**: `app/__init__.py` - 1 line
**Purpose**: Empty package marker for the `app` package.


#### Anti-Spam Detection
**Path**: `app/anti_spam.py` - 234 lines
**Purpose**: In-memory spam-burst detection — pure logic with no Discord imports so it is unit-testable in isolation.

##### Module-Level Functions
| Function | Line | Description |
|----------|------|-------------|
| normalize_text | 29 | Lowercase, collapse whitespace, strip |
| fingerprint_parts | 34 | Hash message text + attachment names + URLs into a fingerprint |
| similar | 50 | Fuzzy similarity check between two normalized texts |
| pick_representative | 179 | Chooses the sample message from a detection for evidence |
| build_trigger_summary | 191 | Human-readable summary of what tripped the detector |
| build_proposal_payload | 201 | Builds the moderation-proposal payload (capped at `OTHER_MESSAGES_CAP`, line 176) |

##### Classes
| Class | Line | Description |
|-------|------|-------------|
| MsgRecord | 19 | Dataclass: one observed message (author, channel, fingerprint, snippet) |
| MessageBuffer | 60 | Rolling per-guild buffer of recent `MsgRecord`s (`add` 67, `recent` 74, `authors` 77) |
| DetectorConfig | 82 | Dataclass of thresholds/windows for detection |
| Detection | 94 | Dataclass describing a spam trip (author, fingerprint, matched messages) |
| SpamDetector | 100 | Core detector: `evaluate` (141) applies cross-channel and single-channel window rules via `_trips` (120) / `_matching_in_window` (109); `clear` (172) resets after action |

#### Auto Thread Manager
**Path**: `app/auto_thread_manager.py` - 376 lines
**Purpose**: Automatically creates Discord threads for support requests in configured channels and tracks support-thread metadata in SQLite for similar-thread lookups.

##### Module-Level Elements
| Element | Line | Type | Description |
|---------|------|------|-------------|
| THREAD_PREFIXES | 23 | constant | Intent → thread-name prefix (`[BUG]`, `[HELP]`, …) |
| INTENT_TO_THREAD_TYPE | 30 | constant | Intent → stored thread type |
| MAX_THREAD_NAME_LENGTH | 37 | constant | Discord thread-name length cap |

##### Classes
| Class | Line | Description |
|-------|------|-------------|
| IntentResult | 44 | Dataclass: classified intent + confidence for a message |
| SupportThread | 55 | Dataclass: persisted support-thread metadata row |
| AutoThreadManager | 75 | Orchestrates debounced thread creation and metadata tracking |

##### AutoThreadManager Methods
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| __init__ | 78 | No | Configures support channels/categories, debounce, similar-search options |
| _is_debounced | 113 | No | Per-user debounce check (cleanup at `_cleanup_debounce` 106) |
| is_support_channel | 120 | No | Whether a channel is configured for auto-threading |
| is_thread_on_address_channel | 133 | No | Whether channel uses thread-on-address mode |
| build_addressed_thread_name | 151 | No | Thread name for addressed-message threads (via `_normalize_thread_title` 145) |
| _build_thread_name | 156 | No | Static: composes intent prefix + content/keywords into a name |
| maybe_create_thread | 202 | Yes | Main entry: create a support thread for a message if rules pass |
| ensure_addressed_thread | 281 | Yes | Creates/returns a thread for a bot-addressed message |
| update_thread_status | 297 | Yes | Updates status/summary of a tracked thread |
| get_thread_metadata | 325 | Yes | Fetches `SupportThread` metadata (`_row_to_support_thread` 181) |
| find_similar_threads | 342 | Yes | FTS lookup of similar existing support threads |

#### ChameleonLabs DB Client
**Path**: `app/chameleon_db.py` - 235 lines
**Purpose**: Async PostgreSQL client for the external ChameleonLabs database — verifies user registrations and syncs customer info.

##### Classes & Functions
| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| ChameleonLabsDB | 16 | — | Pooled asyncpg client wrapper |
| ChameleonLabsDB.connect | 30 | Yes | Opens the connection pool |
| ChameleonLabsDB.close | 81 | Yes | Closes the pool |
| ChameleonLabsDB.is_connected | 89 | No | Property: connection state |
| ChameleonLabsDB.find_user_by_email | 93 | Yes | Looks up a ChameleonLabs user by email |
| ChameleonLabsDB.check_app_access | 135 | Yes | Whether a user has access to a given app |
| ChameleonLabsDB.get_user_subscription_status | 174 | Yes | Fetches subscription status for a user |
| get_chameleon_db | 211 | No | Module-level singleton accessor |
| close_chameleon_db | 229 | Yes | Closes the singleton |

#### Channel Search (DEPRECATED)
**Path**: `app/channel_search.py` - 534 lines
**Purpose**: Cross-channel message search (Discord live history + stored LLM conversations). **Deprecated 2026-04-13** — replaced by `app/retrieval_service.py` (`RetrievalService`); retained for reference, do not extend.

##### Classes
| Class | Line | Description |
|-------|------|-------------|
| SearchResult | 32 | Dataclass: one matched message with relevance score |
| SearchRequest | 47 | Dataclass: parsed search query + scope options |
| ChannelSearchManager | 58 | Search orchestrator |

##### ChannelSearchManager Methods
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| detect_search_intent | 104 | No | Detects natural-language search requests in a message |
| _clean_query | 161 | No | Strips filler words from the extracted query |
| search_discord | 177 | Yes | Searches live Discord channel history (permission-aware) |
| search_stored | 297 | Yes | Searches stored LLM messages via FTS |
| combined_search | 356 | Yes | Merges Discord + stored results |
| _calculate_relevance | 410 | No | Word-overlap relevance scoring |
| format_results | 444 | No | Plain-text result formatting |
| format_results_embed | 487 | No | Discord embed result formatting |

#### Command Validator
**Path**: `app/command_validator.py` - 427 lines
**Purpose**: Command hallucination prevention — defines the canonical command sets (`AVAILABLE_COMMANDS`, `USER_COMMANDS`, `MODERATOR_COMMANDS`) and filters/annotates LLM output that mentions bot commands.

##### Functions
| Function | Line | Description |
|----------|------|-------------|
| filter_hallucinated_commands | 162 | Rewrites LLM references to nonexistent commands (inner `replace_invalid` 176) |
| filter_unauthorized_commands | 194 | Removes admin/mod command mentions the asking user can't run |
| get_command_list_for_prompt | 266 | Permission-filtered command list for system prompts |
| get_command_awareness_prompt | 287 | Full "these commands exist" prompt block |
| build_command_context | 349 | Injects relevant help entries when a message mentions commands |

#### Compliance Package
**Path**: `app/compliance/__init__.py` - 23 lines
**Purpose**: Package init re-exporting the four compliance components (`AIDisclosureManager`, `CrisisProtocol`, `HealthCareFilter`, `ComplianceMetrics`) covering SB-243, EU AI Act, BOT Act, AB-489, GDPR/CCPA, and minor-protection requirements.

#### AI Disclosure Manager
**Path**: `app/compliance/ai_disclosure.py` - 361 lines
**Purpose**: AI identity disclosure per SB-243 / BOT Act / EU AI Act Art. 52 — multi-language templates (`DISCLOSURE_TEMPLATES`, line 23) shown on first interaction and periodically.

##### AIDisclosureManager Methods (class at line 117)
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| _detect_user_locale | 132 | No | Picks disclosure language from user locale |
| should_show_disclosure | 150 | Yes | Whether this user is due a disclosure (first contact / re-show interval) |
| record_disclosure | 184 | Yes | Persists a shown/acknowledged disclosure event |
| get_disclosure_embed | 218 | No | Full disclosure embed in the given language |
| get_short_disclosure | 243 | No | One-line disclosure suffix |
| get_help_notice | 256 | No | Help-text AI notice |
| show_disclosure_if_needed | 269 | Yes | Convenience: check + send + record |
| get_disclosure_stats | 308 | Yes | Aggregated disclosure counts for reporting |

#### Crisis Protocol
**Path**: `app/compliance/crisis_protocol.py` - 533 lines
**Purpose**: Suicide/self-harm detection and response (SB-243, UK Online Safety Act) — layered keyword + LLM classification, crisis-resource responses, and moderator escalation.

##### Module-Level Elements
| Element | Line | Type | Description |
|---------|------|------|-------------|
| LLM_CLASSIFICATION_THRESHOLD | 25 | constant | Keyword-risk floor before invoking the LLM classifier |
| CRISIS_KEYWORDS | 28 | constant | Regex patterns tiered by risk level |
| FORBIDDEN_METHOD_PATTERNS | 62 | constant | Patterns that must never be echoed back |
| CRISIS_HOTLINES | 70 | constant | Region-specific hotline directory |

##### Classes & Methods
| Symbol | Line | Async | Description |
|--------|------|-------|-------------|
| CrisisDetection | 111 | — | Dataclass: detection result (risk level, method, confidence) |
| CrisisProtocol | 121 | — | Orchestrates detection → response → escalation |
| CrisisProtocol.detect_crisis | 148 | Yes | Main pipeline: keywords (`_keyword_detection` 209, `_check_forbidden_methods` 241) then LLM (`_llm_risk_assessment` 249) |
| CrisisProtocol.get_crisis_response | 283 | No | Builds locale-aware crisis-resource response by risk level |
| CrisisProtocol.handle_crisis_message | 354 | Yes | Sends resources, records event (`_record_crisis_event` 414), escalates |
| CrisisProtocol._escalate_to_moderators | 439 | Yes | DMs admins/mods about high-risk detections |
| CrisisProtocol.get_crisis_stats | 483 | Yes | Crisis-event aggregates for compliance reporting |

#### Healthcare Filter
**Path**: `app/compliance/health_filter.py` - 337 lines
**Purpose**: AB-489 healthcare-impersonation prevention — blocks medical professional titles in persona names and injects medical disclaimers on health-topic responses.

##### Module-Level Elements
| Element | Line | Type | Description |
|---------|------|------|-------------|
| FORBIDDEN_TITLES | 21 | constant | Healthcare titles blocked in persona names, by severity |
| ALLOWED_WITH_DISCLAIMER | 39 | constant | Titles permitted with an added disclaimer |
| MEDICAL_TOPIC_PATTERNS | 46 | constant | Regexes flagging medical content |
| MEDICAL_DISCLAIMERS | 57 | constant | Multi-language disclaimer text |

##### HealthCareFilter Methods (class at line 91; result dataclass `HealthFilterResult` at 82)
| Method | Line | Description |
|--------|------|-------------|
| check_persona_name | 114 | Validates a persona name/description against forbidden titles |
| check_message_content | 182 | Detects medical topics in user content |
| get_medical_disclaimer | 215 | Localized disclaimer text |
| validate_system_prompt | 227 | Rejects system prompts that impersonate healthcare providers |
| get_safe_alternatives | 247 | Suggests compliant alternatives for a blocked title |
| add_disclaimer_to_response | 272 | Appends/inlines a disclaimer on medical responses |
| should_block_response | 296 | Whether an LLM response crosses into blocked medical advice |
| get_health_filter_stats | 323 | Filter hit counters |

#### Compliance Metrics
**Path**: `app/compliance/metrics_collector.py` - 423 lines
**Purpose**: Collects and aggregates compliance metrics for regulatory reporting (SB-243 OSP reports, EU AI Act transparency, internal audits).

##### ComplianceMetrics Methods (class at line 36; report dataclass `ComplianceReport` at 22)
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| record_metric | 48 | Yes | Stores one metric datapoint with period + metadata |
| get_disclosure_metrics | 80 | Yes | Disclosure counts/rates over N days |
| get_crisis_metrics | 135 | Yes | Crisis events by risk level, escalations, hotline clicks |
| get_privacy_metrics | 211 | Yes | GDPR/CCPA request metrics |
| get_minor_protection_metrics | 250 | Yes | Minor-protection metrics |
| generate_osp_report | 304 | Yes | Builds a `ComplianceReport` for a period (persisted via `_store_report` 352) |
| get_system_health_score | 365 | Yes | Composite compliance-health score |
| export_metrics_json | 404 | Yes | JSON export of all metric groups |

#### Configuration
**Path**: `app/config.py` - 593 lines
**Purpose**: Typed configuration model — one dataclass per feature area, loaded from `config.yaml` (falling back to `config.example.yaml` + `DISCORD_TOKEN` env) with model IDs resolved through `app/model_registry.py`.

##### Settings Dataclasses
| Class | Line | Configures |
|-------|------|-----------|
| BotCommandBridgeSettings | 9 | Bot-to-bot command bridge (allowed bots/channels/commands) |
| EphemeralMirrorSettings | 21 | Mirroring ephemeral bot replies |
| DiscordSettings | 29 | Token (repr-suppressed), guild, intents, scope |
| ThemeSettings | 46 | Retro BBS theme options |
| AppSettings | 54 | General app options |
| LLMSettings | 60 | Providers, models, rate limits, thinking options |
| AntiSpamSettings | 117 | Spam-detector thresholds/windows |
| SemanticSearchSettings | 132 | Embedding/semantic search options |
| AIDisclosureSettings | 144 | Disclosure feature toggles |
| CrisisProtocolSettings | 153 | Crisis detection thresholds/escalation |
| HealthFilterSettings | 166 | Healthcare filter toggles |
| MinorProtectionSettings | 174 | Minor-protection options |
| PrivacySettings | 182 | GDPR/CCPA privacy controls |
| MetricsSettings | 190 | Compliance metrics collection |
| ChameleonLabsSettings | 199 | External ChameleonLabs DB connection |
| GitHubIssuesSettings | 229 | `/report` → GitHub issues integration |
| ReportAutomationSettings | 236 | Automated report handling |
| ComplianceSettings | 246 | Container for the compliance sub-settings |
| SupportSettings | 256 | Auto-thread support channels |
| RetrievalSettings | 270 | Retrieval/memory service options |
| ThreadOnAddressSettings | 283 | Thread-on-address channel behavior |
| AppConfig | 290 | Root config; `AppConfig.load(path)` (staticmethod, line 306) parses YAML into the full tree |

#### Conversation Context
**Path**: `app/conversation_context.py` - 133 lines
**Purpose**: Conversation-history compression utilities to reduce LLM token usage.

##### Functions
| Function | Line | Description |
|----------|------|-------------|
| compress_conversation_context | 6 | Keeps recent + system messages, trims the middle of long histories |
| should_include_full_history | 60 | Detects when a message needs the full history (references past context) |
| estimate_token_count | 81 | Rough token estimate for a message list |
| smart_truncate_message | 96 | Truncates one message at sentence/word boundaries |

#### GitHub Issues Client
**Path**: `app/github_issues.py` - 636 lines
**Purpose**: GitHub Issues integration for the `/report` command — creates/searches/closes issues via the REST API using `GITHUB_TOKEN` from env.

##### Module-Level Elements
| Element | Line | Type | Description |
|---------|------|------|-------------|
| CATEGORY_TO_LABEL | 17 | constant | Report category → GitHub label |
| EXCLUDED_LABELS | 24 | constant | Internal labels hidden from user selection |
| USER_LABELS | 30 | constant | User-selectable labels with descriptions |
| PRIORITY_ALIASES | 42 | constant | Priority synonyms → canonical labels |
| CLOSE_REASONS | 75 | constant | Valid close reasons |
| resolve_label | 50 | function | Maps free text to a canonical label |
| format_label_list | 64 | function | Formats user-selectable labels for display |

##### GitHubIssueClient Methods (class at line 84)
| Method | Line | Async | Description |
|--------|------|-------|-------------|
| is_configured | 100 | No | Property: repo + token present |
| create_issue | 104 | Yes | Creates an issue with reporter attribution + labels |
| add_comment | 191 | Yes | Comments on an issue |
| search_issues | 230 | Yes | Search API query with state/label filters |
| list_issues | 304 | Yes | Lists issues by state/labels |
| get_issue | 374 | Yes | Fetches one issue |
| close_issue | 422 | Yes | Closes with reason + optional comment |
| reopen_issue | 479 | Yes | Reopens with optional comment |
| upload_image | 526 | Yes | Uploads an image to the repo (contents API) for embedding in issues |
| is_public_repo | 602 | Yes | Checks repo visibility before linking users to it |

#### Help Documentation Generator
**Path**: `app/help_generator.py` - 1593 lines
**Purpose**: Generates pre-built help docs (markdown + interactive/dark/light HTML) per access level at bot startup; output in `Docs/generated/`, hosted at docs.chameleonlabs.ai.

##### HelpGenerator Methods (class at line 19)
| Method | Line | Description |
|--------|------|-------------|
| __init__ | 22 | Takes help entries + admin/user/mod command-name sets and output dir |
| categorize_commands | 43 | Splits entries into user/moderator/admin sets |
| generate_markdown | 79 | Writes one markdown doc for a command set |
| generate_html_interactive | 150 | Writes the searchable interactive HTML page |
| _generate_interactive_html_template | 187 | The 600-line embedded HTML/CSS/JS template |
| generate_html_dark | 790 | Static dark-theme HTML variant |
| generate_html_light | 996 | Static light-theme HTML variant |
| _escape_html | 1198 | HTML-escapes help text |
| generate_all | 1276 | Generates every doc for every access level |

##### Module-Level Functions
| Function | Line | Description |
|----------|------|-------------|
| generate_help_docs | 1340 | Convenience wrapper: build a `HelpGenerator` and run `generate_all` |
| generate_index_html | 1390 | Builds the docs-site index page (page list in `_DOCS_PAGES`, line 1362) |

#### Multi-LLM HTML Guide Generator
**Path**: `app/html_guide_generator.py` - 573 lines
**Purpose**: Generates the hosted Multi-LLM conversation guide HTML. **Maintenance**: command names/parameters are hardcoded — must be updated whenever the personality/multi_llm commands change in `discord_client.py`.

##### Functions
| Function | Line | Description |
|----------|------|-------------|
| generate_multi_llm_guide_html | 20 | Full HTML guide for `/personality`, `/multi_llm`, `/be`, `/personalities` |
| generate_basic_summary | 554 | Short text summary of the multi-LLM feature |

#### File & Image Utilities
**Path**: `app/image_utils.py` - 646 lines
**Purpose**: Attachment handling for multimodal LLM support — MIME detection, size limits, download, base64 encoding, and provider-specific content-block construction for images, PDFs, and documents.

##### Module-Level Elements
| Element | Line | Type | Description |
|---------|------|------|-------------|
| SUPPORTED_IMAGE_TYPES | 17 | constant | Vision-model image MIME types |
| SUPPORTED_DOCUMENT_TYPES | 23 | constant | PDF/text/office document MIME types |
| MAX_IMAGE_SIZE | 49 | constant | Image size cap |
| MAX_DOCUMENT_SIZE | 50 | constant | Document size cap |
| _MIME_LABELS | 110 | constant | MIME → human-readable format labels |

##### Functions
| Function | Line | Async | Description |
|----------|------|-------|-------------|
| get_mime_type | 53 | No | Resolves MIME type from filename |
| get_supported_formats_text | 144 | No | User-facing supported-formats list |
| is_supported_image | 173 | No | Image MIME check |
| is_supported_document | 186 | No | Document MIME check |
| is_supported_file | 201 | No | Combined support check |
| download_attachment | 214 | Yes | Downloads an attachment with size enforcement |
| encode_image_base64 | 255 | No | Base64-encodes image bytes |
| create_image_content | 268 | No | Builds a multimodal image content block |
| extract_odt_text | 302 | No | Extracts text from ODT files |
| extract_docx_text | 328 | No | Extracts text from DOCX files |
| create_document_content | 356 | No | Builds provider-specific document content (PDF native vs. extracted text, token caps, metadata-only mode) |

### Bot Features & Utilities (`app/`) — part 2

#### errors
**Path**: `app/errors.py`
**Purpose**: `UserFacingError`, the marker for an exception whose message we wrote and may be shown. `_error_reply` in `discord_client.py` shows only such messages and names the type of any other exception (#142); `repo_knowledge`'s `RepoUserError` and `RepoIndexError` and the bridge's `_BridgeSafeError` subclass it, and so does `tools.ToolExecutionError`. `safe_error_text(exc)` gives a tool result the message of a `UserFacingError` and only the type of anything else, since the model can repeat a tool result in a reply. `tests/test_no_exception_text_in_replies.py` fails on a new reply that formats exception text.

#### logging_setup
**Path**: `app/logging_setup.py` - 116 lines
**Purpose**: Configures application logging: rotating file handler plus console output, with noise filters for chatty loggers.
**Language**: Python

| Function | Line | Scope | Description |
|----------|------|-------|-------------|
| _drop_logger_names | 7 | private | Returns a `logging.Filter` that drops records from the named loggers |
| _suppress_discord_reconnection_errors | 14 | private | Filter suppressing discord.py reconnection error tracebacks on console (file logs keep them) |
| setup_logging | 60 | public | Configures root logger: rotating file handler + console handler with the above filters |

#### native_search (DEPRECATED)
**Path**: `app/native_search.py` - 101 lines
**Purpose**: Provider-native web search tool definitions (Anthropic/Google native, Serper fallback for OpenAI). **Deprecated 2026-04-13 — replaced by `app/retrieval_service.py` (RetrievalService)**; retained for reference, logs a deprecation warning on import.
**Language**: Python

| Function | Line | Scope | Description |
|----------|------|-------|-------------|
| resolve_search_method | 27 | public | Picks native vs Serper search for a model, honoring the requested method |
| get_native_search_tools | 65 | public | Returns provider-native web-search tool definitions for the model (executed server-side by the provider) |

#### pdf_guard
**Path**: `app/pdf_guard.py` - 201 lines
**Purpose**: Reads PDF text in a separate, memory-capped child process with a time limit, a size limit and a cap on parallel parses, so a hostile or broken PDF cannot exhaust the bot's memory or crash it. Used by `image_utils.create_document_content` and `tools._attachment_text`.
**Language**: Python

| Element | Line | Type | Description |
|---------|------|------|-------------|
| MAX_PDF_BYTES / PDF_PARSE_TIMEOUT / PDF_MEMORY_LIMIT_BYTES / PDF_MAX_PARALLEL | 35-42 | constants | Size, time, memory and parallelism limits |
| PdfRefused | 56 | class | Raised when a PDF is not read; `kind`, `user_reason`, `retry` |
| PdfText | 69 | dataclass | Pages read, total pages, page where the read stopped |
| extract_pdf_text | 89 | function | Blocking; call from a worker thread. Refuses, or returns the text |
| _run_worker | 134 | function | Runs `pdf_worker.py` with a minimal environment and maps its exit to a result or a refusal |

#### pdf_worker
**Path**: `app/pdf_worker.py` - 197 lines
**Purpose**: The child process `pdf_guard` runs (`python -I`). Caps its own memory (RLIMIT_AS on Linux, a job object on Windows), then extracts page text with pypdf. Imports nothing from `app` except `pdf_compat.py`, loaded by file path.
**Language**: Python

| Function | Line | Description |
|----------|------|-------------|
| cap_memory | 101 | Caps this process's memory; False where no cap can be set |
| install_pdf_compat | 115 | Installs `pdf_compat`'s pypdf fixes in the child |
| extract | 129 | Page text with page, character and line-range stopping rules |
| main | 166 | Reads the JSON header and PDF from stdin, writes one JSON reply |

#### poll_utils
**Path**: `app/poll_utils.py` - 184 lines
**Purpose**: Poll result processing — Instant Runoff Voting (IRV) tallying for ranked-choice polls.
**Language**: Python

| Function | Line | Scope | Description |
|----------|------|-------|-------------|
| tally_ranked_choice | 14 | public | IRV tally: eliminates lowest option per round, redistributes votes; returns winner, per-round results, final counts |
| format_ranked_results | 143 | public | Formats IRV results (rounds/eliminations/winner) into a Discord-friendly text block |

#### repo_cache
**Path**: `app/repo_cache.py` - 380 lines
**Purpose**: Local file-based cache for GitHub API responses (metadata, file content, search results) to reduce rate-limit impact.
**Language**: Python

**Class `RepoCacheManager`** (line 19) — manages the `.repo_cache` directory with TTL-based expiry.

| Method | Line | Async | Description |
|--------|------|-------|-------------|
| __init__ | 22 | No | Sets cache dir (default `.repo_cache`) and default TTL (3600 s) |
| _ensure_cache_structure | 33 | No | Creates cache subdirectories |
| _get_cache_key | 44 | No | Hashes owner/repo/cache_type into a cache key |
| _get_cache_path | 57 | No | Maps cache key to a file path |
| _is_expired | 72 | No | TTL check against file mtime |
| get_metadata / set_metadata | 89 / 116 | Yes | Read/write cached repo metadata JSON |
| get_file_content / set_file_content | 136 / 175 | Yes | Read/write cached file content, validated by content hash |
| invalidate_repo | 207 | Yes | Removes all cache entries for a repo |
| get_cache_stats | 235 | No | Returns entry counts and sizes |
| cleanup_expired | 264 | Yes | Deletes entries older than TTL |
| get_search_results / set_search_results | 290 / 317 | Yes | Read/write cached `SearchResponse` objects |
| _serialize_search_response / _deserialize_search_response | 333 / 355 | No | SearchResponse ↔ JSON conversion |

#### repo_config_parser
**Path**: `app/repo_config_parser.py` - 92 lines
**Purpose**: Parses per-repository `.chatmaster.yaml` config files letting repo owners define ignore/redact patterns and strict mode.
**Language**: Python

| Class / Method | Line | Description |
|----------------|------|-------------|
| RepoConfig (@dataclass) | 18 | ignore_patterns, redact_patterns, strict_mode |
| RepoConfig.should_ignore | 24 | fnmatch a path against ignore patterns |
| RepoConfig.should_redact | 28 | fnmatch a path against redact patterns |
| RepoConfigParser | 33 | Loader/validator for the YAML file |
| RepoConfigParser.load (classmethod) | 39 | Finds and parses `.chatmaster.yaml` in a repo root; returns RepoConfig (defaults if absent) |
| RepoConfigParser._find_config_file | 61 | Locates the config file among accepted names |
| RepoConfigParser._parse_config_data | 70 | Validates YAML data into RepoConfig |

#### mention_guard
**Path**: `app/mention_guard.py`
**Purpose**: Stops the bot from ever pinging `@everyone` or `@here` (ops #174). `install()` patches discord.py's payload builders in every module that imports them; `harden_payload` removes `everyone` from `allowed_mentions` (adding a users-only one when missing) and runs `neutralize_mass_mentions` over message, embed, component and thread-name text (same length, so Discord's limits still hold; select-option values kept); each rewrite logs a warning naming guild, channel and user from `cost_audit.current_scope()`; `install()` logs CRITICAL if any discord.py reference stays unguarded. `SAFE_ALLOWED_MENTIONS` is the client-wide default passed in `BBSBot.__init__`.

#### repo_access
**Path**: `app/repo_access.py`
**Purpose**: Who a repository access grant is for (user, `role:<id>`, `channel:<id>` principal keys) and which grant applies. `RepoRequester` holds a requester's live roles and channel lineage (`requester_from_channel`); `best_grant` picks the highest current level. Used by `authorize_indexed_repo` and `usable_indexed_repos` in `tools.py`, `RepositoryKnowledge.check_access`, and `/repo access` and `/repo status` in `discord_client.py`.

#### repo_aliases
**Path**: `app/repo_aliases.py`
**Purpose**: Acronyms for indexed repositories (ImageAI is IAI), derived from the repository names of one server. Pure helpers: `derive_acronym`, `build_alias_map`, `alias_for`, `find_alias`. Used by `_get_indexed_repos_context` and `_detect_repo_reference` in `discord_client.py`.

#### repo_knowledge
**Path**: `app/repo_knowledge.py` - 974 lines
**Purpose**: Repository indexing engine for `/repo index` — clones GitHub repos, extracts files/symbols/docs into SQLite, and enforces security-filtered access.
**Language**: Python

**Data classes**

| Name | Line | Type | Purpose |
|------|------|------|---------|
| RepositoryInfo | 37 | @dataclass | Indexed-repo record (url, owner, mode, commit SHA, …) |
| FileInfo | 56 | @dataclass | Indexed-file record |
| SymbolInfo | 69 | @dataclass | Extracted-symbol record |

**Class `RepositoryKnowledge`** (line 83) — orchestrates cloning, indexing, and querying; takes storage, RepoCacheManager, clone dir, and RepoSecurityFilter (`__init__` line 86).

*Indexing lifecycle*

| Method | Line | Async | Description |
|--------|------|-------|-------------|
| index_repository | 111 | Yes | Full pipeline: parse URL → clone/pull → fetch metadata → create index → extract files/symbols/docs |
| update_repository | 200 | Yes | Re-pulls and re-indexes an existing repo |
| remove_repository | 237 | Yes | Deletes index rows and optionally the local clone |

*Queries*

| Method | Line | Async | Description |
|--------|------|-------|-------------|
| get_repository / get_repository_by_id | 267 / 286 | Yes | Look up a repo by URL+guild or by id |
| list_repositories | 301 | Yes | All indexed repos for a guild |
| search_symbols | 324 | Yes | Symbol lookup by name/type (backs the `list_symbols` LLM tool) |
| get_file_symbols | 364 | Yes | Symbols for one file |
| get_repository_files | 380 | Yes | Files for a repo, optionally by type |

*Internal helpers*

| Method | Line | Async | Description |
|--------|------|-------|-------------|
| _parse_repo_url | 409 | No | Extracts owner/repo from GitHub URL forms |
| _clone_repository / _pull_repository | 433 / 492 | Yes | git clone/pull via subprocess (token-authenticated) |
| _get_commit_sha | 520 | Yes | Reads HEAD SHA from the clone |
| _fetch_repo_metadata | 536 | Yes | GitHub API repo metadata (visibility, description) |
| _create_repo_index / _update_repo_index | 562 / 593 | Yes | Insert/update the repo row |
| _index_files_and_symbols | 611 | Yes | Walks the clone, classifies files, runs `repo_parsers.extract_symbols` per file |
| _index_documentation | 709 | Yes | Indexes README/docs files |
| _classify_file | 740 | No | Maps extension → language/file type |
| _row_to_repo_info / _row_to_file_info / _row_to_symbol_info | 786 / 805 / 818 | No | DB row → dataclass converters |

*Security integration*

| Method | Line | Async | Description |
|--------|------|-------|-------------|
| check_access | 837 | Yes | Gate: applies RepoSecurityFilter query blocking + access level for a user query |
| filter_search_results | 877 | Yes | Redacts/drops results per access level |
| filter_file_content | 897 | Yes | Sanitizes file content before returning to the LLM |
| log_access | 939 | Yes | Writes an audit-log row for each repo query |

#### repo_parsers
**Path**: `app/repo_parsers.py` - 350 lines
**Purpose**: Language-specific symbol extraction (functions/classes/methods/docstrings) for repository indexing — Python via `ast`, JS/TS and C# via regex, C/C++ via a brace-aware scan, assembly (MASM/TASM/NASM/GAS) line by line.
**Language**: Python

| Function | Line | Scope | Description |
|----------|------|-------|-------------|
| extract_symbols | 21 | public | Dispatches to the language-specific extractor by language name |
| extract_python_symbols | 56 | public | AST-based extraction of Python classes/functions with docstrings |
| _extract_python_class / _extract_python_function | 85 / 109 | private | Build symbol dicts from AST nodes (methods get parent_class) |
| _is_method | 139 | private | Whether a function node lives inside a class |
| extract_js_symbols | 153 | public | Regex extraction for JavaScript/TypeScript (functions, classes, arrow fns) |
| _extract_js_comment | 213 | private | Pulls the JSDoc/comment block above a symbol |
| extract_csharp_symbols | 259 | public | Regex extraction for C# (classes, methods, properties) |
| _extract_csharp_comment | 313 | private | Pulls XML-doc `///` comments above a symbol |
| extract_c_symbols / _CScanner | — | public / private | C and C++: functions (ANSI, K&R, DOS qualifiers), structs/unions/enums/typedefs, classes with methods, `#define` macros, prototypes in headers |
| extract_asm_symbols | — | public | Assembly: `PROC` blocks, top-level labels, macros, `EQU`/`%define` constants, `STRUC` blocks |

#### repo_search
**Path**: `app/repo_search.py` - 429 lines
**Purpose**: Code search across indexed GitHub repos (backs the `search_codebase` LLM tool) — GitHub Code Search API first, local ripgrep fallback, results cached via RepoCacheManager.
**Language**: Python

| Name | Line | Type | Purpose |
|------|------|------|---------|
| SearchResult | 25 | @dataclass | One match: file path, line, snippet |
| SearchResponse | 36 | @dataclass | Query + result list + method used |

**Class `RepoSearchManager`** (line 47)

| Method | Line | Async | Description |
|--------|------|-------|-------------|
| __init__ | 50 | No | Takes RepoCacheManager and optional GitHub token |
| search_codebase | 61 | Yes | Entry point: check cache → GitHub API → ripgrep fallback → cache results |
| _search_via_github_api | 111 | Yes | GitHub Code Search API call with file-pattern filtering and context extraction |
| _search_via_ripgrep | 208 | Yes | Runs `rg` against a local clone (ensures clone exists first) |
| _parse_ripgrep_output | 277 | No | Parses rg JSON output into SearchResults |
| _ensure_repo_cloned | 346 | Yes | Clones the repo locally if not present |
| _get_cached_results / _cache_results | 392 / 406 | Yes | Cache read/write wrappers |
| _get_search_cache_key | 417 | No | Hash of owner/repo/query/pattern/type |

#### repo_security
**Path**: `app/repo_security.py` - 389 lines
**Purpose**: Trade-secret protection for private repos: content sanitization (keys/passwords), query-intent blocking, access-level enforcement (public / private_filtered / private_full), and audit logging.
**Language**: Python

| Name | Line | Type | Purpose |
|------|------|------|---------|
| SecurityConfig | 29 | @dataclass | Filter settings; `from_dict` factory at line 38 |
| AuditLogEntry | 59 | @dataclass | One security-audit record |
| AccessLevel | 73 | class | Access-level constants (public, private_filtered, private_full) |

**Class `RepoSecurityFilter`** (line 83)

| Method | Line | Description |
|--------|------|-------------|
| __init__ | 114 | Compiles sensitive-pattern regexes from SecurityConfig |
| is_private_repo | 135 | Whether an access level denotes a private repo |
| should_filter_content | 146 | Whether content filtering applies for this access level + user access |
| should_block_query | 167 | Intent analysis: blocks queries fishing for credentials/secrets |
| filter_content | 218 | Redacts API keys, passwords, connection strings from text |
| sanitize_code_snippet | 252 | Filters a code snippet, applying language-aware rules |
| _apply_language_specific_filtering | 272 | Per-language secret patterns (env assignments, config literals) |
| validate_response | 314 | Final pass over an LLM response before sending |
| create_audit_entry | 337 | Builds an AuditLogEntry for a query |
| get_block_message | 375 | User-facing message explaining why a query was blocked |

#### report_interview
**Path**: `app/report_interview.py` - 539 lines
**Purpose**: AI-guided multi-message report (bug/feature) creation — category templates with required fields, LLM extraction of fields from chat, follow-up question generation, and GitHub-issue formatting. Uses `model_registry.resolve` for the mini-LLM model.
**Language**: Python

Module data: `CATEGORY_TEMPLATES` (line 20, per-category required/optional field schemas), `EXTRACTION_SYSTEM_PROMPT` (308), `FOLLOW_UP_SYSTEM_PROMPT` (338), `THREAD_SYNTHESIS_PROMPT` (462).

| Function | Line | Async | Description |
|----------|------|-------|-------------|
| get_missing_fields | 132 | No | Required fields still absent from a draft, in template priority order |
| get_next_prompt | 164 | No | Canned prompt text for the next missing field |
| format_draft_preview | 194 | No | Renders the in-progress draft for Discord preview |
| format_draft_for_github | 247 | No | Converts a finished draft into GitHub issue markdown with reporter credit |
| extract_from_message | 356 | Yes | LLM call: extracts/updates draft fields from a user message (JSON output) |
| generate_follow_up | 414 | Yes | LLM call: generates a natural follow-up question for missing fields |
| synthesize_thread | 489 | Yes | LLM call: synthesizes a full report draft from a whole message thread |

#### decision_model
**Path**: `app/decision_model.py` - 159 lines
**Purpose**: Yes/no questions about a text answered with probabilities by the TypeSafe decision model (key from `TYPESAFE_API_KEY`); errors log the HTTP status only.
**Language**: Python

| Item | Line | Async | Description |
|------|------|-------|-------------|
| `DecisionModelError` / `Question` / `DecisionModel` | 25 / 30 / 35 | No | Error, question dataclass and protocol |
| `JevDecisionModel` | 67 | Yes | HTTP client with retries and timeout; `decide(text, questions)` |
| build_decision_model | 139 | No | Builds the model from settings, or None when disabled or keyless |
| log_startup_state | 148 | No | Startup log line for the model state |

#### report_visibility
**Path**: `app/report_visibility.py` - 278 lines
**Purpose**: Decides whether a report may be filed publicly (fixed secret and personal-pattern rules, then the decision model, which can only turn public into private) and builds the redacted public body.
**Language**: Python

| Item | Line | Async | Description |
|------|------|-------|-------------|
| `ReportTarget` / `VisibilityDecision` | 25 / 66 | No | Target (repo, public flag, private repo, blocked reason) and decision dataclasses |
| valid_max_probability | 57 | No | Whether a threshold is a real number in (0, 1] |
| decide_report_visibility | 153 | Yes | Returns visibility, reason code and probabilities |
| screening_text / screening_text_for_draft | 209 / 224 | No | Text sent to the model |
| public_category_key | 238 | No | Whitelists a category to error / suggestion / other |
| build_public_body / build_public_body_for_draft | 244 / 253 | No | Redacted issue body (no reporter, server or attachments) |

#### report_filing
**Path**: `app/report_filing.py` - 184 lines
**Purpose**: Files the issue in the public or the private repository (private repository verified private first) and records the decision.
**Language**: Python

| Item | Line | Async | Description |
|------|------|-------|-------------|
| `FilingResult` | 31 | No | url, cap notice, where filed, client |
| file_report_issue | 49 | Yes | Files per the decision; a blocked target, or a public target without a private repository, files nothing |

#### report_consent
**Path**: `app/report_consent.py` - 129 lines
**Purpose**: The reporter-only consent message (shows exactly what would be posted publicly) and its Post publicly / File privately / Cancel buttons.
**Language**: Python

| Item | Line | Async | Description |
|------|------|-------|-------------|
| public_report_title / build_consent_message | 40 / 50 | No | One-line public title (capped at 200); message text with the redacted body |
| `ReportConsentView` | 76 | Yes | Buttons view; 5-minute timeout posts nothing |

#### session_state
**Path**: `app/session_state.py` - 271 lines
**Purpose**: Ephemeral per-user session tracking (online status, message counts, first-message flags) plus natural-language intent detection; replaces the durable-memory half of the old memory_manager (durable storage now lives in PreferenceManager/RetrievalService).
**Language**: Python

**Class `UserSession`** (line 27) — per-user activity record; `is_online` (38) checks timeout, `update_activity` (43) bumps last-seen and message count.

**Class `SessionStateManager`** (line 51) — regex pattern sets `REMEMBER_PATTERNS` / `PREFERENCE_PATTERNS` / `GOODBYE_PATTERNS` defined at class level (lines 59–87).

| Method | Line | Async | Description |
|--------|------|-------|-------------|
| __init__ | 88 | No | Timeout config (default 30 min) + session dict |
| start / stop | 102 / 108 | Yes | Start/cancel the background cleanup task |
| _cleanup_loop / _cleanup_inactive_sessions | 121 / 132 | Yes | Periodic purge of timed-out sessions |
| _get_or_create_session | 143 | No | Lazy session creation per user |
| get_session_context | 164 | No | Returns first-message/message-count flags for context-injection decisions |
| detect_remember_intent | 191 | No | "remember this / keep in mind" detection |
| detect_preference_memory | 209 | No | "always call me X / my name is" detection |
| detect_goodbye | 224 | No | Goodbye/leaving detection |
| should_include_preferences | 243 | No | Decides when to inject stored preferences (first message, goodbye, periodic) |

#### thinking_phrases
**Path**: `app/thinking_phrases.py` - 167 lines
**Purpose**: Whimsical "thinking" status phrases shown while the bot processes LLM requests (Claude Code tribute feature; `/claude` command config).
**Language**: Python

Constants: `THINKING_PHRASES` (19, general), `DB_THINKING_PHRASES` (75), `FILE_THINKING_PHRASES` (86), `CODE_THINKING_PHRASES` (97), `MULTI_LLM_PHRASES` (107), `THINKING_EMOJIS` (116).

| Function | Line | Description |
|----------|------|-------------|
| get_thinking_phrase | 122 | Random phrase from the category's list, optionally emoji-prefixed |
| format_thinking_message | 151 | Wraps a phrase in italics for Discord display |

#### thinking_settings
**Path**: `app/thinking_settings.py` - 69 lines
**Purpose**: Resolves whether thinking messages show and the pause before the answer: the user's `/claude` choice, else `llm.thinking_messages_enabled` / `llm.thinking_delay_seconds` from config. Pure; used by `BBSBot._thinking_settings_for` and `/claude`.
**Language**: Python

| Function | Line | Description |
|----------|------|-------------|
| clamp_delay | 20 | Clamps a delay to 0-10 seconds |
| default_thinking | 38 | Bot-wide default from config, or built-in (on, 1.0 s) |
| resolve_thinking | 47 | `(enabled, delay)` for one user: their option, else the default |

#### tool_progress
**Path**: `app/tool_progress.py` - 31 lines
**Purpose**: Compact tool progress for `llm.show_tool_progress: false`: one progress-message line with a running count of lookups, rewritten in place, instead of a line per tool call and result. Pure; used by `BBSBot.on_message`. The same setting leaves the two closing lines out (`BBSBot._show_tool_progress`).
**Language**: Python

| Function | Line | Description |
|----------|------|-------------|
| tool_progress_summary | 13 | The summary line after N lookups |
| record_tool_lookup | 20 | Appends the summary line, or rewrites it at its index; returns the index |

#### time_utils
**Path**: `app/time_utils.py` - 250 lines
**Purpose**: Centralized timezone/timestamp handling — UTC storage, Discord-native local display (`<t:unix:fmt>`), timezone-aware parsing of stored timestamps. Widely imported across `app/`.
**Language**: Python

**Class `TimeUtils`** (line 21) — all static methods; module-level aliases for each are exported at lines 242–250 (`utcnow`, `now_iso`, `to_discord_timestamp`, `to_unix_timestamp`, `parse_stored_timestamp`, `format_timestamp`, `format_relative`).

| Method | Line | Description |
|--------|------|-------------|
| utcnow | 25 | Timezone-aware current UTC datetime |
| now_iso | 37 | Current UTC time as ISO string |
| to_unix_timestamp | 48 | Datetime → Unix seconds (naive treated as UTC) |
| to_discord_timestamp | 68 | Datetime → Discord `<t:unix:format>` markup (renders in viewer's local time) |
| parse_stored_timestamp | 109 | Parses DB timestamps, handling both aware and naive strings |
| format_timestamp | 147 | Human-readable UTC formatting with optional time/seconds |
| format_relative | 195 | "5 minutes ago"-style relative formatting |

### Helper Scripts (`Scripts/`)

Standalone maintenance, setup, and asset-generation tools run manually (not by the bot). Grouped below by purpose: help-doc tooling, personality management, import/export utilities, database maintenance, and animated-asset generators.

---

#### Help Documentation Generator
**Path**: `Scripts/generate_help_docs.py` - 1957 lines
**Purpose**: Pre-generates help documentation (MD, HTML) for all access levels without running the Discord bot; run during deployment. Its `_add_help()` entries must mirror `app/discord_client.py` (see AGENTS.md "Documentation Maintenance").

| Function | Line | Async | Description |
|----------|------|-------|-------------|
| build_help_entries | 23 | No | Builds the full help-entries dict from command definitions (the bulk of the file — one `_add_help()` call per command) |
| _add_help | 36 | No | Registers a single help entry (name, description, usages, category, permission flags) — nested inside `build_help_entries` |
| validate_help_coverage | 1873 | No | Compares help entries against `AVAILABLE_COMMANDS` in `app/command_validator.py`; reports coverage gaps |
| main | 1900 | No | Generates and writes the help documentation files |

#### Command Manifest Generator
**Path**: `Scripts/generate_command_manifest.py` - 250 lines
**Purpose**: Writes every slash command as JSON (category, permission tier, bridge flags, option types) from the AST of `app/discord_client.py`; the work list for live Discord tests. `tests/test_command_manifest.py` checks it and the coverage list in `tests/command_coverage.json`.

| Function | Line | Async | Description |
|----------|------|-------|-------------|
| help_entries | 67 | No | `_add_help()` calls keyed by name, with their literal keyword values |
| command_functions | 143 | No | Slash-command callbacks keyed by full name (decorator, group and deferred `deco_x` patterns) |
| build_manifest | 190 | No | Joins help entries, callbacks and validator tiers into the manifest dict |
| summary | 222 | No | One-line counts by tier and bridge reach |
| main | 232 | No | CLI: JSON to stdout or `--out`, or `--summary` |

#### Decision Model Check
**Path**: `Scripts/check_decision_model.py` - 37 lines
**Purpose**: Sends one harmless request to the decision model and prints the answers; run once after setting `TYPESAFE_API_KEY`, before relying on public report posting.

| Function | Line | Async | Description |
|----------|------|-------|-------------|
| main | 20 | Yes | Builds the model from config and prints its answers |

#### Help-Level Leak Scanner
**Path**: `Scripts/scan_help_levels.py` - 293 lines
**Purpose**: Audits help generator output and source so admin/moderator commands never leak into user-level help docs.

| Function | Line | Async | Description |
|----------|------|-------|-------------|
| parse_add_help_calls | 23 | No | Extracts all `_add_help()` calls and keyword args from `discord_client.py` |
| parse_admin_only_names | 59 | No | Extracts the `admin_only_names` set from `discord_client.py` |
| parse_command_sets | 67 | No | Parses `USER_COMMANDS` / `MODERATOR_COMMANDS` from `command_validator.py` |
| simulate_categorize | 85 | No | Simulates `help_generator.categorize_commands()` using the validator sets |
| check_code_uses_command_sets | 103 | No | Verifies help_generator and `visible_for_role` actually use the command_validator sets |
| scan_generated_user_file | 140 | No | Scans a generated user.md/html file for admin/mod commands that shouldn't appear |
| main | 174 | No | Runs all checks and reports mismatches |

Module constants at lines 15–20 (`ROOT`, `CLIENT`, `VALIDATOR`, `GENERATOR`, `USER_MD`, `USER_HTML`) hold the source/output paths scanned.

---

#### Personality Population (Stage 1 MVP)
**Path**: `Scripts/populate_personalities.py` - 186 lines
**Purpose**: Seeds retro-themed personality profiles, reusable trait definitions, profile-trait links, and the "Default" personality system prompt.

| Function | Line | Async | Description |
|----------|------|-------|-------------|
| populate_data | 23 | Yes | Inserts trait definitions, personality profiles with system prompts, and links them |

#### Claude Personality Setup (Tribute Feature)
**Path**: `Scripts/setup_claude_personality.py` - 157 lines
**Purpose**: Creates/updates the coder-friendly "Claude" personality (Claude Code tribute) for code review, debugging, and architecture discussions.

| Element | Line | Type | Description |
|---------|------|------|-------------|
| CLAUDE_PERSONALITY | 21 | constant | Full personality definition dict (system prompt, model) |
| setup_claude_personality | 61 | async def | Creates or updates the Claude personality in the DB |

#### Fable Personality Setup
**Path**: `Scripts/setup_fable_personality.py` - 143 lines
**Purpose**: Creates/updates the "Fable" personality powered by Claude Fable 5 for the hardest questions (deep debugging, system design, research); prompt follows Anthropic's Fable 5 guidance. Fable 5 rejects sampling params and runs always-on adaptive thinking — handled by `app/model_config.py` + `app/llm_client.py`.

| Element | Line | Type | Description |
|---------|------|------|-------------|
| FABLE_PERSONALITY | 24 | constant | Full personality definition dict |
| setup_fable_personality | 52 | async def | Creates or updates the Fable personality in the DB |

#### Default Alias Setup
**Path**: `Scripts/setup_default_alias.py` - 140 lines
**Purpose**: Creates the "ChatMaster" personality (ID 2) with the enhanced 90s prompt and points the "default" alias (ID 1) at it via the `default_personality_id` setting.

| Function | Line | Async | Description |
|----------|------|-------|-------------|
| setup_chatmaster | 20 | Yes | Creates the ChatMaster personality and configures the default alias |

#### Personality Renumbering (One-Off Migration)
**Path**: `Scripts/renumber_personalities.py` - 165 lines
**Purpose**: Migration that renumbers personality profile IDs from 2–7 to 1–6, updating all foreign-key references (FK constraints temporarily disabled) and deleting the old "default" alias.

| Function | Line | Async | Description |
|----------|------|-------|-------------|
| renumber_personalities | 20 | Yes | Performs the ID renumber and FK-reference update |

#### Personality Query/Report
**Path**: `Scripts/query_personalities.py` - 96 lines
**Purpose**: Dumps personality profiles and traits from the database as markdown documentation.

| Function | Line | Async | Description |
|----------|------|-------|-------------|
| generate_markdown | 11 | Yes | Queries profiles/traits and writes a markdown report |

---

#### Personality Import/Export
**Path**: `Scripts/import_personalities.py` - 336 lines
**Purpose**: Imports/exports personality profiles as JSON or YAML (single-personality and bulk files) for sharing across servers.

| Function | Line | Async | Description |
|----------|------|-------|-------------|
| import_personalities | 28 | Yes | Imports personalities from a JSON/YAML file with skip-existing/update-existing modes |
| export_personalities | 165 | Yes | Exports personalities to JSON/YAML, optionally filtered by name |
| main | 227 | No | CLI argument parsing and dispatch |

#### Key Template Import/Export
**Path**: `Scripts/import_key_templates.py` - 253 lines
**Purpose**: Imports/exports capability-key templates for common access patterns, keeping key configurations consistent across servers.

| Function | Line | Async | Description |
|----------|------|-------|-------------|
| import_templates | 26 | Yes | Imports key templates and optionally grants them to a user |
| export_templates | 124 | Yes | Exports common key templates to JSON/YAML |
| main | 202 | No | CLI argument parsing and dispatch |

#### Multi-LLM Config Import/Export
**Path**: `Scripts/import_multi_llm_configs.py` - 231 lines
**Purpose**: Imports/exports multi-LLM channel configurations for sharing setups across servers or backing them up.

| Function | Line | Async | Description |
|----------|------|-------|-------------|
| import_configs | 25 | Yes | Imports multi-LLM configs from file with channel-ID remapping and skip-existing support |
| export_configs | 119 | Yes | Exports multi-LLM configs to JSON/YAML, optionally with channel names |
| main | 173 | No | CLI argument parsing and dispatch |

All three import/export scripts guard YAML support with a `YAML_AVAILABLE` flag set in a try/except import (lines 18–22 in each).

---

#### Database Rebuild
**Path**: `Scripts/rebuild_db.py` - 158 lines
**Purpose**: Rebuilds a bloated SQLite DB by copying clean data to a new file, dropping orphan tables (`message_topics`, `*_backup`) and compacting. Usage: `python3 Scripts/rebuild_db.py <source_db> [output_db]`.

| Element | Line | Type | Description |
|---------|------|------|-------------|
| SKIP_TABLES | 13 | constant | Tables excluded from the rebuilt DB |
| main | 21 | def | Copies schema + data table-by-table into the new compacted file |

---

#### Animated Asset Generators (Pillow GIFs)

| Script | Lines | Purpose | Key Functions (Line) |
|--------|-------|---------|----------------------|
| `Scripts/create_clawd_happy_gif.py` | 200 | Animated pixel-art Clawd (Claude Code mascot) "happy" GIF for Slack | `draw_clawd` (23), `draw_sparkle` (138), `create_clawd_happy_gif` (150) |
| `Scripts/create_eye_animation.py` | 302 | Bot-logo GIF with eye-widening / pupil-dilation / glow cycle | `load_and_scale_image` (21), `create_base_without_eyes` (105), `create_eye_frame` (144), `create_animation` (210) |
| `Scripts/create_vibelogo_gif.py` | 201 | Vibe Lab `<V/>` logo GIF with pulsing neon-green glow | `draw_rounded_rect` (28), `draw_v_logo` (56), `blend_color` (104), `create_frame` (108) |

Each defines its palette/geometry as module constants near the top (e.g. `CLAWD_BODY` at create_clawd_happy_gif.py:16, eye-geometry constants at create_eye_animation.py:65–91, frame/color constants at create_vibelogo_gif.py:16–26).

### Test Suite (`tests/`)

Pytest suite (`pytest` + `pytest-asyncio`). Discord APIs are mocked throughout; coverage focuses on `app/storage.py`, `app/config.py`, `app/model_config.py`, the anti-spam engine, and logic extracted from `app/discord_client.py`.

#### Shared Fixtures

##### conftest
**Path**: `tests/conftest.py` - 56 lines
**Purpose**: Hermetic test environment — forces `LITELLM_MODE=PRODUCTION` before litellm import (blocks `.env` auto-load), daemonizes aiosqlite worker threads so leaked connections can't wedge pytest, and strips real secrets per-test.

| Element | Line | Kind | Description |
|---------|------|------|-------------|
| `_daemonic_conn_init` | 29 | function | Patched `aiosqlite.Connection.__init__` setting `daemon=True` on worker threads |
| `_SECRET_ENV_VARS` | 36 | constant | Env vars scrubbed each test (DISCORD_TOKEN, API keys, GITHUB_TOKEN) |
| `_hermetic_secret_env` | 47 | autouse fixture | Deletes all secret env vars for every test via monkeypatch |

#### Anti-Spam Engine (`app/anti_spam.py` + integration)

##### test_anti_spam_record
**Path**: `tests/test_anti_spam_record.py` - 12 lines
**Purpose**: `MsgRecord` dataclass field sanity.

| Test | Line | Verifies |
|------|------|----------|
| `test_msgrecord_fields` | 5 | MsgRecord carries author/channel/message/time/fingerprint fields |

##### test_anti_spam_fingerprint
**Path**: `tests/test_anti_spam_fingerprint.py` - 32 lines
**Purpose**: Text normalization, fingerprinting, and similarity matching (`normalize_text`, `fingerprint_parts`, `similar`).

| Test | Line | Verifies |
|------|------|----------|
| `test_normalize_collapses_and_lowercases` | 4 | Whitespace collapse + lowercasing |
| `test_fingerprint_uses_text_when_present` | 8 | Text content wins over links |
| `test_fingerprint_hashes_links_when_no_text` | 12 | Link/attachment-only messages hash their URLs |
| `test_fingerprint_empty_is_empty` | 19 | Empty message → empty fingerprint |
| `test_similar_identical_text` | 23 | Identical text matches |
| `test_similar_hash_fingerprints_exact_only` | 27 | Hash fingerprints require exact equality |

##### test_anti_spam_buffer
**Path**: `tests/test_anti_spam_buffer.py` - 34 lines
**Purpose**: `MessageBuffer` rolling-window behavior. Helper `rec` (L7) builds `MsgRecord`s off `BASE` (L4).

| Test | Line | Verifies |
|------|------|----------|
| `test_add_and_recent` | 12 | Add + recent retrieval |
| `test_prunes_old_by_newest_seen` | 19 | Window pruned relative to newest message |
| `test_guild_isolation` | 27 | Buffers are per-guild |

##### test_anti_spam_detector
**Path**: `tests/test_anti_spam_detector.py` - 180 lines
**Purpose**: Spam `Detector` thresholds, pacing, dedup, coordinated-raid grouping. Helpers: `rec` (L14), `make` (L19, builds detector w/ optional exempt), `feed` (L25); config constants `BASE`/`CFG` (L6/L7).

| Test | Line | Verifies |
|------|------|----------|
| `test_cross_channel_triggers_at_three` | 30 | 3 similar messages across channels trigger |
| `test_single_channel_triggers_at_five` | 39 | 5 in one channel trigger |
| `test_window_excludes_old_messages` | 47 | Stale messages excluded from window |
| `test_paced_cross_channel_raid_triggers` | 55 | Slow-drip cross-channel raid still detected |
| `test_paced_single_channel_does_not_trigger` | 76 | Paced same-channel posting is not spam |
| `test_dissimilar_text_does_not_group` | 92 | Unrelated text never groups |
| `test_exempt_author_never_triggers` | 99 | Exempt IDs bypass detection |
| `test_dedup_only_fires_once_per_burst` | 106 | One detection per burst |
| `test_coordinated_grouping_includes_other_accounts` | 115 | Coordinated raids gather co-conspirator accounts |
| `test_coordinated_does_not_double_report_active_author` | 132 | Active author not re-reported via coordination |
| `test_clear_allows_redetection` | 157 | `clear()` resets dedup for re-detection |

##### test_anti_spam_embed
**Path**: `tests/test_anti_spam_embed.py` - 115 lines
**Purpose**: Alert-embed payload building (representative sample selection, trigger summaries, truncation, no hash leakage). Helper `_rec` (L8).

| Test | Line | Verifies |
|------|------|----------|
| `test_pick_representative_returns_first_nonempty_account` | 14 | First non-empty sample chosen |
| `test_pick_representative_skips_empty_accounts` | 20 | Empty accounts skipped |
| `test_pick_representative_none_when_all_empty` | 26 | None when nothing has content |
| `test_trigger_summary_cross_channel` | 31 | Cross-channel summary wording |
| `test_trigger_summary_single_channel` | 36 | Single-channel summary wording |
| `test_payload_lists_other_messages_before_footer` | 41 | Other-message list ordering |
| `test_payload_truncates_other_messages` | 62 | Long lists truncated |
| `test_payload_includes_channel_names` | 74 | Channel names rendered |
| `test_payload_includes_trigger_summary_as_first_line` | 85 | Summary leads payload |
| `test_payload_includes_sample_caption` | 95 | Deleted-sample caption present |
| `test_payload_never_surfaces_hash` | 106 | Internal fingerprint hash never shown |

##### test_anti_spam_config
**Path**: `tests/test_anti_spam_config.py` - 45 lines
**Purpose**: YAML config parsing of the `anti_spam` block.

| Test | Line | Verifies |
|------|------|----------|
| `test_anti_spam_defaults_when_absent` | 4 | Sensible defaults when block missing |
| `test_anti_spam_overrides` | 25 | All thresholds/settings overridable via config.yaml |

##### test_anti_spam_storage
**Path**: `tests/test_anti_spam_storage.py` - 49 lines
**Purpose**: Spam-incident persistence in `Storage`. `store` fixture (L6, tmp SQLite).

| Test | Line | Verifies |
|------|------|----------|
| `test_create_and_get` | 12 | Incident create/read round trip |
| `test_set_alert_and_pending` | 26 | Alert-message linkage + pending state |
| `test_resolve` | 38 | Resolution updates status |

##### test_anti_spam_integration
**Path**: `tests/test_anti_spam_integration.py` - 115 lines
**Purpose**: Bot-level spam handling — exemption checks and the delete/forward/report pipeline. Helpers `_stub_client` (L8) and `_spam_env` (L54, full mocked environment).

| Test | Line | Verifies |
|------|------|----------|
| `test_is_spam_exempt_admin_id` | 15 | Configured admin IDs exempt |
| `test_is_spam_exempt_manage_channels_perm` | 28 | Manage-channels perm exempt |
| `test_is_spam_exempt_regular_user_false` | 41 | Regular users not exempt |
| `test_handle_spam_forwards_before_delete_and_posts` (async) | 100 | Sample forwarded to alert channel *before* deletion, then report posted |
| `test_handle_spam_forward_failure_still_posts_report` (async) | 109 | Forward failure doesn't suppress the report |

##### test_anti_spam_commands
**Path**: `tests/test_anti_spam_commands.py` - 8 lines
**Purpose**: `/antispam` commands registered in `command_validator` (L4: `test_antispam_commands_registered`).

#### Support Threading & Intent

##### test_auto_thread_manager
**Path**: `tests/test_auto_thread_manager.py` - 365 lines
**Purpose**: `app/auto_thread_manager.py` — automatic thread creation for support channels and addressed messages. Mock builders `_make_mock_channel` (L20), `_make_mock_message` (L33), `_make_intent` (L58).

| Class | Line | Coverage |
|-------|------|----------|
| `TestIsSupportChannel` | 75 | Channel/category matching for support config (4 tests, L76–L106) |
| `TestThreadOnAddressChannel` | 117 | Addressed-message channel filters incl. empty-filter = all channels (4 tests, L118–L151) |
| `TestMaybeCreateThread` | 167 | Async thread creation: valid bug report (L170), skips non-support channel (L192), already-in-thread (L208), no guild (L224), debounce (L241) |
| `TestEnsureAddressedThread` | 269 | Threads for addressed messages (L272), skips existing thread (L294), Discord-safe thread names (L310) |
| `TestBuildThreadName` | 332 | Name building: prefix+keywords (L334), no prefix (L340), content fallback (L346), truncation (L353), empty fallback (L360) |

##### test_intent_classifier
**Path**: `tests/test_intent_classifier.py` - 191 lines
**Purpose**: `app/intent_classifier.py` — LLM-first intent classification with robust fallbacks. Helper `_make_litellm_response` (L14).

| Class / Test | Line | Coverage |
|--------------|------|----------|
| `TestIntentResultShouldThread` | 31 | `should_thread` thresholds per intent/confidence (7 tests, L32–L56) |
| `TestIntentClassifierClassify` | 65 | Async classify: correct intent (L69), casual fallback on LLM error (L93) and JSON parse error (L107), channel context in prompt (L123), unknown-intent normalization (L149), confidence clamping (L166) |
| `test_casual_fallback_returns_casual_intent` | 186 | Fallback constructor shape |

##### test_message_intent_report_topic
**Path**: `tests/test_message_intent_report_topic.py` - 27 lines
**Purpose**: `classify_report_topic` — software vs non-software report detection (keywords L6, school-report negative L15, project hint L21).

##### test_retrieval_service
**Path**: `tests/test_retrieval_service.py` - 266 lines
**Purpose**: `app/retrieval_service.py` — unified layered retrieval and message indexing. Helpers `_make_index_row` (L16), `_make_context` (L40).

| Class | Line | Coverage |
|-------|------|----------|
| `TestRetrievalServiceRetrieve` | 58 | Layer 1 thread search (L61), cascade to channel search (L76), early exit at min_results (L97) |
| `TestShouldIndex` | 120 | Skips bots (L122); indexes support channels (L130), index_all mode (L156), threads under support channels/categories (L165, L184); skips non-support (L143) |
| `TestIndexMessage` | 209 | Storage receives correct fields (L212); thread messages set thread_id (L243) |

##### test_session_state
**Path**: `tests/test_session_state.py` - 148 lines
**Purpose**: `app/session_state.py` — ephemeral `SessionStateManager` per-user session tracking.

| Class | Line | Coverage |
|-------|------|----------|
| `TestGetOrCreateSession` | 12 | Session creation (L14) and activity refresh on reuse (L23) |
| `TestGetSessionContext` | 43 | `first_message` flag lifecycle (L45, L53, L62) |
| `TestDetectRememberIntent` | 77 | "remember this"/"don't forget"/"keep in mind" phrases (L79–L95) |
| `TestDetectGoodbye` | 104 | Goodbye phrase detection (L106–L118) |
| `TestShouldIncludePreferences` | 127 | Preference injection on first message / new session / goodbye (L129–L140) |

#### Model Configuration & Registry

##### test_fable_compat
**Path**: `tests/test_fable_compat.py` - 159 lines
**Purpose**: Anthropic 4.7+/Fable 5 API compatibility — these models 400 on `temperature` and require adaptive thinking via `output_config.effort`.

| Class | Line | Coverage |
|-------|------|----------|
| `TestSupportsTemperature` | 18 | Fable/Opus 4.7+ reject temperature (L19, L23); Opus 4.6/Sonnet keep it (L27); OpenAI/Google unaffected (L31); heuristic covers future models (L35) |
| `TestFableModelConfig` | 42 | `claude-fable-5` registry entry (L43) |
| `TestAdaptiveThinkingParams` | 52 | Adaptive models get `thinking=adaptive`+effort (L53); "ultra" → max effort (L61); legacy models keep budget_tokens (L65) |
| `TestTemperatureGating` | 71 | `build_llm_kwargs` omits temperature for Fable (L72), keeps it otherwise (L82) |
| `TestAcompletionCompat` | 92 | 400-retry paths: drop temperature (L94), switch to adaptive thinking (L120); unrelated errors propagate (L147) — each with inline `FakeLitellm` stubs |

##### test_model_families
**Path**: `tests/test_model_families.py` - 321 lines
**Purpose**: Registry family-ref resolution (`anthropic/opus` → concrete model ID) and catalog-driven model config fallback. `FAKE_REGISTRY` (L8) + `fake_registry` fixture (L35); `_make_settings` (L115) is imported by other test modules.

| Class | Line | Coverage |
|-------|------|----------|
| `TestParseFamilyRef` | 39 | Qualified refs, google→gemini synonym, bare-family uniqueness/ambiguity, concrete IDs and unknowns rejected (L40–L61) |
| `TestResolveFamilyRef` | 74 | Provider prefixing rules: anthropic/gemini prefixed, openai bare, fable (L75–L87) |
| `TestResolveModelName` | 91 | End-to-end name resolution incl. family-over-stale-alias precedence (L98) and gemini prefix rule (L108) |
| `TestClientWiring` | 154 | LLMClient resolves default model (L155); `complete_multi` resolves family refs (L162) and normalizes `google` provider (L196) via StubClients |
| `TestModelDisplay` | 229 | Display strings show resolution (L230–L241) |
| `TestCatalogConfigFallback` | 245 | Catalog-sourced limits (L268), static entries win (L281), provider defaults for unknowns (L295), OpenAI `max_completion_tokens` (L304) |

##### test_model_upgrade
**Path**: `tests/test_model_upgrade.py` - 205 lines
**Purpose**: Mapping stored concrete model IDs to registry family refs (the model-upgrade migration). Reuses `FAKE_REGISTRY`; `_FALLBACK_PATH` (L11) points at the shipped fallback registry.

| Class | Line | Coverage |
|-------|------|----------|
| `TestFamilyRefForModel` | 19 | ID→family mapping across providers incl. longest-family preference, unmappable o-series, already-ref passthrough (11 tests, L20–L60) |
| `TestClassifyModel` | 66 | default / tracking / upgrade / unmappable classification (L67–L86) |
| `TestPlanUpgrades` | 91 | Mixed upgrade plan generation (L92) |
| `TestApplyToModelsList` | 124 | Rewrites only matching entries (L125), no-change=False (L142), idempotent second pass (L148) |
| `TestRealFallbackRegistry` | 163 | Real fallback JSON: opus/gpt/flash map (L178–L192); o-series and Fable unmappable (L196, L201) |

##### test_model_autocomplete
**Path**: `tests/test_model_autocomplete.py` - 44 lines
**Purpose**: `resolve_provider_filter` for `/llm model` autocomplete — `TestResolveProviderFilter` (L12) covers full names (L13), google→gemini (L18), prefixes (L21), trailing slash (L28), too-short/empty (L31), model text ≠ provider (L36), case/whitespace (L42).

#### Conversation Isolation & Chat Path

##### test_conversation_isolation
**Path**: `tests/test_conversation_isolation.py` - 114 lines
**Purpose**: `ConversationKey`-based routing in `app/conversation_router.py`. Mock Discord types at L7–L31 (`MockChannel`/`MockThread`/`MockDMChannel`/`MockUser`/`MockMessage`).

| Test | Line | Verifies |
|------|------|----------|
| `test_key_is_frozen` | 36 | Key immutability |
| `test_key_to_db_string_no_thread` / `_with_thread` | 41 / 45 | DB-string encoding |
| `test_key_equality_and_hash` | 49 | Hash/equality semantics |
| `test_route_channel_mention` | 59 | Channel mention → per-user lane |
| `test_route_thread_shared` | 68 | Threads are shared conversations |
| `test_route_dm` | 79 | DM routing |
| `test_reply_falls_through_to_lane` | 88 | Replies inherit the lane |
| `test_two_users_same_thread_share_key` | 99 | Thread key shared across users |
| `test_two_users_same_channel_different_keys` | 107 | Channel keys are per-user |

##### test_context_intelligence_isolation
**Path**: `tests/test_context_intelligence_isolation.py` - 91 lines
**Purpose**: `ContextIntelligence.search_for_candidates` respects conversation scoping — stays in-conversation by default (L18), broad scope only when explicit (L44), hybrid search disabled for scoped conversations (L70). `_settings` helper (L9).

##### test_personality_model_override
**Path**: `tests/test_personality_model_override.py` - 186 lines
**Purpose**: Regression — chat path honors a personality's `model_override`, plus empty-LLM-response user notification. Helpers `make_bot_with_storage` (L15), `set_user_personality` (L21).

| Test | Line | Verifies |
|------|------|----------|
| `test_resolve_chat_personality_includes_model_override` | 36 | Override flows into chat resolution |
| `test_resolve_chat_personality_without_override_leaves_model_none` | 58 | No override → model None |
| `test_resolve_chat_personality_defaults_when_user_has_no_personality` | 77 | Default personality path |
| `test_resolve_chat_personality_uses_guild_default_override` | 93 | Guild default personality's override applied |
| `test_notify_empty_llm_response_sends_user_visible_fallback` | 118 | Empty LLM reply → visible notice |
| `test_notify_empty_llm_response_finalizes_progress_message` | 138 | Thinking/progress message finalized |
| `test_notify_empty_llm_response_without_thinking_msg_still_notifies` | 169 | Notice sent even without progress message |

##### test_discord_client_regressions
**Path**: `tests/test_discord_client_regressions.py` - 1317 lines
**Purpose**: Regression suite for `BBSBot` message handling — bot-bridge command relay, addressed-thread creation ordering, hush/session lifecycle, progress messages, and report-creation logging. Test doubles: `DummyChannel` (L16), `DummyConversationRouter` (L26), `ChannelAwareConversationRouter` (L41), `make_bot` factory (L58), `DummyGuild` (L129), `make_bridge_command_tree` (L144), `DummyGitHubIssueClient` (L1266).

**on_message / threading / sessions**
| Test | Line | Verifies |
|------|------|----------|
| `test_on_message_ignores_unmentioned_bot_authors` | 153 | Unmentioned bot messages dropped |
| `test_on_message_allows_mentioned_bot_authors_to_hush` | 170 | Mentioned bots can trigger hush |
| `test_on_message_creates_addressed_thread_before_session_binding` | 190 | Thread created *before* session binds |
| `test_on_message_threads_globally_when_thread_on_address_has_no_filters` | 234 | Empty filters = all channels |
| `test_multi_llm_path_resolves_addressed_thread_before_conversation_binding` | 276 | Same ordering on multi-LLM path |
| `test_handle_hush_request_marks_conversation_scoped_session_hushed` | 319 | Hush keys by conversation |
| `test_cleanup_chatting_roles_handles_conversation_scoped_session_keys` | 354 | Role cleanup parses scoped keys |
| `test_on_message_edit_replays_allowlisted_bot_mentions` | 844 | Edited bot messages replayed |
| `test_on_message_allows_allowlisted_bot_mentions_into_normal_chat_path` | 869 | Allowlisted bots reach chat path |
| `test_on_message_allows_prefix_fallback_with_literal_mention_text` | 896 | Literal `@mention` text accepted |

**Bot bridge (bot-to-bot command relay)**
| Test | Line | Verifies |
|------|------|----------|
| `test_bot_bridge_handles_allowed_ping_command` | 373 | Allowed command executes |
| `test_bot_bridge_handles_context_command` | 407 | `context` relay |
| `test_bot_bridge_invokes_generic_be_command_with_positional_args_and_requester_identity` | 448 | Positional args + requester identity forwarded |
| `test_bot_bridge_uses_requester_permissions_for_moderator_command` | 501 | Moderator commands gated by requester perms |
| `test_bot_bridge_denies_admin_commands_even_for_admin_requester` | 558 | Admin commands blocked unless test admin mode is on |
| `test_bot_bridge_admin_mode_*` | 702 | Test admin mode: runs only on the bot its id names, with explicit channels and a bot-admin requester |
| `test_bot_bridge_denies_non_allowlisted_bot` | 615 | Non-allowlisted bots denied |
| `test_bot_bridge_allows_any_channel_when_allowlist_empty` | 642 | Empty channel allowlist = all |
| `test_bot_bridge_requires_explicit_mention_when_enabled` | 669 | Mention requirement enforced |
| `test_bot_bridge_allows_prefix_without_mention_for_allowlisted_bot_when_enabled` | 696 | Prefix bypass for allowlisted bots |
| `test_bot_bridge_allows_literal_mention_text_without_mentions_list_when_enabled` | 726 | Literal mention text honored |
| `test_get_allowlisted_bot_conversation_round_limit_prefers_channel_settings_then_tool_iterations` | 755 | Round-limit precedence |
| `test_consume_allowlisted_bot_conversation_turn_hushes_after_last_round` | 771 | Auto-hush after final round |
| `test_bot_bridge_allows_allowlisted_bot_without_requester_id_even_when_human_allowlist_exists` | 785 | Bot allowlist independent of human allowlist |
| `test_bot_bridge_denies_requester_id_outside_allowlist_for_non_allowlisted_bot` | 814 | Requester allowlist enforced |
| `test_parse_bridge_args_supports_colon_syntax` | 1015 | `key:value` arg parsing |
| `test_bot_bridge_passes_colon_named_args_to_llm_models_handler` | 1024 | Named args reach `/llm models` |
| `test_bot_bridge_passes_colon_named_args_to_help_handler` | 1054 | Named args reach `/help` |
| `test_bot_bridge_help_hides_admin_category_for_non_admin_requester` | 1091 | Bridged help filtered by requester perms |

**Ephemeral mirror**
| Test | Line | Verifies |
|------|------|----------|
| `test_mirror_posts_for_allowed_command_and_channel` (`test_mirror_posts_for_allowlisted_command_and_channel`) | 916 | Mirror posts allowed command output |
| `test_mirror_posts_context_for_allowlisted_command_and_channel` | 942 | Context output mirrored |
| `test_mirror_skips_when_relay_off` | 972 | Relay toggle respected |
| `test_mirror_self_mode_only_allows_owner` | 994 | Self mode restricted to owner |

**Progress / logging / reports**
| Test | Line | Verifies |
|------|------|----------|
| `test_classify_preference_progress_reports_saved_memory` | 1140 | Preference-save progress label |
| `test_build_progress_message_keeps_recent_entries_when_long` | 1150 | Progress log truncates old entries |
| `test_build_progress_message_uses_compact_hermes_style` | 1167 | Compact progress format |
| `test_send_thinking_message_uses_computer_emoji_and_no_startup_line` | 1187 | Thinking-message format |
| `test_log_assistant_reply_preserves_conversation_id` | 1202 | Assistant replies logged under the conversation key |
| `test_execute_report_creation_logs_chat_report_notifications` | 1233 | Report creation logs chat notifications (GitHub client stubbed) |

#### Storage & Reports

##### test_storage
**Path**: `tests/test_storage.py` - 70 lines
**Purpose**: Core `Storage` smoke tests — profile location round trip (L7), board bind/list (L21), personality listing with model overrides (L36).

##### test_storage_migration
**Path**: `tests/test_storage_migration.py` - 259 lines
**Purpose**: Support Bot Modernization storage CRUD (support threads, message index, summaries, duplicate links). `storage` fixture (L13).

| Class | Line | Coverage |
|-------|------|----------|
| `TestSupportThreads` | 24 | Round trip (L27), missing→None (L50), status/summary updates (L55, L70), update-missing→False (L83) |
| `TestMessageIndex` | 92 | Index/search round trip (L95), duplicate inserts ignored (L116), thread-scoped search (L140) |
| `TestThreadSummaries` | 174 | Store/get round trip (L177), missing→None (L207) |
| `TestDuplicateLinks` | 216 | Round trip (L219), reverse-direction lookup (L236), empty list default (L256) |

##### test_report_drafts
**Path**: `tests/test_report_drafts.py` - 382 lines
**Purpose**: Report-draft storage lifecycle (all async, tmp SQLite): create (L10), field updates (L33), active-draft lookup (L68) incl. per-project (L253), attachments (L91, multiple L199), listing (L116) with status filter (L230), abandon (L131), delete (L150), field merging (L172), message-count increments (L283, flag variant L324), create with project+category (L305), report-start event lifecycle (L340).

##### test_report_interview
**Path**: `tests/test_report_interview.py` - 128 lines
**Purpose**: `app/report_interview.py` — category templates and guided-interview prompts: template existence/required fields (L11, L18, L26), missing-field computation (L33, L46, L63), next-prompt ordering (title first, L76; None when complete, L83), draft preview (L99) and GitHub formatting with reporter credit (L114).

##### Public-safe report tests
| File | Lines | Covers |
|------|-------|--------|
| `tests/test_decision_model.py` | 261 | `app/decision_model.py`: parsing, retries, timeouts, error logging |
| `tests/test_report_visibility.py` | 395 | Fixed rules (incl. linear-time check), decision reasons, public bodies |
| `tests/test_report_filing.py` | 466 | Public and private filing, private-repo verification, caps, titles |
| `tests/test_report_consent.py` | 111 | Consent view and message |
| `tests/test_report_project_visibility.py` | 1842 | `/report project` flow, targets, fallback config, consent outcomes |
| `tests/test_report_interview_visibility.py` | 1371 | Interview and thread filing with visibility and consent |
| `tests/test_report_admin_visibility.py` | 1041 | `/report_admin` public target settings and startup logging |
| `tests/test_config.py`, `tests/test_report_caps.py`, `tests/test_report_public_note.py`, `tests/test_report_reliability.py`, `tests/test_storage.py` | n/a | Additions for the new settings, capped public issues, the public channel note, direct filing and visibility storage |

#### Config, Help & Compliance

##### test_config
**Path**: `tests/test_config.py` - 184 lines
**Purpose**: `AppConfig` YAML loading — `DISCORD_TOKEN` env override (L4), custom config file (L31), bot-bridge + ephemeral-mirror settings (L58), thread-on-address defaults (L116) and explicit settings (L148).

##### test_help
**Path**: `tests/test_help.py` - 777 lines
**Purpose**: Help-doc generation (`Scripts/generate_help_docs.py` pipeline) and `app/command_validator.py` permission tiers. Fixtures: `sample_help_entries` (L35), `admin_only_names` (L246), `temp_output_dir` (L252).

| Class | Line | Coverage |
|-------|------|----------|
| `TestHelpEntryStructure` | 262 | Entry field/type invariants (L265–L287) |
| `TestCategoryCompleteness` | 300 | Samples cover all categories (L323); generator category order complete (L328) |
| `TestHelpGenerator` | 356 | Tier categorization (L359–L382); markdown/HTML generation, completeness, six-file output, HTML escaping (L392–L473) |
| `TestCommandValidator` | 492 | USER ⊆ MODERATOR ⊆ AVAILABLE (L495–L505); hallucinated/unauthorized command filtering (L509–L528); command lists (L534–L541); help alias cleanup (L547–L557) |
| `TestCategoryOrderConsistency` | 567 | Generator uses the standard category order (L577) |
| `TestHelpDocCompleteness` | 596 | Every command categorized (L606); no orphan categories (L612) |
| `TestPermissionFiltering` | 631 | Users never see mod/admin commands; admins see all (L634–L655) |
| `TestOutputFormats` | 669 | Markdown TOC (L672); valid HTML structure, responsive meta, dark/light theme (L683–L707) |
| `TestHelpGeneratorIntegration` | 723 | Full generation flow (L726); empty entries handled (L742) |
| `TestCommandCounts` | 756 | Non-empty and correctly ordered tier sizes (L759–L771) |

##### test_compliance
**Path**: `tests/test_compliance.py` - 428 lines
**Purpose**: Compliance subsystem — AI disclosure, crisis protocol, healthcare-impersonation filter, and metrics. Fixtures at L31–L61 (`storage`, `health_filter`, `ai_disclosure`, `crisis_protocol`, `metrics_collector`).

| Class | Line | Coverage |
|-------|------|----------|
| `TestAIDisclosure` | 70 | Show-once semantics (L74, L84), language availability (L106), short form (L116), stats (L123) |
| `TestCrisisProtocol` | 141 | High/medium/low/no risk detection (L145–L167), forbidden methods (L174), regional resources (L181), stats (L193) |
| `TestHealthCareFilter` | 216 | Blocks doctor/therapist/licensed titles (L219–L232); allows wellness coach/normal names (L238–L244); medical-content detection, safe alternatives, system-prompt validation, impersonation-response blocking (L250–L285) |
| `TestComplianceMetrics` | 302 | Metric recording (L306), OSP report generation (L330), JSON export (L354) |
| `TestComplianceIntegration` | 373 | End-to-end crisis handling (L377); multi-violation filtering (L411) |

#### Tool Pipeline

##### test_tool_pipeline
**Path**: `tests/test_tool_pipeline.py` - 1010 lines
**Purpose**: `app/tool_pipeline.py` — data types, `ToolRegistry`, `AgentLoop`, built-in tools, and end-to-end tool-call flows. Helpers `_make_tool_call` (L29), `_make_litellm_response` (L41), `_build_registry_with_echo` (L280).

| Class | Line | Coverage |
|-------|------|----------|
| `TestToolResult` / `TestToolContext` / `TestToolCallRecord` / `TestAgentLoopResult` | 67 / 86 / 104 / 115 | Dataclass defaults, deferred actions, error states, hit_limit flag |
| `TestToolRegistry` | 142 | Register decorator (L143), OpenAI schema export (L161) with deferred-tool exclusion (L184), inline execution (L212), unknown tool (L232), timeout (L240), exception capture (L258) |
| `TestAgentLoop` | 299 | No-tools passthrough (L301), single tool round (L321), deferred actions (L351), max-iterations cap (L387), repeated-identical-round stop (L418), loop timeout (L451), callbacks (L497), tool errors continue the loop (L533) |
| `TestPipelineRegistry` | 582 | Default registry has migrated tools (L585), schemas are OpenAI-format (L602), legacy tools still present (L613) |
| `TestWebSearchTool` | 629 | Schema (L633); graceful no-API-key result (L646) |
| `TestCreateFileTool` | 656 | Returns deferred file action (L660) |
| `TestCreateReportTool` | 674 | Deferred report (L678), invalid category → `other` (L697), title/details truncation (L717) |
| `TestReadAttachmentTool` | 739 | Read (L743), not-found (L755), no cache (L766) |
| `TestSearchChannelMessagesTool` | 777 | Schema (L781), no Discord channel (L794), history search results (L805) |
| `TestEndToEnd` | 854 | web_search→respond (L856), deferred file+report (L896), multi-round tool calls (L943) |
| `TestAgentLoopEmptyFinalResponse` | 978 | Empty final response after tool round logs a warning (L983) |

## Cross-File Dependencies

### Module Dependencies

#### main.py (entry point)
**Imports/Uses**:
- `app.logging_setup.setup_logging` (`main.py:10`) - Logging bootstrap before anything else
- `app.config.AppConfig` (`main.py:11`) - Loads config via `AppConfig.load()` (`main.py:16`)
- `app.discord_client.start_discord_bot` (`main.py:12`) - Hands the loaded config to the bot (`main.py:72`)

#### app/discord_client.py (hub — imports nearly every module)
**Imports/Uses** (load-bearing subset):
- `app.storage.Storage` (`app/discord_client.py:25`) - Single async SQLite layer
- `app.config.AppConfig` (`app/discord_client.py:26`) - Typed settings
- `app.llm_client.LLMClient, LLMBlockedError` (`app/discord_client.py:27`) - LLM chat + safety errors
- `app.multi_llm_pool.MultiLLMPool, ConversationOrchestrator` (`app/discord_client.py:33`) - Multi-model conversations
- `app.preference_manager.PreferenceManager` (`app/discord_client.py:43`) - User preference injection
- `app.context_intelligence.ContextIntelligence` (`app/discord_client.py:45`) - Memory retrieval
- `app.tool_pipeline.AgentLoop, ToolContext, AgentLoopResult` (`app/discord_client.py:62`) + `app.tools.get_pipeline_registry` (`app/discord_client.py:63`) - Agentic tool calling
- `app.session_state.SessionStateManager` (`app/discord_client.py:67`) - Ephemeral session tracking
- `app.model_registry.resolve, get_registry` (`app/discord_client.py:68`) + `app.model_config.parse_family_ref, resolve_family_ref` (`app/discord_client.py:69`) - Model ID resolution

**Imported By**: `main.py:12` only.

#### app/llm_client.py (LLM core)
**Imports/Uses**:
- `app.config.LLMSettings` (`app/llm_client.py:7`) - Provider/model/rate-limit settings
- `app.tools` (`app/llm_client.py:9`) - `web_search`, `execute_tool`, tool-request dataclasses
- `app.model_config.get_model_config` et al. (`app/llm_client.py:10`) - Per-model token limits and thinking support; consulted at init (`app/llm_client.py:99`) and per-call for overrides (`app/llm_client.py:183`, `:292`); gates thinking params on `supports_thinking` (`app/llm_client.py:220`, `:346`)
- `app.model_registry.resolve` (`app/llm_client.py:19`) - Live model-ID lookup

**Imported By**:
- `app/discord_client.py:27` - Main chat path
- `app/multi_llm_pool.py:11` - One `LLMClient` per pooled persona

#### app/multi_llm_pool.py
**Imports/Uses**: `app.config.LLMSettings` (`:10`), `app.llm_client.LLMClient` (`:11`), `app.model_config.resolve_model_name` (`:12`), `app.storage.Storage` (`:13`)

#### app/context_intelligence.py
**Imports/Uses**: `app.config.LLMSettings` (`:23`), `app.model_registry.resolve` (`:24`); calls `storage.search_messages_fts()` for FTS retrieval (`app/context_intelligence.py:664`) and the storage-attached embedding service (`:627`)

#### app/tools.py ↔ app/tool_pipeline.py
- `app/tools.py:16` imports `ToolContext, ToolRegistry, ToolResult` from `tool_pipeline` and builds the registry in `get_pipeline_registry()` (`app/tools.py:558`)
- `tool_pipeline` defines the framework: `ToolResult` (`app/tool_pipeline.py:21`), `ToolContext` (`:31`), `ToolRegistry` (`:80`), `AgentLoop` (`:177`)
- `app/tools.py` also pulls `app.repo_cache.RepoCacheManager` (`:14`) and `app.retrieval_service` (`:15`) for repo-aware tools

#### app/memory_manager.py (legacy)
`MemoryManager` (`app/memory_manager.py:99`) is **no longer imported by any live module** — it was split into `app/preference_manager.py` (preferences only, see `app/preference_manager.py:56`) and `app/session_state.py` (session state, see `app/session_state.py:9`), which are what `discord_client` actually wires up.

### Data Flow

#### AppConfig (shared configuration)
**Producer**: `AppConfig.load()` (`app/config.py:306`; class at `:290`) called once from `main.py:16`. `config.py` itself uses `app.model_registry.resolve` (`app/config.py:6`) for default model IDs.
**Consumers**:
- `start_discord_bot(cfg)` (`app/discord_client.py:21920`) - whole config into `BBSBot` (`app/discord_client.py:339`)
- `cfg.app.db_path` → `Storage(...)` (`app/discord_client.py:21921`; default `app/config.py:541`)
- `cfg.llm` (`LLMSettings`, `app/config.py:60`) → `LLMClient(cfg.llm)` (`app/discord_client.py:372`), `MultiLLMPool(cfg.llm, storage)` (`:416`), `ContextIntelligence(storage=..., settings=cfg.llm, ...)` (`:448`)

#### Storage (single shared instance)
**Producer**: created and `init()`-ed once in `start_discord_bot` (`app/discord_client.py:21921`).
**Consumers** (the same instance is passed by reference, never re-created):
- `BBSBot` - ~419 `self.storage.*` call sites across the command handlers
- `MultiLLMPool` / `ConversationOrchestrator` (`app/discord_client.py:416-417`)
- `PreferenceManager(storage=storage)` (`app/discord_client.py:425`)
- `ContextIntelligence` (`app/discord_client.py:448`; uses it at `app/context_intelligence.py:187`, `:664`)

#### LLM chat request (agentic path)
1. `BBSBot` builds messages via `self.llm_client.build_system_messages(...)` (`app/discord_client.py:20105`; def at `app/llm_client.py:147`) and `build_llm_kwargs(...)` (`:20111`; def at `app/llm_client.py:168`)
2. Constructs `AgentLoop(registry=self._tool_registry, litellm_client=self.llm_client._litellm, ...)` (`app/discord_client.py:20116-20118`) — the registry was built once at startup from `get_pipeline_registry()` (`app/discord_client.py:381`)
3. `loop.run(...)` (`app/discord_client.py:20126`) iterates LLM ↔ tool calls; tools execute against `ToolContext`
4. Non-agentic paths call `self.llm_client.complete(...)` directly (e.g. `app/discord_client.py:8232`, `:20238`; def at `app/llm_client.py:229`)

#### Memory context injection
**Producer**: `ContextIntelligence.build_smart_context(...)` invoked from the chat path (`app/discord_client.py:19734`)
**Sources**: `Storage.search_messages_fts()` multi-strategy FTS (`app/context_intelligence.py:664`), mini-LLM query generation via `app.model_registry.resolve` (`app/context_intelligence.py:24`)
**Consumer**: injected into the system messages sent through `LLMClient`/`AgentLoop`.

## Configuration Files

| File | Purpose |
|------|---------|
| `config.yaml` | Main configuration (gitignored) |
| `config.example.yaml` | Example config with all options documented |
| `requirements.in` | Direct Python dependencies and floors (edit this) |
| `requirements.txt` | Hashed lock generated from `requirements.in` by `Scripts/lock_requirements.sh` |
| `requirements-dev.in` | Dev/test dependencies (edit this) |
| `requirements-dev.txt` | Hashed dev lock, consistent with `requirements.txt` |
| `pytest.ini` | Pytest configuration |
| `.env` | Environment variables (gitignored) |
| `.gitignore` | VCS exclusions |

### Key Config Sections
- **discord**: Token, guild ID, role IDs, command scope
- **app**: DB path, log path, theme settings
- **llm**: Model, API keys, rate limits, memory, tools, group context, report model
- **compliance**: AI disclosure, crisis protocol, health filter, minor protection, privacy, metrics
- **github_issues**: GitHub integration for /report

## Architecture Patterns

### Design Patterns
- **Observer/Event-Driven**: discord.py event system (on_message, on_ready, etc.)
- **Strategy**: Model-specific thinking params via `get_thinking_params()`
- **Factory**: `AppConfig.load()` constructs entire config tree from YAML
- **Facade**: `BBSBot` wraps Storage, LLMClient, MultiLLMPool, compliance systems
- **Pipeline**: Message -> intent detection -> context building -> LLM -> response formatting
- **Cache-Aside**: `QueryCache` in context_intelligence, `RepoCacheManager` for repos

### Architectural Style
- **Monolithic async application** with single entry point
- **Layered**: Discord UI -> Business logic -> Storage -> SQLite
- **Event-driven**: All message processing via discord.py event loop
- **Plugin-like**: Compliance and the repo system are semi-independent subsystems

### Data Isolation
- **Per-guild** via `guild_id`: profiles, settings, user_keys, polls, contests
- **Per-scope** via `scope_id`: llm_sessions, llm_messages, memories, preferences
- **Per-channel** via `channel_id`: boards, private_channels, multi_llm_channels
- **In-memory**: `_sessions` (per-user LLM state), `_channel_contexts` (group awareness)

## Development Guidelines

### Adding a New Slash Command
1. Define async method in `BBSBot` with `@app_commands` decorators
2. Register in `setup_hook()` (line 3109)
3. Add to `AVAILABLE_COMMANDS` in `command_validator.py:6`
4. Add to appropriate permission set (USER/MODERATOR/ADMIN)
5. Add help entry in help system
6. Update `help_generator.py` if new category needed

### Adding a New LLM Model
1. Add `ModelConfig` entry in `model_config.py:MODEL_CONFIGS` (line 47)
2. If new thinking mode, update `THINKING_TRIGGERS` (line 693)
3. If new provider, add to `llm_models.py:DEFAULT_PROVIDERS` (line 82)
4. Test with `/llm models` command

### Adding a Database Table
1. Add CREATE TABLE to `SCHEMA` in `storage.py:71`
2. Add migration method in Storage class
3. Call migration from `init()` (line 1098)
4. Add async CRUD methods

### Testing
```bash
source .venv_linux/bin/activate
pytest tests/ -v                    # Run all tests
pytest tests/test_config.py -v      # Config tests only
pytest tests/test_report_drafts.py  # Report draft tests
```

## Performance Considerations

### Token Budget Management
- `estimate_tokens()` at `model_config.py:1212` — fast 4-chars-per-token estimate
- `truncate_to_token_budget()` at `model_config.py:1230` — hard truncation
- Group context capped at 6000 chars (~1500 tokens)
- History capped at 10 messages per session

### Rate Limiting
- Per-user per-minute limit (`config.llm.per_minute_limit`)
- DB-backed rate tracking in `storage.py:record_rate_limit()` (line 1468)
- In-memory deque for fast checking (`BBSBot._rate`)

### Memory Efficiency
- In-memory session timeout (configurable, default 30 min)
- Channel context timeout (configurable, default 20 min)
- Rolling buffer cap (configurable, default 30 messages)
- Memory cache flush to DB when exceeding `max_cache_size_kb`

### Connection Pooling
- `Storage.get_connection()` (line 1405) — async context manager
- `LLMRequestPool` (line 15 in `llm_pool.py`) — ThreadPoolExecutor for concurrent LLM calls

### Caching
- `QueryCache` in context_intelligence — avoids repeat mini-LLM calls
- `RepoCacheManager` — file-based cache for cloned repos
- `_help_doc_cache` — in-memory help document cache
- FTS query result caching in storage
