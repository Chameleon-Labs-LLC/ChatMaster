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
| `category` | Yes | Error or Suggestion |
| `title` | Yes | A short summary of the issue |
| `details` | Yes | A full description of what happened |
| `screenshot` | No | Attach a screenshot (PNG, JPEG, GIF, or WebP, up to 10MB) |
| `label` | No | A priority or label for the issue. **Security** always files the report privately |
| `visibility` | No | Public or Private. Only matters for a project that can post publicly (see below); Private skips the question |

**What happens when you submit:**

1. The bot checks for similar existing reports. If duplicates are found, you can choose to add your support to an existing report instead of creating a new one.
2. If your report is new, a preview is shown for you to confirm or cancel.
3. Once confirmed, a GitHub issue is created automatically.
4. Server admins and moderators are notified via DM.
5. You receive a confirmation message.

**Screenshots:** When you attach a screenshot, the AI automatically generates a description of what it shows. This description is included in the GitHub issue so developers get the full picture even without opening the image.

#### Public projects: what is posted and what stays private

Some projects have a public GitHub repository and post reports there in redacted form, so anyone can follow them. For those projects, and only those, `/report project` asks you before anything goes up.

**What you see.** Before the report is posted, a message that only you can see shows exactly what would be public, with three buttons:

- **Post publicly** creates the public issue and gives you its link.
- **File privately** files the full report in the project's private repository instead. Setting `visibility:Private` up front does the same without asking.
- **Cancel** (or no answer within 5 minutes) posts nothing. The report stays saved in the bot and you are told so.

**What is posted publicly:** the title, the category, and the description and fields you wrote, plus a report number. **Not posted:** your name or username, your user ID, the server's name, attachments, links to screenshots, and the AI's description of a screenshot. The preview shows the issue as it will be posted: the category in front of the title, and an automation marker line at the end; the report number is filled in when it is posted. The channel note for a public report shows the title and link without mentioning you, and so does the note for a report that may have reached the public repository (when GitHub did not answer in time), without a link.

**What is always private.** These reports are filed in the private repository without asking you to post them, and the reply says that the report was filed privately. When the report's content is the reason, it adds that the report may contain personal or sensitive details; when other people's words may have reached the draft, it says so and suggests starting a report with a request such as "I want to report a bug" or with `/report`. Apart from that, it does not name the rule that applied, and it never names the private repository:

- anything with an attachment or screenshot
- reports sent in a DM
- a report converted from a thread, a report the AI chat drafts when other people's words reached the draft (someone else took part in the report in a thread, other members' recent messages were shared with the AI in a channel with group context, or the AI searched messages or attachments, or read a repository that is not public; for a report drafted in ordinary chat rather than one started as a report, such content reaching any earlier turn of the conversation counts too, including the AI searching the channel's messages), and a quick AI report (`quick error for …`), which has no Confirm step to ask you through
- the **Security** label
- a report you chose to file privately
- a report that contains something that looks like a token, key or password, an email address, a Discord invite link, or a Discord user, role or channel mention
- a report whose title or text contains the reporter's own username or display name
- a report the decision model flags as possibly holding personal data, a secret, someone else's messages or a security problem
- any failure along the way: the decision model cannot be reached or is not set up, or the private repository cannot be confirmed private. In the last case nothing is filed on GitHub and the report stays saved in the bot.

The reply never says which rule applied. In an interview (`/report start`), pressing Submit asks the same question in a second message only you can see; Cancel there leaves your draft open. A report the AI chat drafts for you works the same way: pressing **Confirm** on its preview asks the question, and Cancel there keeps the report saved in the bot and posts nothing. See the [Report Interview Guide](../Report_Interview_Guide.md).

When a decision model is turned on, a report's title and details are sent to TypeSafe, the service that makes the call, so it can judge whether the report is safe to post publicly. The text is sent as written: the reporter's Discord identity and the server name are not added to it, but a name typed into the report goes with it. A report from a direct message or with an attachment is sent too, so its scores are recorded, though a fixed rule then keeps it private. These are never sent: a draft that took in other people's words or a restricted repository's content, a report a fixed rule finds a credential in, text written to instruct the model, personal details such as an email address or a Discord mention, the reporter's own name or username, the name of a repository a server restricts, a report you chose to file privately up front, or one labelled Security. A report to a project that does not post publicly is not sent.

