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
- `llm_sessions`: Chat session tracking
- `llm_messages`: Message history
- `bot_interactions`: Command usage logs
- `rate_limits`: Per-user per-guild rate limiting
- `report_issue_log`: GitHub issues filed from reports, for the per-user and per-guild daily caps (`guild_id` is `'0'` for DMs)
- `reports`: User reports; `visibility` (`public`/`private`) and `visibility_reason` record the decision about where the GitHub issue goes and why (`guild_id` scopes it). `visibility` is the decision, not proof of filing: an empty `github_issue_url` means no issue was filed. Reason codes:
  - `target_private`: the target is not a public target
  - `thread_source`: the report was converted from a thread
  - `no_consent`: the path cannot ask the reporter for consent (for example the AI chat tool)
  - `reporter_choice`: the reporter chose private (up front or at the consent question)
  - `security_label`: the Security label forces private
  - `has_attachment`: an attachment or screenshot is present
  - `from_dm`: the report was sent in a DM
  - `secret_pattern`: a fixed rule found a credential-like string
  - `personal_pattern`: a fixed rule found a personal detail (email, invite, mention, Discord link or ID)
  - `model_unavailable`: no decision model is configured (a configured model whose API key is missing records `model_error`)
  - `model_error`: the decision model failed or gave an unusable answer
  - `model_flagged`: a model probability reached the `public_max_probability` threshold
  - `bad_threshold`: `public_max_probability` is not a number in (0, 1]
  - `consented`: the reporter agreed to post publicly (the only reason recorded with `public`)
  - `consent_declined`: the reporter cancelled or did not answer; nothing was filed
  - `target_disabled`: the project is flagged public and is disabled, or the report's repository adopts the policy of such a project (through another project or the `github_issues` fallback); nothing was filed on GitHub
  - `private_repo_unsafe`: the private repository is public, unreachable or has no token; nothing was filed
  - `public_without_private_repo`: a public target with no usable private repository; nothing was filed
  - `target_changed`: the report's target was removed, or no longer files the report's category, between the decision and filing; nothing was filed (a target that became a disabled public one records `target_disabled`)
  - `private_repo_invalid`: the target's private repository is set but unusable (not owner/name, or the same repository as `repo`), or is not a string (a wrong YAML type in `github_issues.private_repo`, or a non-text value in the table); nothing was filed
  - `public_flag_invalid`: the target's public flag is neither true nor false (a wrong YAML type in `github_issues.public`, or a value other than 0 or 1 in the table); nothing was filed
  - `target_protected_elsewhere`: a DM, or a server with no target of its own for the report, fell back to `github_issues`, whose repository another server marks public or gives a private repository, and `github_issues` has no private repository of its own; nothing was filed
  - `repo_token_missing`: a public filing's repository has no GitHub token; nothing was filed
- `report_repos`: Per-guild report targets; `public` (0/1) marks a public repo whose issues are redacted, `private_repo` (owner/repo), when set, receives every full report whatever `public` says (`guild_id` scopes it). One deliberate cross-guild read: `report_repo_protected_anywhere(repo)` answers only yes or no (does any server mark that repository public or give it a private repository), so a DM or a server without its own target never sends a full report into a repository another server protects; it returns no server, name or setting
- `report_drafts`: Interview drafts; `from_thread` 1 marks a draft built from a Discord thread, 0 one that was not, and NULL (drafts made before the column) is unknown and treated as from a thread, so never public. A draft with `contributors` is from a thread whatever the flag says (only `/report from-thread` writes them); the migration marks those 1, per guild, on every start (`guild_id` scopes it)
- `fortune_cache`: Daily fortune per user per guild
- `polls`: Poll definitions (title, type, dates, settings)
- `poll_options`: Poll options with optional images
- `poll_votes`: User votes with rank support for ranked choice
- `feedback_outbox`: Queued /feedback submissions awaiting VOC delivery

## Multi-Guild Data Isolation

The bot supports running on multiple Discord servers with isolated data.
The hard rule (every guild-scoped table and query must preserve isolation)
lives in `AGENTS.md`. This section lists which column carries the scope.

### Isolated by guild_id
Most tables include a `guild_id` column to separate data:
- `profiles`, `settings`, `user_keys`, `user_plans`, `user_away`
- `news_items`, `personality_profiles`, `bbs_stats`, `contest_events`
- `rate_limits`, `fortune_cache`, `polls`, `poll_votes`, `report_issue_log`
- `feedback_outbox` (`guild_id` is nullable — DM feedback has none; the
  rate-limit and duplicate-guard queries are deliberately keyed per `user_id`
  across guilds)

### Isolated by scope_id
Tables using `scope_id` (equivalent to guild_id):
- `llm_sessions`, `llm_messages`, `bot_interactions`
- `memories`, `user_preferences`

### Isolated by channel_id
Tables keyed by Discord channel (inherently guild-scoped):
- `boards`, `private_channels`, `channel_requirements`
- `multi_llm_channels`, `multi_llm_conversations`
