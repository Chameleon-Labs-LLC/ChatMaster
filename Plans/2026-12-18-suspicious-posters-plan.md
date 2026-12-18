# Suspicious posters (#22): implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (Leland chose native execution, 2026-12-18). Steps use checkbox (`- [ ]`) syntax.

**Goal:** flag members who keep posting solicitations and won't engage. Alert the moderators. When a server opts in, time out or kick a member after N offenses.

**Architecture:** the pure logic lives in a new `app/suspicious.py`:
- the solicitation check;
- the activity tracker;
- the Jev questions;
- the score combiner;
- the auto-action rule.

Offenses are stored in a new guild-keyed table, `suspicious_offenses`, in `app/storage.py`.

`app/discord_client.py` wires these into `on_message` (next to `_record_and_detect_spam`). It also posts the alert with a persistent view, and adds `/antispam` subcommands.

**Tech stack:** discord.py, aiosqlite, and the Jev `DecisionModel` (`app/decision_model.py`).

**Spec:** `Plans/2026-12-18-suspicious-posters-design.md`

## Global Constraints

- **Default and alerts:** off by default (`suspicious_enabled` setting). Moderators only; the poster is never told (no public reply, no DM).
- **Auto action:**
  - `none|timeout|kick`, default `none`;
  - `offenses` defaults to 3;
  - `duration_hours` defaults to 24, maximum 672;
  - no bans.
- **Scoring:**
  - a flag needs solicitation ≥ 0.6 AND at least one of scam, avoids-engagement or bot-like ≥ 0.7;
  - the same fingerprint is not flagged twice within 24 h;
  - offenses count the non-dismissed rows from the last 30 days;
  - activity is kept for 7 days.
- **Scope:** no check when Jev is off or unconfigured (`_decision_model_usable()`). Exemptions are `_is_spam_exempt`.
- **Data:**
  - every query is keyed by `guild_id`;
  - the only message text stored is a snippet of at most 80 characters;
  - every error is logged;
  - outgoing text goes through `_sanitize`.
- **Commands:**
  - subcommands of the existing `antispam` group only (no new top-level command);
  - help kept in step in four places (`_add_help`, `command_validator`, `Scripts/generate_help_docs.py`, `html_guide_generator` if listed);
  - category "Administration".

## Review Focus

1. Jev raises `DecisionModelError` or times out → no flag, the error is logged, and message handling carries on.
2. The bot lacks Moderate Members or Kick Members → the alert still posts and says the action failed. Nothing crashes.
3. A member who is already timed out, or has left the server → the auto action is skipped and logged.
4. Two posts racing for the same member → at most one alert per fingerprint per 24 h (an in-memory guard is set before the Jev call).
5. A Dismiss press after a restart → the persistent view is re-added for open offenses on startup.

---

### Task 1: Pure logic, `app/suspicious.py`

**Files:**
- Create: `app/suspicious.py`
- Test: `tests/test_suspicious.py`

**Interfaces (produces):**
- `looks_like_solicitation(text: str) -> bool`: a case-insensitive word list. It covers looking for / seeking (dev, developer, partner, team, people), hiring, "DM me", "paid opportunity", "work with me", "business partner", and "partner in the".
- `ActivityTracker(retention_days: int = 7)` with these methods:
  - `record_post(guild_id, user_id, channel_id, message_id, fingerprint, created_at, jump_url)`;
  - `record_reply(guild_id, from_user_id, to_user_id)`;
  - `posts(guild_id, user_id) -> list[PostRecord]`;
  - `engagement(guild_id, user_id) -> tuple[int, int]` (received, written);
  - `prune(now)`.

  Bounded: at most 200 posts per member.
