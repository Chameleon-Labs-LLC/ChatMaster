# AI-Powered Report Creation Guide

ChatMaster supports creating bug reports and feature suggestions through natural conversation. This guide covers how to use the system effectively.

## Quick Start

### Method 1: Slash Command (Recommended for Complete Control)
```
/report project project:ChatMaster category:Error title:"Login fails" details:"When I click login..."
```

### Method 2: Natural Conversation (AI-Powered)
Simply mention the bot and describe your issue:
```
@ChatMaster error for ChatMaster. The search feature returns no results when searching for usernames.
```

The bot will:
1. Parse your message
2. Show a preview of the report
3. Ask you to Confirm or Cancel
4. Create a GitHub issue if confirmed

## Effective Usage Patterns

### Pattern 1: Structured Format (Best Results)
```
@ChatMaster error for [Project]. [Title sentence]. [Details sentences].
```

Example:
```
@ChatMaster error for ImageAI. Video export fails silently. When exporting a 4K video,
the process appears to complete but no file is created. No error message shown.
```

### Pattern 2: Suggestion Format
```
@ChatMaster suggestion for [Project]. [Feature idea]. [Why it would help].
```

Example:
```
@ChatMaster suggestion for QuickStock. Add dark mode support.
Many users work at night and the bright interface causes eye strain.
```

### Pattern 3: Using Keywords for Precision
If you want exact control over the title and description:

```
@ChatMaster error for ChatMaster
title: Search returns empty results
description: When I search for a username that exists, the search returns
"No results found". This happens in all channels.
```

Keywords recognized:
- `title:` - Everything after becomes the title
- `description:` or `desc:` - Everything after becomes the details
- `category:` - Specify error or suggestion

## Available Projects

Projects are configured per server. Common examples:
- **ChatMaster** (or **CM**) - This Discord bot
- **ImageAI** (or **IAI**) - AI image/video processing
- **QuickStock** - Inventory management
- **RealtyShield** - Real estate platform
- **HealthCheck** - Health monitoring

Use `/reports list` to see which projects are configured for your server.

## Categories

| Category | When to Use | Keywords That Trigger |
|----------|-------------|----------------------|
| **Error** | Bugs, crashes, unexpected behavior | error, bug, crash, fails, broken |
| **Suggestion** | New features, improvements, general feedback | suggest, feature, would be nice, add (default if unclear) |

## Tips for Better Reports

### Do
- **Be specific** - "Login button doesn't respond when clicked" > "Login broken"
- **Include steps** - What were you doing when it happened?
- **Mention frequency** - Does it happen every time or intermittently?
- **Attach screenshots** - Use `/report project` with the screenshot option

### Don't
- **Don't combine issues** - One report per problem
- **Don't be vague** - "It's slow" doesn't help; "Page load takes 30 seconds" does
- **Don't assume** - Describe what you see, not what you think caused it

## Labels

Add a label to a chat report in words or codes: `label low priority` is the same as `label P3`, and `label critical` is the same as `label P0`. The other labels are bug, enhancement, documentation, question and security (security always files the report privately). Anything else is ignored. `/report labels` lists them, and you can also ask the bot which labels exist.

## Screenshots

When using `/report project`, you can attach a screenshot:
```
/report project project:ChatMaster category:Error title:"UI glitch"
  details:"Button overlaps text" screenshot:[attach file]
```

The AI will automatically describe the screenshot content in the GitHub issue.

In an AI chat report, images you post while the report is under way go on it. An image you posted earlier in the chat goes on it only when you posted it with a request to file it ("can you file this?"), or when your report points back at it ("see the screenshot above"). Otherwise an unrelated screenshot is left off, and so is any image when you say not to include it. The preview lists every image it will include; press **Confirm without images** to file the report without them.

## Public Projects and Your Privacy

Some projects post reports in a public GitHub repository. When you report to one with `/report project`, you are asked before anything goes up. A message only you can see shows exactly what would be public, with three buttons:

- **Post publicly**: creates the public issue and gives you the link.
- **File privately**: files the full report in the project's private repository instead.
- **Cancel** (or no answer in 5 minutes): nothing is posted. Your report stays saved with the bot.

Add `visibility:Private` to `/report project` to skip the question and file privately. A report the AI chat drafts for you asks the same question when you press **Confirm** on its preview.

**Posted publicly:** the title, the category, and the description and fields (for a report the AI chat drafted, its draft, which you see before you agree), plus a report number. **Never posted:** your name or username, your user ID, the server's name, attachments, and links to screenshots.