---

### AI-Powered Report Interviews

For complex issues or when you are not sure how to describe a problem, the **Report Interview** is the recommended approach. Instead of cramming everything into one message, you have a back-and-forth conversation with the bot that guides you through creating a thorough report.

#### Starting an Interview

```
/report start category:Error
```

`category` is required (Error or Suggestion). `project` is optional; if you leave it out, the bot asks you:

```
/report start category:Error project:ChatMaster
```

#### How It Works

1. **Start** -- The bot greets you and asks for an initial description.
2. **Describe** -- Tell it what happened in your own words. No special formatting needed.
3. **Add Details** -- The bot asks follow-up questions based on what is missing (steps to reproduce, expected behavior, environment info, etc.).
4. **Preview** -- Say "done" or "submit" to see a formatted preview of your report.
5. **Submit** -- Confirm to create the GitHub issue, or go back and edit.

**Example conversation:**

```
You:  /report start category:Error project:ChatMaster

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
Bot: (reacts with 📎, saves the file to your draft, and asks its next question)
```

**Supported file types:**
- **Images:** PNG, JPEG, GIF, WebP (up to 20MB)
- **Documents:** PDF, text files, code files (up to 10MB)

Files you attach are added to the filed issue as they are. (`/report project` also adds an AI description of a screenshot.)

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
| `by` | `me` or a user mention | Show only issues reported by a specific user. `me` also includes your public redacted issues (which carry no user ID) in the project's main repository. It looks at the 100 most recently updated issues of the project's main repository; reports filed privately are not listed there, because they live in the private repository |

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

Before the preview, the bot's default chat model, in one extra call, corrects small spelling and grammar mistakes in the title and details. The model is told never to change the meaning, code, names, paths or version numbers; text in backticks and links must come back unchanged, and anything more than a small fix is dropped. Only a report whose details fit in the preview (500 characters) is proofread, so you see every correction before you confirm. The preview shows the corrected text and says it was proofread; **Use my wording**, or typing `orig` while the preview is open, files exactly what you wrote. Whether a report may be posted publicly is decided on both versions, so a correction never makes a report public that your own words would keep private.

You can attach images (PNG, JPEG, GIF, WebP, BMP, TIFF) to any message of your report conversation, not only the last one. Images you post during the report go on it. An image you posted earlier in the chat (in the last 30 minutes, up to 10) goes on it only when you posted it with a request to file it ("can you file this?"), or when your report points back at it ("see the screenshot above"). When you say not to include images ("don't include the screenshot"), none go on the report. The preview lists the images it will include; **Confirm without images** files the report without them, and cancelling drops them.

Add a label in words or codes: `label low priority` = `label P3`, `label critical` = `label P0`. Anything that isn't a report label is ignored; `/report labels` lists them.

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
| `/report_admin remove_repo name:ImageAI` | Remove a repository (when removing a public or private-only project would leave another route filing full reports into its repository unprotected, it is saved only if GitHub says that repository is private) |
| `/report_admin list_repos` | List all configured repositories, with how each files full reports now (public, private-only, plain or blocked) and its private repository when set, including a policy taken from another project or the default target on the same repository, a repository protected in another server (blocked, without naming the server) and a disabled public project (files nothing). Long lists come in several messages |
| `/report_admin edit_repo name:ImageAI enabled:False` | Disable/enable a repository |
| `/report_admin add_repo name:MyBot repo:your-org/your-bot public:True private_repo:your-org/your-bot-private` | Add a public project that posts redacted reports and keeps the full ones in a private repository |
| `/report_admin edit_repo name:MyBot public:False` | Stop redacted public posting; every report then goes, in full, to the private repository (which is kept) |
| `/report_admin edit_repo name:MyBot public:False private_repo:none` | Also remove the private repository: full reports go to the main repository again. Do this only if the main repository is private |
| `/report_admin edit_repo name:MyBot private_repo:none` | Clear the private repository (refused while the project is public) |

