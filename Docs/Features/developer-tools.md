# Developer Tools

## Overview

ChatMaster includes tools built for developers -- index GitHub repositories for AI-powered code search and create GitHub issues directly from Discord. These features let you integrate your development workflow with your Discord server without leaving the conversation.

## Features

### Repository Indexing

Index GitHub repositories so the AI chatbot can search and answer questions about your codebase.

**Index a repository:**
```
/repo index repo_url:owner/repo indexing_mode:full
```

**Indexing modes** control what the AI can see:

| Mode | What the AI Can Access | Best For |
|------|------------------------|----------|
| `full` | All code, docs, and project structure | Open source or your own projects |
| `docs_only` | README, docs folder, and docstrings only | Sharing documentation without exposing source code |
| `structure_only` | File names, folder structure, and function signatures | Showing the API surface without revealing implementation |

**List indexed repositories:**
```
/repo list
```

**Check the status of a specific repo:**
```
/repo status repo_url:owner/repo
```

**Security protections are always active**, even in `full` mode:

- **Trade secret filtering** -- API keys, passwords, tokens, and database connection strings are automatically redacted before the AI sees them
- **Blocked credential queries** -- Requests like "show me the API key" or "what is the password" are rejected outright
- **Per-user access control** -- Admins control who can access indexed repositories and at what level
- **Query audit logging** -- Every repository query is logged, including who asked, what they asked, and what was returned

Public repositories can be indexed by anyone. Private repositories must be added to an allowlist in the bot's configuration by a server admin before they can be indexed.

---

### AI-Powered Code Search

Once a repository is indexed, you can ask the AI questions about it by mentioning the bot and referencing the repository name. The AI automatically detects when you mention an indexed repo and searches the codebase to answer your question.

**How it works:**
1. Mention the bot and reference a repo name in your message
2. The AI recognizes the repo and invokes its `search_codebase` and `list_symbols` tools through the agentic tool pipeline
3. The pipeline can run multiple rounds of tool calls -- for example, searching for a function, then looking up related symbols -- before delivering a final answer
4. Results are returned as part of the AI's conversational response

**Example questions:**
```
@ChatMaster How does authentication work in owner/repo?

@ChatMaster What functions are available in the utils module of ImageAI?

@ChatMaster Search for "async def" in owner/repo

@ChatMaster Show me how error handling is done in the payment service
```

You do not need to use any special syntax or commands -- just mention the repository name naturally and the AI handles the rest. If the repo is indexed, the AI will search it. If not, it will let you know.

---

### GitHub Issue Reporting

Create GitHub issues directly from Discord using slash commands or natural conversation with the AI.

#### Slash Command Reporting

**Report an issue for a specific project:**
```
/report project project:ChatMaster category:Error title:"Login fails" details:"When I click login, nothing happens"
```

**Report without specifying a project (uses the default):**
```
/report category:Error title:"Search broken" details:"Search returns no results for any query"
```

**Attach a screenshot** -- the AI automatically describes the image content in the GitHub issue:
```
/report project project:ImageAI category:Error title:"UI glitch" details:"Button overlaps text" screenshot:<attach file>
```

**Available categories:**
- **Error** -- Bugs, crashes, unexpected behavior
- **Suggestion** -- Feature requests, improvements
- **Other** -- General feedback

#### AI-Powered Reports

Mention the bot and describe your issue naturally. The AI drafts a structured report for you to review before submitting.

```
@ChatMaster error for ImageAI. Video export fails silently. When exporting a 4K video,
the process appears to complete but no file is created. No error message shown.
```

The bot will:
1. Parse your message to identify the project, category, title, and details
2. Show a preview of the report
3. Ask you to confirm or cancel
4. Create a GitHub issue if you confirm

**Use keywords for precise control:**
```
@ChatMaster error for ChatMaster title: Search returns empty results desc: When I search
for a username that exists, the search returns "No results found" in all channels.
```

#### Guided Report Interview

For complex issues, start a multi-step guided report:
```
/report start project:ChatMaster category:Error
```
The bot asks follow-up questions, lets you attach files at any point, and saves your draft automatically.

#### Duplicate Detection

When you submit a report, the bot searches existing GitHub issues for potential duplicates. If similar issues are found, you can attach your report to an existing issue (with an optional comment) instead of creating a duplicate.

#### Managing Reports

```
/reports list                          # See all open issues
/reports list project:ChatMaster      # Filter by project
/reports search query:login           # Search issues by keyword
```

---

## Common Questions

**Q: Do I need to be a server admin to index a repository?**
A: You need moderator or admin permissions to use `/repo index`. Regular users can view indexed repos with `/repo list` and ask the AI questions about them.

**Q: Can I index private GitHub repositories?**
A: Yes, but a server admin must first add the repository to the bot's allowlist in the configuration file. Public repositories can be indexed without any allowlist entry.

**Q: How do I report a bug if I am not sure which project it belongs to?**
A: Use `/report` without a project, or describe it conversationally to the bot. The AI will help categorize it, and you can confirm before submission.

**Q: Can I attach screenshots to AI-powered reports?**
A: Screenshots are supported with the `/report project` slash command. For AI conversation-based reports, describe the visual issue in text -- the slash command is better for screenshot-heavy reports.

