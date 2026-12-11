# Discord Command Limits — Tracking

Tracks ChatMaster's slash-command usage against Discord's hard API limits, so we
know how much headroom remains before a new command won't register.

**Last audited:** 2026-08-04

## Current usage

| Discord limit | Cap | ChatMaster | Headroom |
|---|---|---|---|
| Top-level commands per scope (global or per-guild) | 100 | **71** | 29 |
| Subcommands per group | 25 | 12 (largest: `/alert_api`) | ≥13 in every group |

The 71 top-level slots break down as:

- **49** standalone commands registered via `self.tree.command(...)` in
  `app/discord_client.py`
- **22** command groups (`app_commands.Group`), each counting as **one**
  top-level command no matter how many subcommands it contains

That's how 189 total commands (per `app/command_validator.py`'s
`AVAILABLE_COMMANDS`) fit in 71 slots.

### Subcommands per group (2026-08-04)

| Group | Subcommands | | Group | Subcommands |
|---|---|---|---|---|
| `alert_api` | 12 | | `repo` | 6 |
| `report` | 11 | | `role` | 5 |
| `bbs` | 11 | | `reports` | 5 |
| `poll` | 9 | | `private` | 4 |
| `llm` | 9 | | `privacy` | 4 |
| `multi_llm` | 8 | | `news` | 4 |
| `channel` | 8 | | `key` | 4 |
| `report_admin` | 8 | | `semantic` | 3 |
| `personality` | 7 | | `memory` | 3 |
| `bbs_admin` | 7 | | `antispam` | 3 |
| | | | `alert_api_admin` | 3 |
| | | | `data_admin` | 2 |

(Group variable names in code are `<name>_group` and match the slash-command
names exactly, e.g. `alert_api_group` → `/alert_api`.)

## The limits that matter

Discord's application-command limits (per application):

- **100 top-level commands per scope** — global and each guild get their own
  100. A group with subcommands counts as 1.
- **25 subcommands or subcommand-groups per command**, and 25 subcommands per
  subcommand-group (so a single top-level command can hold up to 25×25 = 625).
- **25 options per command**, 25 choices per option.
- 4000-character total limit across a command's names/descriptions/options.

## How to re-audit

Run from the repo root:

```bash
# Standalone top-level commands
grep -c 'self\.tree\.command(' app/discord_client.py

# Command groups (each = 1 top-level slot)
grep -c 'app_commands\.Group(' app/discord_client.py

# Subcommands per group, sorted largest first
for g in $(grep -oP '\w+_group(?= = app_commands\.Group\()' app/discord_client.py); do
  echo "$(grep -c "@${g}\.command(" app/discord_client.py) $g"
done | sort -rn
```

Top-level total = standalone + groups. Note: the `tree.add_command(cmd)` loop
in `on_ready`'s sort step re-adds existing commands and does **not** add new
ones, so don't count it.

## When we approach the cap

If top-level usage nears 100, the standard escape hatch is converting
standalone commands into subcommands of existing or new groups — a group costs
one slot and buys up to 25 commands (625 with subgroups). Candidates: any
cluster of related standalone commands (e.g. asset, restart/fast/shutdown-style
admin commands).

## Maintenance

Update this file (usage table + "Last audited" date) when:

- Adding a new top-level command or command group
- A group grows past ~20 subcommands (approaching the 25 cap)
- Discord changes its published limits
