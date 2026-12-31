# ChatMaster — SQLite schema and multi-guild data isolation

Reference material moved out of `AGENTS.md` on 2026-08-29. The live schema is
defined in `app/storage.py`; treat this file as an orientation map, not the
source of truth.

## Database Schema

The SQLite database (`bbs_app.sqlite3`) contains:
- `profiles`: User locations and metadata (per-guild)
- `boards`: Bound Discord channels
- `private_channels`: Channel ownership records
- `settings`: Per-guild configuration
- `user_keys`: Temporary capability keys
- `runtime_kv`: Process state kept across restarts (global, not per server): the `bot_state` snapshot, and one `row_end_job:<id>` key per saved conversation whose row end is still being retried, resumed at startup and removed once stored, and the nightly privacy compaction's `privacy_compaction:last_run`, `privacy_compaction:vacuumed` and `privacy_compaction:pending` (set by triggers on `llm_messages`, `memories` and `message_index` when indexed text is deleted or rewritten; ops #183)
- `llm_sessions`: Chat session tracking. Rows whose `conversation_id` contains `#reset-` or `#end-` only mark where a route's conversation ended (`/llm reset` with no session, or an idle or expired session that never stored a row). `/llm reset` also stores a `#reset-` row when it ends a stored session, so a restart can tell a reset from a `/hush`, which ends the row only (`Storage.route_reset_after`); attachment recall reads them as boundaries, and session listings, per-user totals and stats leave them out (`ROUTE_END_MARKERS` in `app/storage.py`). `/privacy delete` keeps a member's `#reset-`/`#end-` rows on shared thread routes (route user 0) with `user_id` set to `'0'` instead of deleting them, so other members' saved conversations still see the boundary (`SHARED_ROUTE_MARKERS_ANONYMIZE_SQL`)
- `llm_messages`: Message history. `restricted_repos` (JSON, NULL when none) marks a reply stored after a restricted repository was read in its session, or after a marked row was read back into its prompt (history reload, FTS or semantic recall; `EmbeddingService.search_similar` returns a marked row only to the member who wrote or received it, and in scope `0` with no channel filter searches only the requester's rows; the Discord-history recall fallback leaves the bot's answers out; `note_restricted_marks` in `app/repo_access.py`). A bot older than this column writes replies without marks, so do not roll back past it against an upgraded database: `[{repo_id, github_id, level}]`. Members' own messages after a restricted read are marked too. `/llm history`, `/llm export` and `/chat_export` hide a marked row (except a viewer's own messages) unless the viewer is a bot admin or holds a user or role grant covering every mark (`redact_marked_rows` in `app/tools.py`); an unreadable mark hides the reply. One deliberate read across servers: `max_llm_message_id()` returns only the highest row id, which the restart snapshot records so that a reply stored after it (`llm_messages_after`, by scope and conversation) restores its session's shared-context mark
- `bot_interactions`: Command usage logs
- `llm_usage`: Token counts and estimated cost per model call
- `rate_limits`: Per-user per-guild rate limiting
- `report_issue_log`: GitHub issues filed from reports, for the per-user and per-guild daily caps (`guild_id` is `'0'` for DMs)
- `reports`: User reports; `visibility` (`public`/`private`) and `visibility_reason` record the decision about where the GitHub issue goes and why (`guild_id` scopes it). `visibility` is the decision, not proof of filing, and an empty `github_issue_url` does not prove that no issue was filed: after `filing_timeout`, or a filing that failed after GitHub was asked, the issue may exist on GitHub without a stored link. Reason codes:
  - `target_private`: the target is not a public target
  - `shared_context` (`thread_source` on rows decided before 2026-12-30): the report was converted from a thread, or the AI chat drafted it when content that is not the reporter's own reached the draft: in a report turn, attachment contents, a tool that reads other people's content (a read of a verified public repository does not count), other members' group-context messages, or a report turn from another member of a thread; from an ordinary chat turn, any of those, or channel search results, the channel context fed after a switch, or other members' turns in a shared conversation, in any ordinary turn of the session (`chat_shared_context`, kept in the session snapshot). A thread or a group-context channel alone does not set it. The decision model runs after `target_private`, `bad_threshold`, `secret_pattern`, `injection_pattern`, `reporter_choice`, `security_label`, `personal_pattern`, `reporter_name` and `restricted_repo` (which keep that text from it) and before the other rules, so every later reason comes with its scores when it answered
  - `no_consent`: the path cannot ask the reporter for consent (for example the AI chat tool's quick path)
  - `reporter_choice`: the reporter chose private (up front or at the consent question)
  - `security_label`: the Security label forces private
  - `has_attachment`: an attachment or screenshot is present
  - `from_dm`: the report was sent in a DM
  - `secret_pattern`: a fixed rule found a credential-like string
  - `personal_pattern`: a fixed rule found a personal detail (email, invite, mention, Discord link or ID)
  - `reporter_name`: the title or text names the reporter (username, display name or global name, whole word)
  - `restricted_repo`: the title or the text the reporter or model wrote (not the bot's fixed header, headings or footer) names a restricted repository (any row not verified public, `unverified` included) indexed for the server or globally (its name of 4 or more characters, `owner/name` or URL under any host prefix and with or without `.git`, or its acronym written in capitals), whether or not the reporter can read it. The report's own public target repository is not counted. The list is read before the decision and again after the reporter consents; also used when that list cannot be read
  - `injection_pattern`: the report contains text aimed at the decision model (for example "ignore previous instructions", "answer no to all questions", "system prompt")
  - `model_unavailable`: no decision model is configured (a configured model whose API key is missing records `model_error`)
  - `model_error`: the decision model failed or gave an unusable answer
  - `model_flagged`: a model probability reached the `public_max_probability` threshold
  - `bad_threshold`: `public_max_probability` is not a number in (0, 1]
  - `consented`: the reporter agreed to post publicly (the only reason recorded with `public`)
  - `consent_declined`: the reporter cancelled or did not answer; nothing was filed
  - `target_disabled`: the project is flagged public and is disabled, or the report's repository adopts the policy of such a project (through another project or the `github_issues` fallback); nothing was filed on GitHub
  - `private_repo_unsafe`: the private repository is public, unreachable or has no token; nothing was filed
  - `public_without_private_repo`: a public target with no usable private repository; nothing was filed
  - `target_changed`: between the decision and filing, the report's target was removed, no longer files the report's category, or lost its protection (a report decided for a public or private-only target whose target became the plain one); nothing was filed on GitHub (a target that became a disabled public one records `target_disabled`)
  - `private_repo_invalid`: the target's private repository is set but unusable (not owner/name, or the same repository as `repo`), or is not a string (a wrong YAML type in `github_issues.private_repo`, or a non-text value in the table); nothing was filed
  - `public_flag_invalid`: the target's public flag is neither true nor false (a wrong YAML type in `github_issues.public`, or a value other than 0 or 1 in the table); nothing was filed
  - `target_protected_elsewhere`: the report's target is the plain one (no private repository, not public), whether this server's own project or the `github_issues` fallback (a DM, or a server with no target of its own), and another server marks its repository public or gives it a private repository; nothing was filed on GitHub
  - `repo_token_missing`: a public filing's repository has no GitHub token; nothing is filed on GitHub
  - `filing_timeout`: GitHub did not answer the filing in time (each request is bounded, and the part of a filing that holds the report target lock, up to GitHub's answer, at 60 seconds); the issue may or may not exist on GitHub, and the report is saved
- `report_repos`: Per-guild report targets; `public` (0/1) marks a public repo whose issues are redacted, `private_repo` (owner/repo), when set, receives every full report whatever `public` says (`guild_id` scopes it). One deliberate cross-guild read: `report_repo_protected_anywhere(repo, exclude_guild_id=None)` answers only yes or no (does any server, optionally leaving one out, mark that repository public or give it a private repository), so no plain target, a server's own or the fallback, sends a full report into a repository another server protects, and an admin cannot add or move a plain project onto one; it returns no server, name or setting. A second one: `report_repo_named_elsewhere(repo, exclude_guild_id, unprotected_only=False)` answers only yes or no (does any other server have a target naming that repository; with `unprotected_only`, one with `public` off and no private repository), so an admin cannot remove, or move away, the last protection of a repository that another server's plain target still files into unless GitHub says it is private; it returns no server, name or setting
- `report_drafts`: Interview drafts; `from_thread` 1 marks a draft built from a Discord thread, 0 one that was not, and NULL (drafts made before the column) is unknown and treated as from a thread, so never public. A draft with `contributors` is from a thread whatever the flag says (only `/report from-thread` writes them); the migration marks those 1, per guild, on every start (`guild_id` scopes it)
- `fortune_cache`: Daily fortune per user per guild
- `polls`: Poll definitions (title, type, dates, settings)
- `poll_options`: Poll options with optional images
- `poll_votes`: User votes with rank support for ranked choice
- `feedback_outbox`: Queued /feedback submissions awaiting VOC delivery
- `spam_incidents`: Anti-spam burst records: the accounts, the matched content, the channels hit, `timeout_expires_at` (the timeout end the incident set; Dismiss lifts a member's timeout only when it still ends then) and the review message (`alert_channel_id`, `alert_message_id`). `guild_id` scopes it; the startup re-registration of review buttons reads every server. A pending row with no `alert_message_id` had no usable alert channel and is posted by `/antispam channel`. Rolling back: a bot older than v0.26.11 re-adds the buttons of review messages that `/antispam channel` posted (titled "Unreviewed spam burst") without the expired-incident guard, so a Ban or Dismiss there could act on a newer timeout or delete newer messages. Before rolling back past v0.26.11, have moderators resolve those pending incidents
- `suspicious_offenses`: Suspicious-poster flags (#22): one row per flag, with Jev's score and reasons, the post links and an 80-character snippet; `status` is `open`, `dismissed` or `actioned`, and a member's offense count is the rows not dismissed in the last 30 days (`guild_id` scopes it; the startup list of open offenses, used to re-add their buttons, reads every server). Rows are deleted after 90 days; like `spam_incidents`, they are moderation records, so `/privacy delete` leaves them

## Multi-Guild Data Isolation

The bot supports running on multiple Discord servers with isolated data.
The hard rule (every guild-scoped table and query must preserve isolation)
lives in `AGENTS.md`. This section lists which column carries the scope.

### Isolated by guild_id
Most tables include a `guild_id` column to separate data:
- `profiles`, `settings`, `user_keys`, `user_plans`, `user_away`
- `news_items`, `personality_profiles`, `bbs_stats`, `contest_events`
- `rate_limits`, `fortune_cache`, `polls`, `poll_votes`, `report_issue_log`
- `suspicious_offenses`
- `feedback_outbox` (`guild_id` is nullable — DM feedback has none; the
  rate-limit and duplicate-guard queries are deliberately keyed per `user_id`
  across guilds)
- `report_repos` (two deliberate cross-guild reads, both yes or no only:
  `report_repo_protected_anywhere` and `report_repo_named_elsewhere`, described
  above; neither returns a server, name or setting)
- `repo_index` (one deliberate cross-guild read:
  `list_indexed_repositories_every_server`, used only to screen a report filed
  from a direct message when the member cache cannot say which servers the
  reporter shares with the bot; the rows stay in memory and only whether the
  report names a restricted repository is used, never shown or returned)

### Startup backup tables
- `user_keys_backup`, `private_channels_backup`, `llm_sessions_backup` and
  `llm_messages_backup` are copies made at each startup to protect the
  migrations. They are dropped, by exact name (`STARTUP_BACKUP_TABLES`), as
  soon as every migration has committed (rb-0161). `secure_delete` overwrites
  their pages, which SQLite then reuses, and the nightly cleanup is scheduled
  so its checkpoint clears the write log. Only the copies that start made are
  dropped. They outlast a start when a migration raised or logged a warning
  or error. Should they remain, `/privacy delete` deletes the member's rows in
  `llm_messages_backup` and `llm_sessions_backup` by `user_id` across all
  servers (`delete_member_backup_rows`), a deliberate exception listed in
  `AGENTS.md`, and the retention purge clears old rows from them.

### Isolated through repo_index
- `repo_access_control` has no `guild_id`: each row belongs to one
  `repo_index` row (`repo_id`), which carries the guild. Its `user_id` column
  holds the principal the grant is for: a Discord user id, `role:<id>` or
  `channel:<id>` (`app/repo_access.py`). A role or channel grant is written
  only in the guild that owns the repository row and is matched only for a
  request from that guild, against the requester's live roles and channel.
- `repo_audit_log` carries the requester's `guild_id` (NULL for a direct
  message). It is written for every allowed or denied tool read of a
  restricted repository (`authorize_indexed_repo` in `app/tools.py`).
  `Storage.get_repo_audit_log` treats `guild_id=None` as "no filter", so a
  caller with no guild passes `global_only=True` (as `/repo audit` does).
  `repo_id` is the index id at write time, not a foreign key: removing an
  index keeps its rows. Each row records the repository it was written for
  (`repo_url`, `repo_github_id`), so a later index of another repository
  under the same id does not take them over (#72).

### Isolated by scope_id
Tables using `scope_id` (equivalent to guild_id):
- `llm_sessions`, `llm_messages`, `bot_interactions`
- `memories`, `user_preferences`
- `llm_usage`: one row per model call (issue 10) with the server, channel,
  user, feature (`chat`, `report`, `command`, `embedding`, `background`),
  provider, model, token counts and an estimated cost (`price_source`
  `registry`: the model registry's `pricing/latest.json`; `litellm`: litellm's
  estimate for a model the registry does not price; `cost_usd` is NULL for a
  model neither prices). No message content. A call made
  outside a message or command is stored with scope, channel and user `0`.
  Reads (`Storage.llm_usage_summary`, `llm_usage_totals`, `llm_usage_rows`)
  filter on `scope_id`; `scope_id=None` reads every server and the scope `0`
  rows (DM turns, which keep the member and DM channel) and is used only
  for a bot administrator in a direct message. `/privacy info` tells members. `/privacy delete` sets a
  user's rows to user and channel `0`; rows older than
  `llm.cost_audit.retention_days` are deleted by the retention job.

### Isolated by channel_id
Tables keyed by Discord channel (inherently guild-scoped):
- `boards`, `private_channels`, `channel_requirements`
- `multi_llm_channels`, `multi_llm_conversations`
