# ChatMaster — keep the command help in sync

Procedure moved out of `AGENTS.md` on 2026-08-29. Four places describe every
slash command. When they disagree, the help site and the command validator
drift silently.

## Where the help is published

A deployment publishes its help docs by serving `Docs/generated/` with a web
server. **The bot itself regenerates that folder at startup** (after command sync).
`Docs/generated/` is gitignored and excluded from deploys;
`Scripts/generate_help_docs.py` is a local validation tool only (help-coverage
warnings), not a publishing step.

## When adding, renaming, or changing commands

1. **`app/discord_client.py`**: Add/update the `_add_help()` call with correct
   name, description, parameters, category, and permission flags.
2. **`app/command_validator.py`**: Add/update command in `AVAILABLE_COMMANDS`,
   `USER_COMMANDS`, and/or `MODERATOR_COMMANDS`.
3. **`Scripts/generate_help_docs.py`**: Add/update the matching `_add_help()`
   entry in `build_help_entries()` (must match discord_client.py).
4. **`app/html_guide_generator.py`**: If the command is multi-LLM or
   personality related, update the hardcoded guide (command names and
   parameters are hardcoded -- see maintenance comments at top of file).
5. Run `python Scripts/generate_help_docs.py` and verify no coverage warnings
   (validation only — its output is gitignored; the live site updates when the
   bot restarts).
   Then run `python Scripts/build_website_help.py` and commit
   `website/help-data.js` and `website/guides-data.js`: the landing site's
   Commands and Guides tabs read them, so a clone has the full help offline
   (`--check` reports whether they are stale). Run it after editing
   `Docs/Features/*.md` too.
6. If the change adds/removes a **top-level** command or command group, update
   `Docs/Discord_Command_Limits.md` (usage vs Discord's 100-command cap).
7. Update `Scripts/Admin_Moderator_Features.md` or `Scripts/User_Features.md`
   to match the command's permission level.
8. **`tests/command_coverage.json`**: list the command under `covered`, with
   the live scenario or mocked-interaction test (`tests/<file>.py::<test>`)
   that exercises it. `tests/test_command_manifest.py` fails for a command in
   neither `covered` nor `uncovered`, and for a renamed or removed one. Add to
   `uncovered` only with a reason in the PR.

`python Scripts/generate_command_manifest.py` prints the full command list as
JSON (category, tier, bridge flags, option types); `--summary` gives counts.
It is the work list for live Discord test runs.

## Valid categories (do NOT use "Admin" -- use "Administration")

AI, AI-Multi, General, Private Area, BBS, Invites, Keys, Assets, Reports,
Games, Moderation, Administration, Privacy, Repository, Search

## Security

- NEVER include API keys, secrets, config values, or internal code in
  generated docs.
- Admin commands are fine to document (they're publicly visible help text).
