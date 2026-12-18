# PETSCII emoji — design

Private tracker issue 163. Date: 2026-12-17.

## Intent

ChatMaster is a BBS-style bot, and a bot that knows the '90s (and the '80s
before them) should speak PETSCII, the Commodore 64's character set with its
block and line graphics. Leland wants the bot to:

- know which PETSCII tiles a server has as custom emoji, and use them;
- draw small pictures from them when a user asks;
- install tiles into a server when an admin asks.

Success: someone asks "draw a house in PETSCII" and gets a picture made of
real PETSCII tiles; a server admin can put the tiles they have room for into
their own server, choosing exactly which ones, and sees what will be created
before anything is.

## Goals

1. **The bot always has the full set.** The tiles are uploaded once as
   application emoji (owned by the bot's Discord app; up to 2,000; usable in
   every server; no server slots; no server permission).
2. **Admins can install tiles into their server** so members can use them
   too, choosing individual codes or ranges, because most servers do not have
   ~100 free slots (50 static emoji on an unboosted server).
3. **Preview before creating.** The install command shows what it will create
   (the tiles, their names, how many slots it uses and how many are free) and
   creates nothing until the admin presses Install.
4. **Replies and drawings use the tiles**, preferring a server's own installed
   tiles and falling back to the bot's application emoji.

## Non-goals

- Removing installed tiles (admins delete emoji in Server Settings; a remove
  command can come later).
- Animated tiles, colours other than the one palette below, or the C128/VIC-20
  character sets.
- PETSCII text (letters, digits): only the graphic characters.
- Drawing pictures larger than fit in a few messages.

## Anti-goals (a failure even if it works)

- Copying Commodore's character ROM. The tile images are our own drawings.
- Spending prompt tokens on every chat: the tile list goes into the prompt only
  when a message is about PETSCII or drawing.
- Rendering an invented tile: every tile token is resolved against emoji the
  bot can actually use, and anything unknown is dropped.
- Touching any emoji the bot did not create, in any server.
- One server's install affecting another's.

## Constraints

- Discord emoji names: letters, digits and underscores, 2–32 characters. The
  issue's `petscii-##s` becomes `petscii_xx` / `petscii_xxs` (lower-case hex).
- Emoji images: 128×128, at most 256 KiB.
- Guild emoji creation needs the **Create Expressions** permission
  (`CREATE_GUILD_EXPRESSIONS`); the bot does not have it today. The install
  command checks for it and says what to grant; the setup docs list it as
  optional.
- Free static slots per server depend on its boost tier (`guild.emoji_limit`).
- One custom emoji in a message is about 30 characters (`<:petscii_a0:id>`),
  so a 2,000-character message holds about 60 tiles.
- Emoji creation is rate-limited: uploads are paced, and partial success is
  reported.
- No new dependency: PNGs are written with `zlib` + `struct` (a minimal PNG
  encoder), not Pillow.
- `bbs_admin` has 7 of 25 subcommands; new ones go there (no new top-level
  command, so the 100-command cap is unaffected).
- Help sync: the four places in `Docs/Instructions/command-help-sync.md`.

## The character set

- **Unshifted** (upper case/graphics mode): codes `$60–$7F` and `$A0–$BF`,
  64 tiles. Names `petscii_60` … `petscii_bf`.
- **Shifted** (lower case mode): only the codes whose graphic differs from
  unshifted mode: `$7E`, `$7F`, `$A9`, `$BA` (4 tiles; the rest of `$60–$7F`
  are letters in that mode). Names end in `s`: `petscii_a9s`.
- **Aliases.** PETSCII repeats glyphs: `$C0–$DF` show what `$60–$7F` show,
  and `$E0–$FE` what `$A0–$BE` show; `$FF` is `$DE` (pi) in unshifted mode.
  An alias in a request resolves to its canonical code, and the preview says
  so ("e1 is the same tile as a1").
