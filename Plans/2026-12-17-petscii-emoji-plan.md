# PETSCII Emoji Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** ChatMaster owns the PETSCII graphic tiles as application emoji, admins install chosen tiles into their server after a preview, and the bot draws with them in replies.

**Architecture:** A pure module `app/petscii.py` holds the catalogue, the code-spec parser, the PNG encoder and the placeholder logic (no Discord calls, fully unit-tested). `app/discord_client.py` wires it in at four points: startup sync (`on_ready`), the prompt hint (next to `_bbs_hint`), reply expansion (after `_apply_response_action`), and two `bbs_admin` subcommands with a preview view.

**Tech Stack:** Python 3.12, discord.py ≥2.7.1 (`fetch_application_emojis`, `create_application_emoji`, `Guild.create_custom_emoji`), stdlib `zlib`/`struct` for PNGs.

**Spec:** `Plans/2026-12-17-petscii-emoji-design.md`

## Global Constraints

- Emoji names `petscii_xx` (unshifted) and `petscii_xxs` (shifted), lower-case hex; Discord allows `[A-Za-z0-9_]{2,32}`.
- Images 128×128 PNG, ≤ 256 KiB; 8×8 bitmap scaled ×16; glyph `#6C5EB5` on `#352879`, opaque.
- Unshifted catalogue: `$60–$7F`, `$A0–$BF` (64 tiles). Shifted: only codes whose glyph differs in shifted mode: `$7E`, `$7F`, `$A9`, `$BA` (4 tiles); shifted `$61–$7A` are letters, not graphics. Aliases: `$C0–$DF`→`$60–$7F`, `$E0–$FE`→`$A0–$BE`, `$FF`→`$7E` (pi).
- No new dependency. No DB table. Never edit or delete an emoji.
- Admin-only commands, ephemeral; help category "Administration"; four-place help sync.
- Picture rows ≤ 8 tiles; picture split only at line ends; at most 3 messages.

## Review Focus

1. `codes` with junk, empty, reversed ranges (`af-a0`), huge ranges (`00-ff`), duplicates and mixed prefixes → parser reports skips, never raises.
2. Install pressed after slots filled up or permission removed since the preview → re-check, report, create nothing extra.
3. A server already has an emoji named `petscii_a0` that the bot did not make → counted as installed, never touched.
4. Model emits `{p:zz}`, `{p:a0s}` for a non-shifted-only code, or a raw `<:petscii_a0:123>` with a made-up id → unknown placeholders dropped, raw tokens with unknown ids stripped.
5. Bot lacks application-emoji ability (startup fetch fails) → bot keeps running, drawing falls back to guild tiles or plain text.

---

### Task 1: Catalogue, parser, PNG encoder (`app/petscii.py`)

**Files:** Create `app/petscii.py`, `tests/test_petscii.py`.

**Interfaces (produces):**
- `@dataclass(frozen=True) class Tile: code: int; shifted: bool; description: str; bitmap: tuple[str, ...]` with property `name -> str` (`petscii_a0` / `petscii_a9s`) and `placeholder -> str` (`{p:a0}` / `{p:a9s}`).
- `CATALOGUE: dict[str, Tile]` keyed by name.
- `canonical(code: int, shifted: bool) -> tuple[int, bool] | None` (alias resolution; None when not a graphic).
- `@dataclass class SpecResult: tiles: list[Tile]; skipped: list[tuple[str, str]]` (token, reason).
- `parse_codes(spec: str, mode: str = "unshifted") -> SpecResult` — mode in `unshifted|shifted|both`.
- `tile_png(tile: Tile) -> bytes`; `contact_sheet_png(tiles: list[Tile], per_row: int = 8) -> bytes` (each cell 64×64 with no text; codes listed in the message text).