**Where full reports go.** The bot never sends a full report to a repository that has a private repository configured for it in the same server. A target with no private repository files full reports into its main repository, so its main repository must be private. Within one server, when several projects (or the `github_issues` fallback) name the same repository, a private repository configured for any of them applies to all of them. Direct messages, and servers with no project of their own for a report, use the bot's `github_issues` settings and never inherit another server's private repository: when the server's own project for that repository gives it a private repository, the report goes there in full (this takes precedence when both are set), and when the reporter's own project on that repository is blocked, nothing is filed; otherwise, when `github_issues.private_repo` is set, the report goes there in full; otherwise, if any server has marked that repository public or given it a private repository, such a report is saved and not posted to GitHub. A disabled project marked public files nothing, also when another project or the `github_issues` fallback names its repository. A private repository that is set but unusable (not owner/name, or the same as the repository) files nothing on GitHub; it never falls back to the main repository. A server's own plain project (no private repository, not public) whose repository another server protects is treated the same way: its reports are saved and not posted, and such a project cannot be added or changed onto that repository. A report decided for a public or private-only project is never filed into a plain one, even if the project changes while the report is on its way.

**Timing.** Reports are filed one at a time, up to GitHub's answer. If GitHub does not answer in time (60 seconds for a filing), the report is saved and the reporter is told it may or may not have reached GitHub. Once GitHub has answered that it accepted an issue, the bot finishes recording its link. An interview draft whose filing may have reached GitHub is not reopened for another submit.

**Public projects.** `public:True` needs a `private_repo` (given in the same command or already stored) that is in `owner/name` form and differs from the repository, ignoring case. Before anything is saved the bot asks GitHub: the repository must be public and the private repository must be private. Each refusal names the repository and the failed check, and nothing is stored. A missing GitHub token for either repository is refused too. Setting `private_repo` without `public:True` is allowed, and the private repository is still checked. A change that leaves the project itself a plain target (no private repository, not public) is saved only when GitHub says its repository is private: clearing the private repository (`private_repo:none`), turning `public` off on a project with no private repository, and moving a project that had a private repository or was public to another repository without either. Moving a project that never had either is not checked, so its repository must be private. A public project moved while staying public needs the new repository to be public on GitHub (and its private repository to stay private); a private-only project keeps its private repository. Removing a public or private-only project, or moving it away, is also checked against GitHub, for its old repository, only when that would leave another route filing full reports into that repository unprotected: another project of this server with no protection of its own, the `github_issues` target with none of its own, or a plain project in another server, and nothing else (no other project here, the `github_issues` target, or another server) still protecting the repository. A route that is blocked files nothing and does not count; a disabled plain project still files `/report project` reports, so it counts. An internal repository (every member of the enterprise can read it) is not accepted as a private repository. Every time a report is routed to the private repository the bot checks again; if it is public or cannot be checked, nothing is filed on GitHub and the report stays saved in the bot.

A public project posts publicly only when a decision model is set up. Without one, every report to it files privately, and the bot logs a warning. Setup (the `decision_model:` block, the `TYPESAFE_API_KEY` environment variable, `python Scripts/check_decision_model.py`, and the `github_issues.public`, `private_repo` and `public_max_probability` settings) is in [env-and-discord-setup](../Instructions/env-and-discord-setup.md).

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
A: Yes. With `/report project`, use the `screenshot` parameter to attach an image directly. During an interview (`/report start`), attach files to any message at any point; they are attached to the filed issue. `/report project` also adds an AI description of the screenshot.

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
A: Project reports (bugs and suggestions) are created as GitHub issues and are visible to anyone with access to the repository. For a project that posts publicly, only a redacted version (title, category, description and fields, with no name, user ID, server or attachments) is posted, and only after you agree; everything else goes to the project's private repository. User behavior reports are private and only visible to server admins and moderators.

---

*For more details, see the [AI Report User Guide](../AI_Report_User_Guide.md) and the [Report Interview Guide](../Report_Interview_Guide.md).*
