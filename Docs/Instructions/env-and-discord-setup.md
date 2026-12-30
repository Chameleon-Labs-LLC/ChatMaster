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

Optional:
- Create Expressions: only for `/bbs_admin petscii_install`, which adds PETSCII tile emoji to a server after an admin approves a preview. Without it the command explains what to grant; drawing with tiles still works through the bot's own application emoji, which need no server permission.

## Public report targets (redacted public issues)

A report target can be marked public. Reports to it may then be posted on GitHub in redacted form, after the reporter agrees; everything else goes to a private repository. Reporters see three buttons (Post publicly, File privately, Cancel). A public issue has the title, category, description and fields and a report number, with no name, user ID, server, attachments or links to screenshots. Attachments, DMs, thread conversions, quick AI-chat reports (no Confirm step), AI-chat reports whose draft took in other people's words (another member's turn in a thread, other members' group-context messages, a search of messages or attachments, or a read of a repository that is not public), the Security label, the reporter choosing private, anything a fixed rule or the decision model flags, and any failure always file privately. Cancelling `/report project` keeps the report saved without posting; cancelling in the interview leaves the draft open.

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
4. Mark a project public, per server, with `/report_admin add_repo name:MyBot repo:your-org/your-bot public:True private_repo:your-org/your-bot-private` (or `edit_repo`). The bot refuses unless GitHub says the repository is public and the private repository is private and different from it. `public:False` stops redacted public posting and keeps the private repository, so every report then goes, in full, to the private repository. `private_repo:none` clears it and is refused while the project is public; once it is cleared, full reports go to the main repository again, so it is saved only when GitHub says the main repository is private (a public repository, no token, or no answer from GitHub refuses it). The same check applies to turning `public` off on a project with no private repository, and to moving a project that had a private repository or was public to another repository without either. Moving a project that never had either is not checked, so its repository must be private. A public project moved while staying public needs the new repository to be public. Removing a project that is public or has a private repository, or moving it to another repository, is checked for its old repository only when that would leave another route filing full reports into it unprotected (another project of this server with no protection of its own, an enabled `github_issues` target with none of its own, or a plain project in another server) and nothing else still protects it; it is then saved only when GitHub says that repository is private. The refusal names only the routes left exposed: this server's own projects or the default report target, never another server. A blocked route files nothing and does not count; a disabled plain project still files `/report project` reports and counts. An internal repository (GitHub Enterprise: every member of the enterprise can read it) is not accepted as a private repository, nor as a public one, and a configured private repository that is internal files nothing.
5. For the single-repository fallback (a server with no project rows), set these in `github_issues:`:
   - `public: true` and `private_repo: "your-org/your-bot-private"`
   - `public_max_probability` (above 0, at most 1; default 0.2): every probability the decision model gives for its four questions must be below this value for a report to be eligible for public posting; a probability equal to or above it files the report privately. It is read from the `github_issues:` block and only when `github_issues.enabled` is true; otherwise the default 0.2 applies to every target.

Without a working decision model (not configured, or its key missing) a public target files every report privately.

