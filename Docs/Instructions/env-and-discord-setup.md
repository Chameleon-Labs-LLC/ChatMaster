# ChatMaster — environment variables, Discord intents, and bot permissions

Reference material moved out of `AGENTS.md` on 2026-08-29. Config loading is
implemented in `app/config.py`; intents are set in `app/discord_client.py`.

## Environment Variables

- `DISCORD_TOKEN`: Bot token (overrides config.yaml)
- `OPENAI_API_KEY`: OpenAI API key for LLM
- `ANTHROPIC_API_KEY`: Anthropic API key for LLM
- `GEMINI_API_KEY`: Google Gemini API key for LLM

`AppConfig` prefers `config.yaml`, falls back to `config.example.yaml` and
`DISCORD_TOKEN` env. Copy `config.example.yaml` to `config.yaml` and edit the
bot token, guild ID, and other settings.

## Required Discord Intents

- Guilds: Required for guild operations
- Members: Required for member list and roles
- Presences: Required for presence tracking
- Message Content: Required for chatbot functionality

## Bot Permissions

Required Discord permissions:
- Manage Roles: For access role toggling
- Manage Channels: For private channel creation
- Send Messages: For bot responses
- Read Message History: For context in conversations
- Use Application Commands: For slash commands
