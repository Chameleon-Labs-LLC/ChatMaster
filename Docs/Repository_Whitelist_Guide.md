# Repository Whitelist & Control Guide

**Quick reference for managing which repositories are available in ChatMaster**

> **Status (2026-12-06):** only the `/repo` commands are implemented:
> `/repo index`, `/repo list`, `/repo status`, `/repo remove`, `/repo access`
> and `/repo audit`. The config whitelist (`allowed_private_repos`,
> `private_repo_default_mode`) and the `/repo_set_mode`, `/repo_allow` and
> `/repo_deny` commands described below are **planned, not implemented**;
> Discord will not offer them. Today the indexing mode is set with
> `/repo index` (`indexing_mode:`); running it again with another
> `indexing_mode` rebuilds the index in that mode. Private repos are opened
> to users with `/repo access`.

---

## Overview

ChatMaster allows you to selectively include your private repositories for software support while protecting trade secrets. You have three levels of control:

1. **Global Whitelist** - Which repos are allowed at all (config.yaml)
2. **Indexing Mode** - What gets indexed per repo (command)
3. **Guild Override** - Which repos are available per Discord server (command)

---

## 1. Global Whitelist (config.yaml)

**Location:** `config.yaml`

**Purpose:** Master list of which private repos can be indexed

**Format:**
```yaml
llm:
  # Repository whitelist (for your private repos)
  allowed_private_repos:
    - "YourUsername/ChatMaster"
    - "YourUsername/ImageAI"
    - "YourUsername/MeshForge"
    - "YourUsername/AnotherPrivateRepo"
```

**Rules:**
- ✅ Public repos are ALWAYS allowed (no whitelist needed)
- ✅ Private repos MUST be on this list to be indexed
- ❌ Repos NOT on this list will be rejected with error
- ✅ Format: `"owner/repository"` (without github.com)

**To Add a Private Repo:**
1. Edit `config.yaml`
2. Add line under `allowed_private_repos:`
3. Restart bot (or reload config if hot-reload implemented)

---

## 2. Indexing Modes

**Purpose:** Control what gets indexed for each repository

### Available Modes

| Mode | What's Indexed | Left Out of the Index | Best For |
|------|----------------|---------------|----------|
| **`full`** | All code, docs, structure | Nothing (but trade secrets filtered) | Your own open projects |
| **`docs_only`** | README, docs folder, docstrings | Implementation code | Keep code out of the index |
| **`structure_only`** | File/folder names, function signatures | All code content | Keep code content out of the index |
| **`disabled`** | Nothing | Everything | Temporarily disable a repo |

The mode limits only what the index stores. It does not limit live reads:
anyone who can read the repository (everyone for a public one, a `full` or
`filtered` grant for a private one) can still open any file with the file
tool and search all of its code. A `filtered` grant redacts sensitive
patterns; it does not hide files.

### Commands (planned, not implemented)

**Set mode for a repository:**
```
/repo_set_mode <owner/repo> <mode>
```

**Examples:**
```
/repo_set_mode YourUsername/ChatMaster full
/repo_set_mode YourUsername/ImageAI docs_only
/repo_set_mode YourUsername/SecretProject structure_only
/repo_set_mode YourUsername/OldProject disabled
```

**Default mode:** Set in config.yaml:
```yaml
llm:
  private_repo_default_mode: 'docs_only'  # Change to 'full' or 'structure_only'
```

---

## 3. Guild (Server) Overrides

**Purpose:** Allow/deny specific repos per Discord server

### Commands (planned, not implemented)

**Allow a repo in current guild:**
```
/repo_allow <owner/repo>
```

**Deny a repo in current guild:**
```
/repo_deny <owner/repo>
```

**Examples:**

**Work Discord Server:**
```
/repo_allow YourUsername/WorkProject
/repo_deny YourUsername/PersonalProject
```

**Personal Discord Server:**
```
/repo_deny YourUsername/WorkProject
/repo_allow YourUsername/PersonalProject
```

**Notes:**
- Guild overrides only work for repos on the global whitelist
- By default, all whitelisted repos are available in all guilds
- Use overrides to restrict access per server

---

## Usage Workflow

> These scenarios include planned steps (the config whitelist,
> `/repo_set_mode`, `/repo_allow`, `/repo_deny`) that do not work yet; see the
> status note at the top.

### Scenario 1: Add a New Private Repo

**Goal:** Make your private "InternalTool" repo available for docs-only queries