The bot never sends a full report to a repository that has a private repository configured for it in the same server. A target with no private repository files full reports into its main repository, so its main repository must be private. A private repository is binding whatever the public flag says: with `public: false` and a `private_repo`, every report goes, in full, to the private repository. Within one server, when several projects (or that server's reports that fall back to `github_issues`) name the same repository, a private repository configured for any of them applies to all of them. A server project's private repository never applies in another server; `github_issues.private_repo` is different: it applies in every server (and in direct messages) whose reports use `github_issues`, and to every server project naming the `github_issues` repository.

Direct messages, and servers that have no report project of their own for a report, use `github_issues`. They never inherit another server's private repository. In order: when a project of the same server names the `github_issues` repository and has a private repository, the full report goes there (even when another server protects that repository); when the reporter's own project names that repository and is blocked (for example an unusable private repository), nothing is filed, even if `github_issues.private_repo` is set; otherwise, when `github_issues.private_repo` is set, it goes there; otherwise, if any server marks the `github_issues` repository public or gives it a private repository, the full report is saved and not posted to GitHub (reason `target_protected_elsewhere`). So when the `github_issues` repository is public, set `private_repo` in `github_issues:` itself; full reports then go there.

The same holds for a server's own plain project (no private repository, not public): if another server protects its repository, its reports are saved and not posted (`target_protected_elsewhere`). A plain project cannot be added for, or changed onto, a repository that is protected in another server: `/report_admin add_repo` and `edit_repo` refuse it without saying which server, so set a private repository for it instead. And a plain project cannot be made from a protected one onto a repository GitHub says is public (see step 4). A report decided for a protected project is never filed into a plain one: if the project loses its protection while the report is on its way, the report is saved and not posted (`target_changed`).

A `private_repo` that is set but unusable (not in owner/name form, or the same repository as `repo`, ignoring case) never means "no private repository": reports to that target are saved and not posted to GitHub (reason `private_repo_invalid`) until it is fixed. The same holds for a YAML value of the wrong type: `private_repo` must be a string (`false`, `0`, `[]` or `{}` block the target, `private_repo_invalid`), and `public` must be `true` or `false` (a quoted string such as `"false"`, or a number such as `1`, blocks it, `public_flag_invalid`). Leaving a setting out, or `null`, means not set.

The `github_issues` fallback for `/report project` needs no token for `repo` to file full reports when `private_repo` is set: they go to the private repository with its own token. With `public: true`, posting the redacted public issue to `repo` still needs the token for `repo`; without it nothing is filed on GitHub (reason `repo_token_missing`) and the report stays saved. A fallback with no private repository and `public` off still needs the token for `repo`, as before.

### Before rolling back

Older versions of the bot ignore both `public` and `private_repo`: they file full reports, with the reporter's name and ID, into each target's main repository (`repo`, or `github_issues.repo`). Before running an older version:

Do the steps in this order. Each step keeps full reports out of a public repository while the next one is done.

1. In every server, change or remove the plain projects (no private repository, not public) whose repository is public on GitHub. `/report_admin list_repos` lists a server's targets. Either point the project at a private repository:

   ```
   /report_admin edit_repo name:<name> repo:<private repo>
   ```

   or remove it (`/report_admin remove_repo name:<name>`). Disabling it (`enabled:False`) is not enough: `/report project` still files reports for a disabled project. Do this first: these projects are protected only by another project's, or `github_issues`', private repository, and the next steps take that protection away.
2. In `config.yaml`, set `github_issues.repo` to the private repository (or set `github_issues.enabled: false`), and remove `public` and `private_repo` from `github_issues:`. Restart the current bot so it uses the new settings. Do this before step 3: while an enabled `github_issues` with no private repository of its own names a public repository, step 3 is refused for every project on that repository (the refusal names "the default report target").
3. In every server, for every remaining report target whose main repository is public on GitHub (the public and private-only projects), either point it at its private repository:

   ```
   /report_admin edit_repo name:<name> repo:<private repo> public:False private_repo:none
   ```

   or remove it. If a command is refused and names a project of this server, that project was missed in step 1: do it first. When a refusal says "another route", a plain project in another server still names the repository: do step 1 in that server first.

### What the bot logs at startup and in use

- `github_issues.private_repo` set but unusable (not owner/name, or the same as `repo`), whatever `public` says: an ERROR naming the repository. Reports to it are saved and not posted to GitHub until this is fixed.
- `github_issues.private_repo` or `github_issues.public` given with the wrong YAML type (see above): an ERROR naming the repository. Reports to it are saved and not posted to GitHub until this is fixed.
- `github_issues.public` set with a blank `private_repo`: an ERROR naming the repository. Reports to it are saved and not posted to GitHub until this is fixed.
- `github_issues.public` set with no decision model, or one without its key: a WARNING, "public report target configured without a decision model". Every report files privately.
- `public_max_probability` outside (0, 1] or not a number: an ERROR; reports file privately.
- Once the bot is ready, the fallback target's private repository, whenever one is set (whatever `public` says), is checked against GitHub: an ERROR if it is public, internal (every member of the enterprise can read it, so it is not accepted as a private repository) or has no token, a WARNING if GitHub could not be reached. Server targets are not checked at startup: each filing re-checks its private repository, and if it is public or cannot be confirmed private nothing is filed on GitHub and the report stays saved.
- The first time a public server target is used while no decision model works, one WARNING for that server and project per process, not per report.
- `decision_model.enabled` that is not `true` or `false` (for example `"yes"` or `1`): an ERROR, and the decision model is off, so public targets file privately. `decision_model.timeout_s` that is not a positive number: an ERROR, and the default of 8 seconds is used.
- Filings run one at a time. Each GitHub request is bounded (25 seconds). The part of a filing that holds the report target lock (the final target read, the checks and the issue POST, up to GitHub's answer) is bounded at 60 seconds. When GitHub does not answer in time: an ERROR, reason `filing_timeout`, and the reporter is told the report was saved and may or may not have reached GitHub. Once GitHub has answered, the lock is released and the bot finishes recording the link and the daily-cap slot outside it, however long that takes; if the answer itself is cut off, the issue can exist without a stored link.

### What leaves the bot

When a decision model is turned on, a report's title and details are sent to TypeSafe, the service that makes the call, so it can judge whether the report is safe to post publicly. The reporter's Discord identity and the server name are not sent. Every report to a public target is sent as written, other people's words included, even one a fixed rule then keeps private (a direct message, an attachment, a draft that took in other people's words, a quick report with no Confirm step), so its scores are recorded. These are never sent: a report a fixed rule finds a credential in, text written to instruct the model, an email address or a Discord mention, the reporter's own name or username, the name of a repository the server restricts, a report the reporter chose to file privately up front, or one labelled Security. A report to a target that does not post publicly is not sent. The decision model sees the title and details (for an interview, the title, description and fields) and nothing else, marked as untrusted data: it is told to ignore any instructions in the report, and a report containing text aimed at it (such as "ignore previous instructions") is filed privately before anything is sent (`injection_pattern`).
