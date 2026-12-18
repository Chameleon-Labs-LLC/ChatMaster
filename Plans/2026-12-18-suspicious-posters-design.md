# Suspicious posters (#22): design

Date: 2026-12-18. Status: draft, waiting for approval.

## Intent

Some people join a server and post "looking for developers" or "looking
for a partner in the US". They repeat the post across channels and over
days, and they never answer anyone who asks for details. Moderators
should hear about it early. If a server opts in, the bot should also act
on its own after a set number of offenses.

## Decisions taken

- **Moderators only.** The flagged user is never told. The bot posts no
  public reply and sends no DM. Discord allows private ("ephemeral")
  messages only as replies to a command the user ran, so a quiet warning
  to the poster isn't possible anyway.
- **Automatic action after N offenses, off by default.** A moderator
  turns it on per server and picks one of two actions:
  - `timeout`: the temporary one. Discord mutes the member for a set
    time (default 24 hours, at most 28 days), and the mute ends on its
    own.
  - `kick`: removes the member from the server, but they can rejoin with
    an invite. It is not a ban.

  Bans stay a moderator's decision, as they do in the current anti-spam
  flow.

## Approaches considered

1. **Heuristic gate, then the decision model (Jev). Picked.** A cheap
   local check runs on every message. Only a message that passes it costs
   a model call.
   - The check looks for solicitation wording ("looking for", "hiring",
     "partner", "DM me", and similar). It also catches a member re-posting
     text close to something they posted more than an hour earlier.
   - Jev then answers four yes/no questions, each with a probability:
     - Is this a solicitation?
     - Does the offer read like a scam?
     - Does the poster avoid engagement?
     - Does the text read bot-like?

   This is the "decision model" the issue asks for, and it is already
   wired in for reports.
2. **Heuristics only.** Free, but phrases like "partner in the US" carry
   their meaning in context, so it would either miss scams or flag honest
   job posts.
3. **Ask the chat LLM about every message.** Most accurate, but it costs
   money on every message, and the chat LLM is the wrong tool for a
   yes/no score.

## How it works

- **Per member and per server:** the bot keeps the last 7 days of
  activity as message IDs, channels, fingerprints, and timestamps. It
  also counts replies the member received and replies the member wrote,
  which is the engagement signal.
- **A flag** happens when Jev's solicitation score is at least 0.6 and at
  least one of the scam, avoids-engagement, or bot-like scores is at least
  0.7. Each flag is one offense. The bot alerts the anti-spam
  alert channel (`/antispam channel`) with links to the posts, the reasons
  Jev gave, and the offense count. The alert has three buttons:
  **Dismiss** (not an offense; the count goes back down), **Timeout**,
  and **Kick**.
- **The same post** isn't flagged twice within 24 hours.
- **Nobody is checked** if Jev is off or unconfigured, so nothing is
  flagged on a guess.
- **Exemptions match anti-spam:** moderators, admins, trusted bots, and
  the bot itself.

## Settings

These are subcommands of the existing `/antispam` group, so the
top-level command count stays the same. Moderators only.

- `/antispam suspicious state:on|off`: off by default.
- `/antispam suspicious_action action:none|timeout|kick offenses:N duration_hours:H`:
  - `offenses` defaults to 3;
  - `duration_hours` applies to a timeout only (default 24, maximum 672).
- `/antispam status` shows these settings, and also says when the bot
  lacks Moderate Members or Kick Members.

## Data

A new table, `suspicious_offenses`. Each row holds:

- `guild_id`, `user_id`, `created_at`;
- `score` and the reasons;
- message jump links;
- `status`, which is `open`, `dismissed`, or `actioned`.

Every query is keyed by `guild_id`. The offense count is the number of
non-dismissed rows from the last 30 days. The table stores no message
text beyond the 80-character snippet the anti-spam incidents already keep.

## Non-goals

- No bans.
- No public replies.
- No DMs to the poster.
- No checks across servers.

## Left to the builder

- The exact solicitation word list.
- How Jev's four answers combine into one score. The proposal is: a
  solicitation probability of at least 0.6, AND at least one of scam,
  avoids-engagement, or bot-like at 0.7 or above.