- `is_repeat(posts, rec, *, min_gap_seconds=3600, threshold=0.9) -> bool`. It uses `anti_spam.similar` on the fingerprints, and only compares against posts at least 1 h older.
- `QUESTIONS: dict[str, Question]`, keyed `solicitation`, `scam`, `avoids_engagement`, `bot_like`.
- `build_state(text: str, posts: list, engagement: tuple[int, int]) -> str`. The state holds the latest text, the number of posts and channels in 7 days, repeat count, and replies received and written. It holds no user IDs or names.
- `combine(answers: dict[str, float]) -> tuple[bool, list[str]]`, returning the flag and the names of the questions that tripped.
- `auto_action(offense_count: int, action: str, threshold: int) -> str | None`. It returns `action` when `action != "none"` and `offense_count >= threshold`.
- `SuspiciousSettings` dataclass (`enabled=False, action="none", offenses=3, duration_hours=24`) and `async load_settings(storage, guild_id) -> SuspiciousSettings`. It reads `suspicious_enabled` and `suspicious_policy` (one JSON value holding the action, offenses and duration, so a reader never sees half a change), and clamps bad values to the defaults or limits.

- [ ] **Step 1:** write the tests:
  - `looks_like_solicitation`: true for "Looking for developers to build my app" and "need a partner in the US"; false for "anyone looking for the docs?" and "hi all";
  - `is_repeat`: true for the same text more than 1 h apart, false for under 1 h;
  - `combine`:
    - `{solicitation:.9, scam:.8, avoids_engagement:.1, bot_like:.1}` → `(True, ["scam"])`;
    - `{solicitation:.5, scam:.99, ...}` → `False`;
    - `{solicitation:.9, all others .69}` → `False`;
  - `auto_action`: `(3,"timeout",3)` → `"timeout"`; `(2,"kick",3)` → `None`; `(9,"none",3)` → `None`;
  - `load_settings` against a fake storage: `duration_hours "9999"` → 672, `offenses "0"` → 3, `action "ban"` → `"none"`;
  - tracker: posts older than 7 days are pruned; engagement counts both directions.
- [ ] **Step 2:** run `tests/test_suspicious.py`. It fails because the module is missing.
- [ ] **Step 3:** implement.
- [ ] **Step 4:** run the tests again. They pass.
- [ ] **Step 5:** commit `feat: suspicious-poster scoring logic (#22)`.

### Task 2: Storage, `suspicious_offenses`

**Files:**
- Modify: `app/storage.py` (schema next to `spam_incidents`; methods after the spam incident methods)
- Modify: `Docs/Instructions/db-schema.md`
- Test: `tests/test_suspicious_storage.py`

**Interfaces (produces):**
- **Table columns:** `id INTEGER PK, guild_id TEXT NOT NULL, user_id TEXT NOT NULL, fingerprint TEXT, score REAL, reasons TEXT (json), jump_urls TEXT (json), snippet TEXT, status TEXT NOT NULL DEFAULT 'open', alert_channel_id TEXT, alert_message_id TEXT, resolved_by TEXT, resolved_at TEXT, created_at TEXT NOT NULL`, plus an index on `(guild_id, user_id)`.
- `create_suspicious_offense(*, guild_id, user_id, fingerprint, score, reasons, jump_urls, snippet) -> int`. The snippet is cut to 80 characters.
- `set_suspicious_alert_message(offense_id, channel_id, message_id) -> None`.
- `get_suspicious_offense(offense_id) -> dict | None`.
- `count_suspicious_offenses(guild_id, user_id, days=30) -> int`, counting rows whose status is not `dismissed`.
- `resolve_suspicious_offense(offense_id, status, by_user_id) -> bool`. Only an `open` row changes; the return value says whether it changed.
- `recover_and_list_open_suspicious_offenses() -> list[dict]`, for re-adding views at startup.

- [ ] **Step 1:** write the tests:
  - create then count gives 1;
  - a dismissed row is not counted;
  - a 31-day-old row is not counted (set `created_at` directly);
  - another guild's rows are not counted;
  - `resolve` on a row that is already resolved returns False;
  - the snippet is cut to 80 characters.