1. **Edit config.yaml:**
   ```yaml
   allowed_private_repos:
     - "YourUsername/InternalTool"
   ```

2. **Restart bot** (or reload config)

3. **Index the repo in docs-only mode:**
   ```
   /repo index repo_url:YourUsername/InternalTool indexing_mode:docs_only
   ```

4. **Give access to whoever will ask about it** (an administrator runs this
   for a member, a role or a channel; until then the bot refuses queries):
   ```
   /repo access repo_url:YourUsername/InternalTool access_level:filtered user:@someone
   /repo access repo_url:YourUsername/InternalTool access_level:filtered role:@Developers
   /repo access repo_url:YourUsername/InternalTool access_level:filtered channel:#dev
   ```
   A channel grant covers everyone who can post in that channel or its
   threads, and the answers stay visible there. `@everyone` cannot be granted.
   A role or channel grant hands the decision to Discord: anyone who can
   assign that role, or change who can post in that channel, can extend the
   access. Grant a role or channel only when its managers are trusted with
   the repository.

5. **Test it** (as a user who has access):
   ```
   @bot what does YourUsername/InternalTool do?
   ```

**Result:** The bot's index holds only the README, documentation and docstrings, so answers drawn from the index cover only those. The `filtered` grant still lets the user read implementation files live: the file tool can open any file in the repository and code search covers all of it, with sensitive patterns redacted. `docs_only` limits what is indexed, not what a granted user can read.

---

### Scenario 2: Fully Open One of Your Private Projects

