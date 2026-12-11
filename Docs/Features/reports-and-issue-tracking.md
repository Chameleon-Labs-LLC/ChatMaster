# Reports & Issue Tracking

## Overview

ChatMaster includes a built-in bug reporting and feature tracking system. You can submit reports directly from Discord, get AI assistance drafting them, and track issues through to resolution. Reports are synced to GitHub Issues so developers can see and act on them right away.

Whether you found a bug, have a feature idea, or need to report a user, ChatMaster has a streamlined way to handle it -- no need to leave Discord.

---

## Features

### Quick Reports

The fastest way to file a report is with the `/report project` command. Fill in the fields and you are done.

```
/report project project:ChatMaster category:Error title:"Search returns nothing" details:"When I search for a username that exists, the results come back empty."
```

**Parameters:**

| Parameter | Required | Description |
|-----------|----------|-------------|
| `project` | Yes | The project this report is about (autocomplete shows available options) |
| `category` | Yes | Error, Suggestion, or Other |
| `title` | Yes | A short summary of the issue |
| `details` | Yes | A full description of what happened |
| `screenshot` | No | Attach a screenshot (PNG, JPEG, GIF, or WebP, up to 10MB) |

**What happens when you submit:**

1. The bot checks for similar existing reports. If duplicates are found, you can choose to add your support to an existing report instead of creating a new one.
2. If your report is new, a preview is shown for you to confirm or cancel.
3. Once confirmed, a GitHub issue is created automatically.
4. Server admins and moderators are notified via DM.
5. You receive a confirmation message.

**Screenshots:** When you attach a screenshot, the AI automatically generates a description of what it shows. This description is included in the GitHub issue so developers get the full picture even without opening the image.

---

### AI-Powered Report Interviews

For complex issues or when you are not sure how to describe a problem, the **Report Interview** is the recommended approach. Instead of cramming everything into one message, you have a back-and-forth conversation with the bot that guides you through creating a thorough report.

#### Starting an Interview

```
/report start
```

Both parameters below are optional. If you leave them out, the bot asks you:

```
/report start project:ChatMaster category:Error
```

#### How It Works

1. **Start** -- The bot greets you and asks for an initial description.
2. **Describe** -- Tell it what happened in your own words. No special formatting needed.
3. **Add Details** -- The bot asks follow-up questions based on what is missing (steps to reproduce, expected behavior, environment info, etc.).
4. **Preview** -- Say "done" or "submit" to see a formatted preview of your report.
5. **Submit** -- Confirm to create the GitHub issue, or go back and edit.

**Example conversation:**

```
You:  /report start project:ChatMaster category:Error

Bot:  Starting Report Interview
      Project: ChatMaster
      Category: Bug Report

      What's happening? Describe the issue in your own words.

You:  The search feature isn't working right. When I search for usernames
      it shows no results even though I know the user exists.

Bot:  Got it! Can you tell me what steps lead to this issue?

You:  I type a username into the search bar, hit enter, and it just says
      "No results found." This worked fine last week.

Bot:  Thanks. What did you expect to happen?

You:  I expected it to show the user's profile.

Bot:  I think we have everything! Ready to preview and submit?
      Just say "done" or "submit."

You:  done

Bot:  Here's your report preview:

      Title: Search feature not finding existing usernames
      Category: Bug Report
      Description: ...

      [Submit] [Edit] [Save Draft] [Cancel]
```

#### Attaching Files During an Interview

You can attach images or files at any point in the conversation. Just include the attachment with your message:

```
You: Here's what I see [attach screenshot.png]
Bot: Got it! I see a search box with "testuser" entered showing "No results found."
```

**Supported file types:**
- **Images:** PNG, JPEG, GIF, WebP (up to 20MB)
- **Documents:** PDF, text files, code files (up to 10MB)

The AI automatically describes images so the content is captured in the report.

#### Pausing and Resuming

Your progress is **automatically saved** as you chat. If you close Discord, get disconnected, or simply walk away, your draft is preserved.

**To pause intentionally:**
- Type `pause` or `save for later` during the interview
- Use `/report pause`
- Click **Save Draft** on the preview screen

**To resume later:**
```
/report resume
```

This picks up where you left off and shows what information is still needed.

#### Useful Keywords During an Interview

