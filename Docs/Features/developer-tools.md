# Developer Tools

## Overview

ChatMaster includes tools built for developers -- index GitHub repositories for AI-powered code search, receive alerts from external software via a REST API, and create GitHub issues directly from Discord. These features let you integrate your development workflow with your Discord server without leaving the conversation.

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

### Alert API

The Alert API is a REST endpoint that lets any external software send alerts to your Discord DMs. Use it for monitoring alerts, CI/CD notifications, IoT devices, cron job results, or anything else that can make an HTTP request.

#### Getting Started

**1. Register for an API key:**
```
/alert_api register name:my-server expires_days:90
```
Your API key and secret are sent to you via DM. Save the secret immediately -- it is only shown once.

**2. Test the integration:**
```
/alert_api test
```
This sends a test alert to your DMs to verify everything is working.

**3. View your keys:**
```
/alert_api keys
```

**4. View recent alerts:**
```
/alert_api history
/alert_api history limit:20
```

**5. Revoke a key:**
```
/alert_api revoke key_name:my-server
```

#### Alert Sharing

Share your alerts with teammates so they receive the same notifications you do.

**Share alerts with someone:**
```
/alert_api share user:@teammate
/alert_api share user:@ops services:web-server,database
```
You can optionally limit the share to specific services. The other user can unsubscribe at any time.

**View who you are sharing with:**
```
/alert_api shares
```

**Stop sharing with someone:**
```
/alert_api unshare user:@teammate
```

**View alerts shared with you:**
```
/alert_api subscriptions
```

**Pause or resume a subscription:**
```
/alert_api unsubscribe subscription_id:123
/alert_api resubscribe subscription_id:123
```

**Configure which priority levels you receive from a subscription:**
```
/alert_api config subscription_id:123 priorities:P1,P2
```

#### Priority Levels

| Priority | Severity | Use For |
|----------|----------|---------|
| P1 | Critical | Production down, data loss |
| P2 | High | Major degradation, service impaired |
| P3 | Medium | Minor issues, warnings |
| P4 | Low | Informational, routine notifications |

Alerts are delivered as color-coded Discord embeds (red for P1, orange for P2, yellow for P3, cyan for P4).

#### Sending Alerts via the REST API

Any software that can make HTTP requests can send alerts. The API uses HMAC-SHA256 signed requests for security.

**Endpoint:**
```
POST http://your-chatmaster-server:8080/api/v1/alert
```

**Required headers:**
```
X-API-Key: cm_your_api_key
X-Timestamp: <unix_timestamp>
X-Signature: <hmac_sha256_signature>
Content-Type: application/json
```

**Request body:**
```json
{
    "service": "my-app",
    "priority": "P2",
    "title": "Alert Title",
    "message": "Detailed alert message (max 2000 characters)",
    "source": "my-app-name",
    "details": {
        "host": "server01.example.com",
        "error_type": "timeout",
        "any_custom_field": "any value"
    }
}
```

The `service`, `priority`, and `title` fields are required. The `source` and `details` fields are optional. Any key-value pairs in `details` are displayed in the Discord embed.

**Python example:**
```python
import hmac, hashlib, time, json, requests

API_KEY = "cm_your_api_key"
API_SECRET = "your_secret_here"
ENDPOINT = "http://your-chatmaster-server:8080/api/v1/alert"

def send_alert(service, title, message, priority="P3", details=None):
    timestamp = str(int(time.time()))
    payload = {"service": service, "priority": priority,
               "title": title, "message": message}
    if details:
        payload["details"] = details

    body = json.dumps(payload)
    signature = hmac.new(
        API_SECRET.encode(),
        f"{timestamp}.{body}".encode(),
        hashlib.sha256
    ).hexdigest()

    return requests.post(ENDPOINT, data=body, headers={
        "Content-Type": "application/json",
        "X-API-Key": API_KEY,
        "X-Timestamp": timestamp,
        "X-Signature": signature,
    }).json()

# Examples:
send_alert("backup", "Backup Complete", "Nightly backup finished", "P4")
send_alert("payments", "Payment Failures", "Stripe returning 500s", "P1",
           details={"error_count": 47, "affected_users": 12})
```

**Bash/cURL example:**
```bash
TIMESTAMP=$(date +%s)
BODY='{"service":"cron","priority":"P2","title":"Disk Low","message":"Less than 10% free"}'
SIGNATURE=$(echo -n "${TIMESTAMP}.${BODY}" | openssl dgst -sha256 -hmac "$API_SECRET" | cut -d' ' -f2)

curl -X POST "$ENDPOINT" \
    -H "Content-Type: application/json" \
    -H "X-API-Key: $API_KEY" \
    -H "X-Timestamp: $TIMESTAMP" \
    -H "X-Signature: $SIGNATURE" \
    -d "$BODY"
```

**Health check (no authentication required):**
```
GET http://your-chatmaster-server:8080/api/v1/health
```

The API includes multi-tier rate limiting, alert deduplication (suppresses identical alerts within a configurable window), and timestamp validation (requests must be within 5 minutes of server time).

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

**Q: How quickly do Alert API messages arrive?**
A: Alerts are delivered as Discord DMs almost instantly. The API includes deduplication, so identical alerts within the configured window (default: 60 minutes) are suppressed to prevent spam.

**Q: What happens if my DMs are disabled when an alert fires?**
A: The alert is logged in history but the DM delivery fails. Enable DMs from server members in your Discord privacy settings (User Settings > Privacy & Safety) to receive alerts.

**Q: Can I limit my API key to specific services?**
A: Yes. When registering a key, you can restrict it to only accept alerts from named services. Alerts from other services will be rejected.

**Q: How do I report a bug if I am not sure which project it belongs to?**
A: Use `/report` without a project, or describe it conversationally to the bot. The AI will help categorize it, and you can confirm before submission.

**Q: Can I attach screenshots to AI-powered reports?**
A: Screenshots are supported with the `/report project` slash command. For AI conversation-based reports, describe the visual issue in text -- the slash command is better for screenshot-heavy reports.

**Q: Is the Alert API free?**
A: The Alert API is free to use on the Chameleon Labs Discord server. Join at https://discord.gg/chameleonlabs to get started.