- [ ] **Step 1:** Check the PETSCII tables (codes `$60–$7F`, `$A0–$BF`, `$C0–$DF` in both modes, with their Unicode equivalents) from the Wikipedia "PETSCII" article through the web-fetch agent; fill `CATALOGUE` with our own 8×8 drawings of each glyph from its description. Blank `$A0` is included as "blank (shifted space)".
- [ ] **Step 2: Failing tests** `tests/test_petscii.py`:
  - `test_catalogue_integrity`: every bitmap is 8 strings of 8 chars from `#.`; names match `^petscii_[0-9a-f]{2}s?$`; no duplicate names; 64 unshifted tiles; shifted tiles are exactly `7e`, `7f`, `a9`, `ba`.
  - `test_parse_forms`: `"a0"`, `"0xA0"`, `"$a0"` → `[petscii_a0]`; `"a0-a3"` and `"0xa0-0xa3"` → 4 tiles; `"a9s"` → `[petscii_a9s]`; `"all"` with `mode="unshifted"` → 64.
  - `test_parse_aliases_and_skips`: `"e1"` → `petscii_a1` plus a skip note `("e1", "same tile as a1")` when `a1` also requested; `"41"` skipped `"not a graphic character"`; `"zz"` skipped `"not a hex code"`; `"af-a0"` reads as `a0-af`; duplicates appear once; result is in code order.
  - `test_parse_both_modes`: `"a9"` with `mode="both"` → `petscii_a9` and `petscii_a9s`; a code with no shifted variant gives only the unshifted tile, no error.
  - `test_png_valid`: `tile_png` starts with the PNG signature, IHDR says 128×128, `len < 256*1024`; decoding the IDAT with `zlib` gives the two colours only.
  - `test_contact_sheet_size`: 10 tiles, `per_row=8` → 512×128.
- [ ] **Step 3:** Implement; PNG writer = signature + IHDR (8-bit RGB, no interlace) + one zlib IDAT of filter-0 scanlines + IEND, CRCs via `zlib.crc32`.
- [ ] **Step 4:** Run `pytest tests/test_petscii.py -q` → all pass.
- [ ] **Step 5:** Commit `feat: PETSCII tile catalogue, code parser and PNG encoder`.

### Task 2: Placeholders, prompt hint and reply expansion

**Files:** Modify `app/petscii.py`, `app/discord_client.py` (hint next to `_bbs_hint` at the `extras` block ~24564; expansion right after `_apply_response_action` returns ~25832); Test `tests/test_petscii.py`.

**Interfaces:**
- Consumes `Tile`, `CATALOGUE`.
- Produces `wants_petscii(text: str) -> bool`; `petscii_prompt() -> str`; `installed_tiles(emojis) -> dict[str, object]` (name → emoji, from any iterable of objects with `.name`/`.id`/`.animated`); `expand_placeholders(text: str, guild_tiles: dict, app_tiles: dict) -> str`; `split_picture(text: str, limit: int = 2000, max_messages: int = 3) -> list[str]`.
- Bot attribute `self._petscii_app_tiles: dict[str, object]` (filled by Task 3; empty dict by default).

- [ ] **Step 1: Failing tests:**
  - `test_wants_petscii`: true for "draw a house in petscii", "commodore 64 graphics", "c64 art", "ascii art of a cat"; false for "what's the weather".
  - `test_prompt_lists_placeholders_not_ids`: `"{p:a0}"` in prompt, no `"<:"`, mentions the 8-per-row limit.
  - `test_expand_prefers_guild_then_app`: guild `petscii_a0` id 1, app `petscii_a0` id 2 and `petscii_a1` id 3 → `"{p:a0}{p:a1}"` → `"<:petscii_a0:1><:petscii_a1:3>"`.
  - `test_expand_drops_unknown`: `"{p:zz}x{p:a9s}"` with no tiles → `"x"`; raw `"<:petscii_a0:999>"` whose id is in neither map → removed; a non-PETSCII custom emoji token is left alone.
  - `test_rows_capped`: a row of 10 placeholders keeps the first 8.
  - `test_split_picture`: 120 tile tokens in 15 rows split only at `\n`, ≤ 2000 chars each, ≤ 3 messages, the last ends with `"(picture cut short)"` when cut.
- [ ] **Step 2:** Implement in `app/petscii.py`; in `discord_client.py` append `petscii_prompt()` to `extras` when `wants_petscii(content)`; after the response-action step, `reply = expand_placeholders(reply, installed_tiles(message.guild.emojis if message.guild else []), self._petscii_app_tiles)`; where the reply is chunked, use `split_picture` when the reply contains `<:petscii_`.
- [ ] **Step 3:** Run `pytest tests/test_petscii.py -q` → pass; `ruff check --select F` on touched files shows no new findings.
- [ ] **Step 4:** Commit `feat: draw with PETSCII tiles in replies`.