| Say This | What Happens |
|----------|--------------|
| `pause` or `save for later` | Saves your draft and shows resume instructions |
| `preview` | Shows your current draft without submitting |
| `done`, `submit`, or `file it` | Shows the submit preview with action buttons |
| `cancel` or `abandon` | Deletes the draft |
| `title: My exact title` | Overrides the AI-generated title with your own |
| `description: My exact description` | Overrides the AI-generated description |

#### Managing Drafts

| Command | What It Does |
|---------|--------------|
| `/report drafts` | List all your saved drafts |
| `/report preview` | Show the current state of your active draft |
| `/report abandon` | Delete your active draft |
| `/report abandon draft_id:123` | Delete a specific draft by ID |

---

### Reporting from a Thread

If a bug or feature request has already been discussed in a Discord thread, a moderator can convert that thread directly into a structured report:

```
/report from-thread project:ChatMaster
/report from-thread project:ImageAI thread:#bug-discussion
```

The bot reads the thread history, synthesizes the key points from the conversation, credits all contributors, and creates a structured GitHub issue. This is especially useful when a discussion reveals an issue organically and you want to capture it formally.

---

### User Reports

If another user is behaving inappropriately, you can report them privately to server admins and moderators.

```
/report user user:@someone reason:Harassment
/report user user:@someone reason:Spam details:"Posting promotional links repeatedly in multiple channels"
```

**Available reasons:**
- Harassment
- Spam
- Inappropriate Content
- Other

**How user reports are handled:**
- Your report is stored privately -- other users cannot see it.
- All server admins and moderators are notified via DM immediately.
- Admins can view and resolve user reports using the `/report_admin` commands.
- You receive a confirmation with a report ID for your reference.

You cannot report yourself or report bots.

---

### Viewing & Searching Reports

Everyone in the server can browse and search existing project reports.

#### Listing Reports

```
/reports list
```

**Optional filters:**

| Parameter | Options | Description |
|-----------|---------|-------------|
| `project` | *(autocomplete)* | Filter to a specific project, or view all |
| `state` | Open, Closed, All | Filter by issue state (default: Open) |
| `label` | Bug, Enhancement, Question, From Discord | Filter by label |
| `limit` | Number | How many issues to show |
| `by` | `me` or a user mention | Show only issues reported by a specific user |

**Examples:**
```
/reports list                              # All open issues across projects
/reports list project:ChatMaster           # Open issues for ChatMaster only
/reports list state:Closed label:Bug       # Closed bug reports
/reports list by:me                        # Your own reports
```

Reports are displayed with color-coded indicators:
- Red circle -- Error/Bug
- Green circle -- Suggestion/Enhancement
- Yellow circle -- Question
- Blue circle -- Other
- Checkmark -- Closed

#### Searching Reports

```
/reports search query:login
```

**Optional filters:**

| Parameter | Options | Description |
|-----------|---------|-------------|
| `query` | Any text | Keywords to search for (required) |
| `project` | *(autocomplete)* | Limit search to a specific project |
| `state` | Open, Closed, All | Filter by state (default: All) |
| `limit` | Number | Maximum results to show (default: 10) |

**Examples:**
```
/reports search query:"search feature"
/reports search query:crash project:ImageAI state:Open
```

---

### AI-Powered Natural Language Reports

You can also create reports through a natural conversation with the bot, without using slash commands. Simply mention the bot and describe the issue:

```
@ChatMaster error for ChatMaster. The search feature returns no results when searching for usernames.
```

The bot will parse your message, show a preview of the report, and ask you to confirm or cancel before creating the GitHub issue.

You can attach images (PNG, JPEG, GIF, WebP, BMP, TIFF) to any message in your conversation with the bot, not only the last one. Images from the last 30 minutes (up to 10) are listed in the preview and added to the GitHub issue when you confirm. Cancelling drops them.

**Structured patterns that work well:**

```
@ChatMaster error for [Project]. [Title]. [Details].
@ChatMaster suggestion for [Project]. [Feature idea]. [Why it would help].
```

For more control over the exact title and description:

```
@ChatMaster error for ChatMaster
title: Search returns empty results
description: When I search for a username that exists, the search returns "No results found."
```

---

### Admin & Moderator Features

These commands are available to server staff for managing the reporting system.

#### Report Notifications

Admins and moderators can manage which report alerts they receive via DM.

```
/reports alerts
```

Running the command with no options shows your current notification status. To change your preferences:

```
/reports alerts project_reports:Subscribe
/reports alerts user_reports:Unsubscribe
/reports alerts project_reports:Subscribe user_reports:Subscribe
```

