# ChatMaster — environment variables, Discord intents, and bot permissions

Reference material moved out of `AGENTS.md` on 2026-08-29. Config loading is
implemented in `app/config.py`; intents are set in `app/discord_client.py`.

## Environment Variables

- `DISCORD_TOKEN`: Bot token (overrides config.yaml)
- `OPENAI_API_KEY`: OpenAI API key for LLM
- `ANTHROPIC_API_KEY`: Anthropic API key for LLM
- `GEMINI_API_KEY`: Google Gemini API key for LLM
- `TYPESAFE_API_KEY`: key for the report decision model (read from the environment only, never from `config.yaml`)
- `GITHUB_TOKEN_CL`, `GITHUB_TOKEN_PE`, `GITHUB_TOKEN`: GitHub tokens for `/report`; organization repositories use `GITHUB_TOKEN_CL`, personal ones `GITHUB_TOKEN_PE`, and `GITHUB_TOKEN` is the fallback for either. A public report target needs a token that can reach both its repositories.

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

## Public report targets (redacted public issues)

A report target can be marked public. Reports to it may then be posted on GitHub in redacted form, after the reporter agrees; everything else goes to a private repository. Reporters see three buttons (Post publicly, File privately, Cancel). A public issue has the title, category, description and fields and a report number, with no name, user ID, server, attachments or links to screenshots. Attachments, DMs, thread conversions, AI-chat-created reports, the Security label, the reporter choosing private, anything a fixed rule or the decision model flags, and any failure always file privately. Cancelling `/report project` keeps the report saved without posting; cancelling in the interview leaves the draft open.

### Setup

1. Create a private repository for the full reports, and give the bot's GitHub token(s) access to it as well as to the public one.
2. Add the decision model to `config.yaml` (see `config.example.yaml`) and set `TYPESAFE_API_KEY` in the bot's environment:

   ```yaml
   decision_model:
     enabled: true
     provider: jev
     model: jev-latest
     timeout_s: 8
   ```

3. Run `python Scripts/check_decision_model.py` once after setting the key. It sends one harmless request and prints the answers; run it before relying on public posting.
4. Mark a project public, per server, with `/report_admin add_repo name:MyBot repo:your-org/your-bot public:True private_repo:your-org/your-bot-private` (or `edit_repo`). The bot refuses unless GitHub says the repository is public and the private repository is private and different from it. `public:False` turns it off and keeps the private repository; `private_repo:none` clears it and is refused while the project is public.
5. For the single-repository fallback (a server with no project rows), set these in `github_issues:`:
   - `public: true` and `private_repo: "your-org/your-bot-private"`
   - `public_max_probability` (above 0, at most 1; default 0.2): every probability the decision model gives for its four questions must be below this value for a report to be eligible for public posting; a probability equal to or above it files the report privately. It is read from the `github_issues:` block and only when `github_issues.enabled` is true; otherwise the default 0.2 applies to every target.

Without a working decision model (not configured, or its key missing) a public target files every report privately.

### Before rolling back

Older versions of the bot ignore the public flag and would file full reports, with the reporter's name and ID, into the main repository. Before running an older version, set `public:False` on every report target with `/report_admin edit_repo`, and remove `public: true` from `github_issues:`.

### What the bot logs at startup and in use

- `github_issues.public` set without a usable `private_repo` (blank, or the same as `repo`): an ERROR naming the repository. Reports to it are saved and not posted to GitHub until this is fixed.
- `github_issues.public` set with no decision model, or one without its key: a WARNING, "public report target configured without a decision model". Every report files privately.
- `public_max_probability` outside (0, 1] or not a number: an ERROR; reports file privately.
- Once the bot is ready, the fallback target's private repository is checked against GitHub: an ERROR if it is public (or has no token), a WARNING if GitHub could not be reached. Server targets are not checked at startup: each filing re-checks its private repository, and if it is public or cannot be confirmed private nothing is filed on GitHub and the report stays saved.
- The first time a public server target is used while no decision model works, one WARNING for that server and project per process, not per report.

### What leaves the bot

When a decision model is turned on, a report's title and details are sent to TypeSafe, the service that makes the call, so it can judge whether the report is safe to post publicly. The reporter's Discord identity and the server name are not sent. Nothing is sent for a report that a fixed rule has already made private. The decision model sees the title and details (for an interview, the title, description and fields) and nothing else.