- 68 tiles in all (the issue estimated ~100; the earlier count wrongly included shifted-mode letters).
- The table of which code is which graphic comes from the Unicode
  Consortium's published PETSCII mapping for the Symbols for Legacy Computing
  block (U+1FB00–U+1FBFF and the box-drawing/block-element characters it
  reuses). Each entry gives the code, the mode, a short description ("upper
  left quarter block") and the 8×8 bitmap.

## Tile images

- Each tile is an 8×8 bitmap written in `app/petscii.py` as eight strings of
  `#` and `.`, drawn by us from the description, scaled ×16 to 128×128.
- Colours: the C64's default screen, light blue (`#6C5EB5`) glyph on blue
  (`#352879`), opaque, so adjacent tiles join into one picture.
- A contact sheet (a grid of the chosen tiles with their hex codes) is
  rendered the same way for the install preview.

## Commands (all Administration, admin-only, ephemeral)

### `/bbs_admin petscii_install codes:<spec> mode:<unshifted|shifted|both>`

`codes` grammar, case-insensitive, separated by commas or spaces:

- one code: `a0`, `0xA0`, `$A0`
- a range: `a0-af`, `0xa0-0xaf`, `$A0-$AF`
- a code with a trailing `s` for shifted mode: `a9s`
- `all`: the whole catalogue for the chosen `mode`

`mode` defaults to `unshifted` and applies to tokens without a trailing `s`.
`both` installs both modes for the given codes.

The reply is a **preview** with no side effects:

- the contact sheet of the tiles that would be created;
- each tile's emoji name;
- skipped codes and why: not a graphic character, an alias of a code already
  in the list, or already installed in this server;
- the slot count: "Creates 12 emoji. This server has 31 of 50 static slots
  free." When the request exceeds the free slots, it says so and Install
  creates only the first ones that fit, in code order (the preview names
  them);
- **Install** and **Cancel** buttons, usable only by the admin who asked,
  timing out after 5 minutes.

**Install** re-checks permission and free slots, creates the emoji one by one
with paced uploads and an audit-log reason ("PETSCII tiles requested by
<admin>"), and reports what was created, skipped or failed.

### `/bbs_admin petscii_list`

Which PETSCII tiles this server has installed, and that the bot's own full set
is always available to the bot.

## Application emoji (the bot's own set)

At startup, the bot fetches its application emoji and uploads any catalogue
tile that is missing (same names). Idempotent; logged; a failure leaves the
bot running and is retried at the next start. Tiles never change by name: a
fix to a tile's drawing gets a new version suffix only if ever needed (not
built now).

## Using tiles in replies

- A PETSCII section is added to the chat prompt only when the message is about
  PETSCII, Commodore graphics or drawing (keyword gate, like the BBS hint).
- The section lists the tiles by short placeholder and description, not by
  full emoji token: `{p:a0}` = "solid block". The model writes placeholders.
- After the reply, each placeholder becomes the emoji token: the server's own
  installed tile when there is one, otherwise the application emoji.
  Placeholders for codes that do not exist are removed.
- Drawings: at most 8 tiles per row; a reply's picture is split only at line
  ends, and a picture longer than 3 messages is cut with a note.

## Multi-guild isolation

Installed tiles are read from `guild.emojis` of the server the message came
from; nothing is stored in the database. The install command acts only on the
server it was run in. Application emoji are global by design.

## Approaches considered

1. **Application emoji only:** simplest, no permission, works everywhere; but
   members cannot use the tiles.
2. **Server install only:** members can use them; but needs the permission and
   slots on every server, and the bot has nothing to draw with until an admin
   installs.
3. **Both (chosen by Leland):** the bot always has the full set; admins add
   what they have room for, chosen by code or range, with a preview first.

## Decided by Leland

- Both application emoji and server install.
- Install takes individual codes or ranges of hex values, with or without
  `0x`.
- Show what will be created before it is approved.
- Emoji creation is included (permission accepted as needed).

## My calls (Leland can override)

- Names `petscii_xx` / `petscii_xxs`, lower-case hex.
- Our own 8×8 drawings, C64 blue palette, opaque.
- `$` prefix also accepted; `all` keyword; `mode` option with `both`.
- Over-limit requests install the first tiles that fit, in code order.
- Startup sync for application emoji.
- Placeholders `{p:xx}` in model output.
- No remove command now.
- Installed tiles are recognised by name (`petscii_xx[s]`); nothing records
  which emoji the bot created, and the bot never edits or deletes any emoji.
- A long install that outlasts the 15-minute interaction window posts its
  final report as a message in the channel instead of an edit.
- Placeholders are replaced in the reply text after the model answers and
  before it is split into messages, on the same path as the other
  response-action processing.

## Left to the builder

- The exact catalogue table (code, mode, description, bitmap).
- The keyword list for the prompt gate.
- Pacing interval for uploads.
- Tests: spec parsing (every form, ranges, aliases, junk), PNG output (valid
  PNG, 128×128, size limit), catalogue integrity (every entry 8×8, names valid,
  no duplicate names), placeholder resolution (guild first, app fallback,
  unknown dropped), preview text (slots, skips), install with a mocked guild
  (permission missing, partial failure, slot limit), the startup sync with a
  mocked client.