**Goal:** Make your "ChatMaster" repo fully searchable (it's already public-ready)

1. **Edit config.yaml:**
   ```yaml
   allowed_private_repos:
     - "YourUsername/ChatMaster"
   ```

2. **Restart bot**

3. **Index the repo in full mode (the default):**
   ```
   /repo index repo_url:YourUsername/ChatMaster indexing_mode:full
   ```

4. **Give access to whoever will ask about it** (an administrator runs this
   for a member, a role or a channel; until then the bot refuses queries):
   ```
   /repo access repo_url:YourUsername/ChatMaster access_level:full user:@someone
   ```

5. **Test it** (as a user who has access):
   ```
   @bot search for "async def" in YourUsername/ChatMaster
   ```

**Result:** Full code search for each user you granted. `access_level:full` is
unrestricted: their reads are not filtered for trade secrets. Grant
`access_level:filtered` instead to keep trade secret redaction on a user's reads.

---

### Scenario 3: Share API Structure Only

**Goal:** Index only the function signatures of "Library"

1. **Edit config.yaml:**
   ```yaml
   allowed_private_repos:
     - "YourUsername/Library"
   ```

2. **Restart bot**

3. **Index the repo in structure-only mode:**
   ```
   /repo index repo_url:YourUsername/Library indexing_mode:structure_only
   ```

4. **Give access to whoever will ask about it** (an administrator runs this
   for a member, a role or a channel; until then the bot refuses queries):
   ```
   /repo access repo_url:YourUsername/Library access_level:filtered user:@someone
   ```

5. **Test it** (as a user who has access):
   ```
   @bot list all functions in YourUsername/Library
   ```

**Result:** The bot's index holds only function names, signatures, and docstrings, so symbol listings and index-based answers show only those. The `filtered` grant still lets the user read implementation files live (file tool and code search), with sensitive patterns redacted. `structure_only` limits what is indexed, not what a granted user can read.

---

### Scenario 4: Restrict Repo to Specific Server

**Goal:** Make "WorkProject" available only in work Discord server

1. **Edit config.yaml (global whitelist):**
   ```yaml
   allowed_private_repos:
     - "YourUsername/WorkProject"
   ```

2. **In WORK Discord server:**
   ```
   /repo index YourUsername/WorkProject
   /repo_allow YourUsername/WorkProject
   ```

3. **In PERSONAL Discord server:**
   ```
   /repo_deny YourUsername/WorkProject
   ```

**Result:** WorkProject only accessible in work server.

---

## Security Notes

### Trade Secret Filtering

**Under an `access_level:filtered` grant, trade secrets are filtered in every
indexing mode (including `full`), in index results and live reads alike.** This
is not a guarantee for `access_level:full` grants: their live reads can be
unfiltered, so credentials may be visible. Filtered content hides:
- API keys, tokens, passwords
- Database connection strings
- Internal URLs and IP addresses
- Proprietary algorithm markers (configurable)

**Example:**
```python
# Original code in repo
API_KEY = "<your-api-key>"

# What LLM sees
API_KEY = "[REDACTED_API_KEY]"
```

### Blocked Queries

**Queries requesting credentials are blocked:**
- "show me the password"
- "what is the api key"
- "reveal the secret token"

**Response:**
```
❌ Query blocked: This query appears to request sensitive credentials.
Queries for passwords, API keys, and secrets are not permitted for
private repositories. Please contact an administrator if you need
this information.
```

### Audit Logging

**All repository queries are logged:**
- User who made the query
- Repository accessed
- Query text
- Results returned
- Blocked queries with reason

**View logs (admin only):**
```
/repo audit                                   # All queries
/repo audit user:@someone                     # Specific user
/repo audit repo_url:YourUsername/Repo        # Specific repo
```

---

## Quick Reference Commands

| What You Want to Do | Command |
|---------------------|---------|
| Add private repo to whitelist | Planned, not implemented |
| Index a repo | `/repo index <owner/repo> [indexing_mode]` |
| Set full / docs-only / structure-only | Choose `indexing_mode` in `/repo index`; run it again with another `indexing_mode` to rebuild the index in that mode |
| Disable repo | `/repo remove <owner/repo>` (`/repo_set_mode ... disabled` is planned) |
| Allow / block in this server | Planned, not implemented (`/repo_allow`, `/repo_deny`) |
| Give a member, role or channel access to a private repo | `/repo access <owner/repo> <level> user:… \| role:… \| channel:…` |
| List indexed repos | `/repo list` |
| Check repo status | `/repo status <owner/repo>` |
| Remove repo | `/repo remove <owner/repo>` |
| View audit logs | `/repo audit [repo_url] [user] [page]` |

---

## Configuration File Example

**Complete example config.yaml:**

```yaml
llm:
  # ... existing LLM settings ...

  # Repository support
  enable_repo_tools: true
  repo_cache_dir: ".repo_cache"

  # Private repository whitelist
  allowed_private_repos:
    - "YourUsername/ChatMaster"       # Full access (fully open)
    - "YourUsername/ImageAI"          # Docs only
    - "YourUsername/MeshForge"        # Structure only
    - "YourUsername/InternalAPI"      # Docs only
    - "YourUsername/WorkProject"      # Full (work server only)

  # Default mode for new private repos
  private_repo_default_mode: 'docs_only'

  # Trade-secret filtering is set by repo_security.enable_trade_secret_filter
  # below. It applies to `filtered` grants on private repositories. A `full`
  # grant on a `private_full` repository returns content unfiltered.

  # Log all queries
  audit_repo_queries: true

# Security settings
repo_security:
  enable_trade_secret_filter: true
  alert_admins_on_blocked_query: true
```

---

## FAQ

**Q: Do I need to whitelist public repos?**
A: No, public repos are always allowed.

**Q: Can I make ALL my private repos available?**
A: Today, yes: there is no whitelist, and a moderator can index any repo the bot's GitHub token can read. Users still need a `/repo access` grant to read a private repo. Listing repos in `allowed_private_repos:` is **planned, not implemented**; the setting has no effect yet. Consider `indexing_mode:docs_only` for private repos.

**Q: What happens if someone tries to index a repo not on the whitelist?**
A: Nothing special today: the whitelist is **planned, not implemented**, so no repository is rejected for being unlisted. When it ships, an unlisted private repo will be refused.

**Q: Can I change the indexing mode after indexing?**
A: Yes: run `/repo index` again with the new `indexing_mode`. The index is rebuilt in that mode. Without `indexing_mode`, a re-run keeps the current mode.

**Q: How do I remove a repo completely?**
A: Run `/repo remove <owner/repo>`. That is the whole procedure today: no config edit and no restart are needed.

**Q: Are trade secrets filtered even in `full` mode?**
A: For the `full` indexing mode, yes, under an `access_level:filtered` grant. Not for live reads under an `access_level:full` grant: those reads are unfiltered, so API keys, passwords, and credentials can be visible. Grant `access_level:filtered` to keep them redacted.

**Q: Can I add custom filtering patterns?**
A: Yes, in `config.yaml` under `repo_security.sensitive_patterns` (regex)

**Q: How do I see what repos are available?**
A: Run `/repo list` to see all indexed repos with their modes and stats.

---

## Support

For issues or questions:
- Check audit logs: `/repo audit`
- Check repo status: `/repo status <owner/repo>`
- Review config.yaml settings
- Check bot logs for errors

---

**Last Updated:** 2025-11-12