### Task 3: Application emoji sync at startup

**Files:** Modify `app/petscii.py` (`async def sync_app_emoji(client) -> dict[str, object]`), `app/discord_client.py` (`on_ready`, guarded to run once per process, as a background task); Test `tests/test_petscii.py`.

- [ ] **Step 1: Failing tests** (mocked client with `fetch_application_emojis` / `create_application_emoji` AsyncMocks):
  - `test_sync_creates_only_missing`: existing `petscii_a0` → creates all other catalogue names once each, returns a map of all names.
  - `test_sync_failure_is_logged_not_raised`: fetch raises → returns `{}`, logs an ERROR.
  - `test_sync_create_failure_continues`: one create raises → others still created; result lacks that name.
- [ ] **Step 2:** Implement with a 1-second pause between creates; set `self._petscii_app_tiles` from the result.
- [ ] **Step 3:** Run tests → pass. Commit `feat: upload the PETSCII set as application emoji at startup`.

### Task 4: `/bbs_admin petscii_install` and `petscii_list`, help and docs

**Files:** Modify `app/discord_client.py` (two subcommands after `recurring_delete` ~10314; a `_PetsciiInstallView(discord.ui.View)` near the other views), `app/petscii.py` (`plan_install(...)`, `preview_text(...)`), `app/command_validator.py` (both lists), `Scripts/generate_help_docs.py`, `_add_help` entries, `Scripts/Admin_Moderator_Features.md`, `Docs/Instructions/env-and-discord-setup.md` (optional Create Expressions permission), `Docs/ChatMaster_Features.md`; Test `tests/test_petscii.py`.

**Interfaces:**
- `@dataclass class InstallPlan: create: list[Tile]; over_limit: list[Tile]; skipped: list[tuple[str, str]]; free_slots: int; limit: int`.
- `plan_install(spec: SpecResult, installed_names: set[str], emoji_limit: int, static_in_use: int) -> InstallPlan` (already-installed → skip `"already installed"`; creates the first `free_slots` in code order).
- `preview_text(plan: InstallPlan) -> str` — e.g. `"Creates 12 emoji. This server has 31 of 50 static slots free."`, lists names, skips with reasons, and the over-limit note naming the tiles left out.

- [ ] **Step 1: Failing tests:**
  - `test_plan_install_slots`: 12 tiles, 31 free → 12 create; 40 tiles, 31 free → 31 create, 9 over limit, preview names both counts.
  - `test_plan_install_skips_installed`: `petscii_a0` in `installed_names` → skipped `"already installed"`.
  - `test_install_view_creates_after_recheck` (mocked guild, `create_custom_emoji` AsyncMock): pressing Install when the bot now lacks `create_expressions` → nothing created, message names the permission; with permission → creates each tile with `reason` containing the admin's name; one failure → reported, others created; when free slots dropped since the preview → creates only what fits.
  - `test_install_view_only_requester`: another user's press is refused.
  - `test_help_sync`: `python Scripts/generate_help_docs.py` passes (run as a step, not a pytest).
- [ ] **Step 2:** Implement. The command: refuse non-admins (`interaction.user.guild_permissions.administrator` or `self._is_admin_user_real(interaction.user)`) and DMs; send preview ephemeral with `discord.File(contact_sheet_png(...), "petscii.png")` and the view (timeout 300 s). Install: `interaction.response.defer(ephemeral=True)`, re-check, create with 1 s pacing, edit the original response with the report; on `discord.NotFound`/expired token post the report in the channel. `petscii_list`: installed names in code order + note that the bot always has its own set.
- [ ] **Step 3:** Run `pytest tests/test_petscii.py -q`, `python Scripts/generate_help_docs.py`, `python Scripts/build_website_help.py` → pass / regenerated.
- [ ] **Step 4:** Commit `feat: /bbs_admin petscii_install with preview, and petscii_list`.

### Finish

- [ ] Full report suites plus `tests/test_petscii.py`; council; PR (draft → ready); `cl-pr-reviewer`; land; deploy; production check: ask the bot to "draw a small house in PETSCII" through the bridge and confirm tile tokens render; confirm the application emoji exist (startup log line with the count).