- [ ] **Step 2:** run the tests. They fail.
- [ ] **Step 3:** implement, and add the table to db-schema.md.
- [ ] **Step 4:** run the tests. They pass.
- [ ] **Step 5:** commit `feat: suspicious_offenses table (#22)`.

### Task 3: Wiring, alert, view, commands

**Files:**
- Modify: `app/discord_client.py`
- Modify the help in all four places, then `Scripts/Admin_Moderator_Features.md` and `website/help-data.js` (regenerated)
- Test: `tests/test_suspicious_wiring.py`

**Interfaces:**
- Consumes everything from Tasks 1 and 2, plus `self.decision_model.decide(state, QUESTIONS)`.
- Produces:
  - `SuspiciousPosterView(client, offense_id)`: persistent, with the custom IDs `suspicious:dismiss|timeout|kick:{id}`. Only moderators can use it.
    - **Dismiss** resolves the row as `dismissed`.
    - **Timeout** applies `member.timeout(timedelta(hours=settings.duration_hours))` and resolves the row as `actioned`.
    - **Kick** applies `member.kick(reason=…)` and resolves the row as `actioned`.
    - On Forbidden or a missing member, the view replies to the moderator privately with what failed.
  - `async _check_suspicious_poster(message) -> None`. It is called from `on_message` right after `_record_and_detect_spam`, guild messages only. It:
    1. returns unless the settings are enabled and Jev is usable;
    2. records engagement: a reply (`message.reference.resolved` author) or a mention records `record_reply`;
    3. skips exempt members;
    4. records the post;
    5. gates on `looks_like_solicitation or is_repeat`;
    6. applies the 24 h in-memory guard per `(guild, user, fingerprint)`;
    7. calls Jev and `combine`. If flagged, it creates the offense, posts an embed to `_resolve_spam_alert_channel` with the view and saves the alert message. It then counts offenses, and if `auto_action` returns an action, applies it and edits the alert to say so.

    Every exception is logged, and none of them reaches `on_message`.
  - `/antispam suspicious state:on|off` sets `suspicious_enabled`. `/antispam suspicious_action action:none|timeout|kick offenses:int=3 duration_hours:int=24` (choices; validated with the same clamps) sets `suspicious_policy`.
  - `/antispam status` gains a "Suspicious posters:" line (on/off, action, N, hours). It warns about missing Kick Members when the action is kick, and says when Jev is unavailable.
  - Startup re-adds `SuspiciousPosterView` for each open offense, next to `SpamBanProposalView` (line ~1821).

- [ ] **Step 1:** write the tests, each with a fake client built like the existing anti-spam tests, a fake decision model and fake storage. Pin Review Focus 1 to 4:
  - `test_disabled_server_never_calls_jev`;
  - `test_jev_error_logs_and_does_not_flag` (Review Focus 1);
  - `test_flag_creates_offense_and_posts_alert`;
  - `test_third_offense_times_out_when_action_timeout`;
  - `test_kick_forbidden_is_logged_and_alert_still_posts` (Review Focus 2);
  - `test_member_gone_skips_action` (Review Focus 3);
  - `test_same_fingerprint_not_flagged_twice_in_24h` (Review Focus 4);
  - `test_exempt_member_not_checked`;
  - `test_view_custom_ids_are_persistent` (Review Focus 5: the view built at startup has `timeout=None` and the three custom IDs).
- [ ] **Step 2:** run the tests. They fail.
- [ ] **Step 3:** implement the wiring, view, commands, status line and startup re-add, and keep the help in step.
- [ ] **Step 4:** run the tests. They pass. Then:
  - `python Scripts/generate_help_docs.py` validates;
  - `python Scripts/build_website_help.py` runs;
  - `uvx ruff check --select F` stays at baseline (discord_client 77, storage 12);
  - the anti-spam test files still pass.
- [ ] **Step 5:** commit `feat: alert moderators about suspicious posters (#22)`.

### Finish

The full test shards, then the council (`--council security --adversarial`, because the feature takes automatic moderation action), Snyk Code, and the PR (Release: minor, Closes #22).
