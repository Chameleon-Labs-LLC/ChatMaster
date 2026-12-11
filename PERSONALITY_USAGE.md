# Personality System Usage Guide

## Quick Start

### Viewing Available Personalities
```
/be
```
This lists the personalities this server has, numbered, with their descriptions.

### Switching Personalities
```
/be <name>
/be <number>
```
Use a name or a number from the `/be` list. `/personality select` does the same thing. Your choice persists across all future conversations on this server.

To see one personality's full details:
```
/personality show personality:<name>
```

## Available Personalities

Which personalities are available varies by server: admins can create, edit and delete them, and numbers are positions in the `/be` list, not fixed IDs. Run `/be` to see the ones this server actually has.

The setup scripts in `Scripts/` can create a starter set, for example **Default**, **Sysop**, **ChatBot 3000**, **Dial-Up Dan**, **Arcade Ace** and **Mailbox Mike**, and the **Claude** personality (`Scripts/setup_claude_personality.py`). These are examples only; none of them is guaranteed to exist on a given server.

## How It Works

1. **Personal Choice**: Your personality selection is tied to your user account
2. **Persistent**: Once set, it applies to all future conversations until changed
3. **Per-Guild**: You can have different personalities in different servers
4. **Instant**: Changes apply immediately to your next message

## Default Behavior

If you haven't selected a personality:
- Uses the guild default (if set by admins with `/personality default`)
- Otherwise falls back to the built-in default personality

## Tips

- Try different personalities for different types of conversations
- Run `/be` anytime to see the list for this server
- Personality affects the bot's tone and style; tool access can differ per personality

## For Server Admins

Server administrators can set a guild-wide default personality with `/personality default` that applies to all users who haven't made a personal choice, and create, edit or delete personalities with the other `/personality` commands.

## Technical Details

- Personalities are stored in the database, per server (plus global ones)
- System prompts define each personality's behavior
- Traits can be shared across multiple personalities