**Defaults:**
- **Project reports** (Error/Suggestion): Admins receive notifications by default; moderators do not.
- **User reports** (/report user): All admins and moderators receive notifications by default.

#### Exporting Reports

Generate a Markdown document of GitHub issues for offline review or record-keeping.

```
/reports export
/reports export state:Closed
/reports export label:Bug limit:50
```

This creates a downloadable `.md` file with issue metadata including state, reporter, dates, labels, and links.

*Requires moderator or admin permissions.*

#### Resolving Reports

Admins can close or reopen GitHub issues directly from Discord.

```
/reports resolve issue_number:123 resolution:Completed
/reports resolve issue_number:45 resolution:Duplicate comment:"See #42"
/reports resolve issue_number:67 resolution:Reopen comment:"New info available"
```

**Resolution options:**
- **Completed** -- The issue was fixed or the request was fulfilled
- **Not Planned** -- The team decided not to address this
- **Duplicate** -- This is a duplicate of another issue
- **Invalid** -- The report is not valid
- **Reopen** -- Reopen a previously closed issue

*Requires admin permissions.*

#### Managing Report Repositories

Admins configure which GitHub repositories are available for reporting in their server.

| Command | Description |
|---------|-------------|
| `/report_admin add_repo name:ImageAI repo:owner/ImageAI` | Add a GitHub repository |
| `/report_admin remove_repo name:ImageAI` | Remove a repository |
| `/report_admin list_repos` | List all configured repositories |
| `/report_admin edit_repo name:ImageAI enabled:False` | Disable/enable a repository |

#### Managing User Reports

Admins and moderators can review and resolve user behavior reports.

| Command | Description |
|---------|-------------|
| `/report_admin user_list` | List all user reports |
| `/report_admin user_list status:Open` | Filter by status |
| `/report_admin user_list user:@someone` | Filter by reported user |
| `/report_admin user_view report_id:123` | View full details of a report |
| `/report_admin user_resolve report_id:123 action:Reviewed` | Mark a report as reviewed |
| `/report_admin user_resolve report_id:123 action:Actioned notes:"Warned the user"` | Resolve with notes |

---

## Common Questions

**Q: Which reporting method should I use?**
A: For quick, clear-cut issues, use `/report project` -- it is fast and you control the exact wording. For complex issues where you are not sure how to describe the problem, use `/report start` to have the AI guide you through an interview. You can also just mention the bot naturally if you prefer a conversational approach.

**Q: Can I attach screenshots to my report?**
A: Yes. With `/report project`, use the `screenshot` parameter to attach an image directly. During an interview (`/report start`), attach files to any message at any point. The AI will describe your screenshots automatically.

**Q: What happens after I submit a report?**
A: A GitHub issue is created in the project's repository. Server admins and moderators receive a DM notification. You get a confirmation message. Developers can then see and work on your report.

**Q: Can I report issues for any project?**
A: You can report issues for any project that has been configured by your server's admin. Use `/reports list` to see which projects are available, or use the autocomplete when typing the project name.

**Q: I started an interview but got interrupted. Is my work lost?**
A: No. Your draft is automatically saved as you chat. Use `/report resume` to continue where you left off, even after closing Discord.

**Q: The bot generated the wrong title for my report. Can I fix it?**
A: Yes. During an interview, just say the correction in your next message, such as "Actually the title should be ..." or use the keyword format: `title: My corrected title`. Before submitting a quick report, you can cancel and re-enter the information.

**Q: What is duplicate detection?**
A: When you submit a report, the bot searches for similar existing issues. If matches are found, you can choose to support an existing report (adding your voice to it) instead of creating a duplicate. This helps developers prioritize the most commonly reported issues.

**Q: Can I see my own past reports?**
A: Yes. Use `/reports list by:me` to see all issues you have submitted.

**Q: How do I report a user who is harassing me?**
A: Use `/report user user:@theirname reason:Harassment`. Add details if helpful. The report is private -- only admins and moderators can see it. They are notified immediately via DM.

**Q: Who can see the reports I submit?**
A: Project reports (bugs and suggestions) are created as GitHub issues and are visible to anyone with access to the repository. User behavior reports are private and only visible to server admins and moderators.

---

*For more details, see the [AI Report User Guide](../AI_Report_User_Guide.md) and the [Report Interview Guide](../Report_Interview_Guide.md).*