**Always private:** reports with an attachment or screenshot, reports sent in a DM, quick AI reports ("@ChatMaster quick error for ...", which have no Confirm step), reports the AI drafts when other people's words reached the draft (someone else took part in the report in a thread, other members' recent messages were shared with the AI in a channel with group context, or the AI searched messages or attachments, or read a repository that is not public; for a report drafted in ordinary chat rather than one started as a report, such content reaching any earlier turn of the conversation counts too, including the AI searching the channel's messages), reports converted from a thread, the **Security** label, a report you chose to file privately, and anything that looks like a token, password, email address, Discord invite or mention, or your own name or username, or that may contain personal or sensitive details. If anything goes wrong while checking, the report is filed privately too. The reply says that your report was filed privately; when the report's content is the reason, it adds that the report may contain personal or sensitive details, and when other people's words may have reached the draft, it says so and suggests starting a report with a request such as "I want to report a bug" or with `/report`. Apart from that, it does not name the rule that applied, and it never names the private repository.

When a decision model is turned on, a report's title and details are sent to TypeSafe, the service that makes the call, so it can judge whether the report is safe to post publicly. The text is sent as written: the reporter's Discord identity and the server name are not added to it, but a name typed into the report goes with it. A report from a direct message or with an attachment is sent too, so its scores are recorded, though a fixed rule then keeps it private. These are never sent: a draft that took in other people's words or a restricted repository's content, a report a fixed rule finds a credential in, text written to instruct the model, personal details such as an email address or a Discord mention, the reporter's own name or username, the name of a repository a server restricts, a report you chose to file privately up front, or one labelled Security. A report to a project that does not post publicly is not sent.

## What Happens After You Report

1. **Confirmation** - You'll see a preview and can confirm or cancel
2. **GitHub Issue Created** - A ticket is opened in the project's repository
3. **Admin Notification** - Admins/mods receive a DM about the new report
4. **Your Confirmation** - You'll get a success message with the issue link

## Viewing Reports

- `/reports list` - See all open issues
- `/reports list project:ChatMaster` - Filter by project
- `/reports search query:login` - Search issues by keyword

## Underutilized Features

### 1. The `title:` and `desc:` Keywords
Most users let the AI extract the title, but you can be explicit:
```
@ChatMaster error for CM title: Exact title I want desc: My detailed description here
```

### 2. Screenshot Attachment via /report project
Many users describe UI issues in text when a screenshot would be faster and clearer.

### 3. Cross-Project Reporting
You can report issues for any configured project from any channel - you don't need to be in a specific channel.

### 4. Viewing Your Reports
Use `/reports list` to track the status of issues you've reported.

## Troubleshooting

### "Project not found"
The project name must match a configured repository. Use `/reports list` to see available projects.

### Report created with wrong title
You can mention the bot again with a correction before confirming:
```
@ChatMaster actually the title should be "Search fails for special characters"
```

### Bot doesn't recognize report intent
Try being more explicit:
```
@ChatMaster I want to file a bug report for ChatMaster about the search feature
```

To be asked questions first, say so when you start: "@ChatMaster interview me for a bug report about the search feature" starts the report, and every answer you give after that belongs to it. A report the AI files from ordinary chat, without the report being started first, is judged on everything that conversation took in, so it is more likely to be filed privately.

## Comparison: Slash Command vs. AI Conversation

| Feature | `/report project` | AI Conversation |
|---------|------------------|-----------------|
| **Speed** | Faster if you know all fields | Faster for quick notes |
| **Precision** | You control exact wording | AI may interpret |
| **Screenshots** | Direct attachment | Describe in text |
| **Guidance** | Form fields guide you | More flexible |

**Recommendation:** Use `/report project` for important bugs with screenshots. Use AI conversation for quick suggestions or when you want to discuss before filing.

## Need More Guidance?

For complex issues or when you're not sure how to describe a problem, use the **Report Interview** feature:

```
/report start category:Error project:ChatMaster
```

This starts a multi-message conversation where the bot:
- Asks follow-up questions
- Lets you attach files at any point
- Saves your draft automatically
- Helps structure your report

See the full [Report Interview Guide](Report_Interview_Guide.md) for details.

---

*See also: [Report Interview Guide](Report_Interview_Guide.md) for multi-message guided reports*

*Last Updated: 2026-01-31*
