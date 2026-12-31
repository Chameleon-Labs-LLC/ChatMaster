# Report Interview Guide

The Report Interview feature provides a guided, multi-message experience for creating detailed bug reports and feature requests. Instead of cramming everything into one message, you can have a natural conversation with the bot.

## When to Use Interview Mode

Use the interview when:
- Your issue is complex and needs multiple details
- You have screenshots or files to attach
- You're not sure how to describe the problem
- You want AI assistance structuring your report

For quick, simple reports, see the [AI Report User Guide](AI_Report_User_Guide.md).

## Starting an Interview

### Method 1: Slash Command
```
/report start category:Error project:ChatMaster
```

`category` is required (Error or Suggestion). `project` is optional - the bot will ask if you don't provide it.

### Method 2: Natural Conversation
If the bot detects you're uncertain or need help, it may offer interview mode:
```
You: @ChatMaster I think I found a bug but I'm not sure how to explain it
Bot: Would you like me to guide you through creating a report? [Start Interview] [No Thanks]
```

## The Interview Flow

```
1. Start ──> 2. Describe ──> 3. Add Details ──> 4. Preview ──> 5. Submit
                  ↑              │
                  └──────────────┘
                   (iterate until done)
```

### Step 1: Start
The bot acknowledges and asks for initial information:
```
Bot: Let's create a report for ChatMaster (Error).
     What's happening? Describe the issue in your own words.
```

### Step 2: Describe (Natural Language)
Just describe your issue naturally:
```
You: The search feature isn't working right. When I search for usernames
     it shows no results even though I know the user exists.
```

The bot extracts:
- **Title**: Search feature not finding existing usernames
- **Description**: Your full description
- **Category fields** (for errors: steps to reproduce, expected vs actual)

### Step 3: Add Details
The bot asks follow-up questions based on what's missing:
```
Bot: Got it! Can you tell me:
     - What steps lead to this issue?
     - What did you expect to happen?
```

You can also attach files at any time:
```
You: Here's a screenshot [attach image]
Bot: (reacts with 📎 and saves the file to your draft)
```

### Step 4: Preview
When you have enough info, say "done" and review:
```
You: done
Bot: Here's your report preview:

     **Project:** ChatMaster
     **Category:** Error
     **Title:** Search feature not finding existing usernames
     **Description:** ...

     [Submit] [Edit] [Save Draft] [Cancel]
```

### Step 5: Submit or Save
- **Submit** - Creates the GitHub issue (for a project that posts publicly, see below)
- **Edit** - Continue adding information
- **Save Draft** - Save for later (see Pausing below)
- **Cancel** - Discard the draft

### Projects that Post Publicly

Some projects post reports in a public GitHub repository, in redacted form. For those, pressing **Submit** is followed by a second message that only you can see. It shows exactly what would be posted publicly, the title, category, description and fields you wrote, with no name, user ID, server, attachments or links to screenshots, and three buttons:

- **Post publicly** - submits the draft to the public repository.
- **File privately** - submits the draft to the project's private repository.
- **Cancel** (or no answer in 5 minutes) - nothing is submitted and your draft stays open, so you can edit it or press Submit again. If the Submit button has expired, use `/report resume` and say `done` for a new one.

Your draft is filed privately without being asked when it has an attachment, when it was started in a DM, when it contains something that looks like a token, password, email address or Discord invite or mention, or when it may contain personal or sensitive details. Reports converted from a thread are always private. The reply says that your report was filed privately; when the report's content is the reason, it adds that the report may contain personal or sensitive details, and when other people's words may have reached the draft, it says so and suggests starting a report with a request such as "I want to report a bug" or with `/report`. Apart from that, it does not name the rule that applied, and it never names the private repository.

When a decision model is turned on, a report's title and details are sent to TypeSafe, the service that makes the call, so it can judge whether the report is safe to post publicly. The text is sent as written: the reporter's Discord identity and the server name are not added to it, but a name typed into the report goes with it. A report from a direct message or with an attachment is sent too, so its scores are recorded, though a fixed rule then keeps it private. These are never sent: a draft that took in other people's words or a restricted repository's content, a report a fixed rule finds a credential in, text written to instruct the model, personal details such as an email address or a Discord mention, the reporter's own name or username, the name of a repository a server restricts, a report you chose to file privately up front, or one labelled Security. A report to a project that does not post publicly is not sent.

## Pausing and Resuming

### Pause the Interview

**Method 1: Chat keyword**
```
You: pause
Bot: 💾 Draft Saved! Your draft has been saved. You can:
     • /report resume - Continue where you left off
     • /report preview - See your current draft
     • /report abandon - Delete this draft
```

**Method 2: Slash command**
```
/report pause
```

**Method 3: Button**
Say "done" to see the preview, then click **Save Draft**.

### Resume Later
```
/report resume
```
Shows your draft and what's still needed.

### Other Keywords That Work
| Say This | What Happens |
|----------|--------------|
| `pause` or `save for later` | Saves draft, shows resume instructions |
| `preview` | Shows current draft without submitting |
| `done`, `submit`, `file it` | Shows submit preview with buttons |
| `cancel` or `abandon` | Deletes the draft |

## Managing Drafts

### List Your Drafts
```
/report drafts
```

### Preview Current Draft
```
/report preview
```

### Delete a Draft
```
/report abandon
```
Or with a specific draft ID:
```
/report abandon draft_id:123
```

## Attaching Files

Attach images or files at any point during the interview:

```
You: Here's what I see [attach screenshot.png]
Bot: (reacts with 📎 and saves the file to your draft)
```

**Supported formats:**
- Images: PNG, JPEG, GIF, WebP (max 20MB)
- Documents: PDF, text files, code files (max 10MB)

Files you attach are added to the filed issue as they are. (`/report project` also adds an AI description of a screenshot.)

## Interview Commands Reference

| Command | Description |
|---------|-------------|
| `/report start <category> [project]` | Begin a new interview |
| `/report resume` | Continue your active draft |
| `/report preview` | Show current draft state |
| `/report pause` | Save draft and pause |
| `/report drafts` | List your saved drafts |
| `/report abandon [draft_id]` | Delete a draft |
| `/report from-thread [thread] <project>` | Convert thread to issue (moderator) |

## Tips for Effective Interviews

### Be Conversational
You don't need to format anything special. Just describe:
```
You: So I was trying to search for my friend's username and it just
     showed nothing. I tried different variations of the name but
     same result. This worked fine last week.
```

### One Issue Per Interview
Don't combine multiple bugs. If you discover a second issue:
```
You: Actually that's a separate issue. Let me finish this one first.
     [complete current report]

/report start category:Error
You: Now for the other issue...
```

### Attach Early
If you have a screenshot, attach it with your first message:
```
You: The button is misaligned [attach screenshot]
```

### Use Keywords for Precision
If the AI misunderstands something:
```
You: title: The exact title I want
     description: My specific description here
```

## Thread-to-Issue Conversion (Moderators)

Convert an existing discussion thread into a structured report:

```
/report from-thread thread:#bug-discussion project:ChatMaster
```

The bot:
1. Reads the thread history
2. Synthesizes key points
3. Credits all contributors
4. Creates a structured GitHub issue, always in the private repository for a project that posts publicly

## Auto-Save Behavior

Your interview progress is **automatically saved** as you chat. If you:
- Close Discord
- Get disconnected
- Walk away

Your draft is preserved. Use `/report resume` to continue.

## Comparison: Interview vs Quick Report

| Feature | Interview Mode | Quick Report |
|---------|---------------|--------------|
| **Messages** | Multiple back-and-forth | Single message |
| **AI Guidance** | Asks follow-up questions | Extracts from your message |
| **File Attachments** | Add anytime during chat | Describe in text |
| **Pause/Resume** | Yes, draft saved | No draft |
| **Best For** | Complex issues, uncertain users | Quick, clear reports |

**Quick Report Example:**
```
@ChatMaster quick error for CM. Login fails. Clicking login does nothing.
```

**Interview Example:**
```
/report start category:Error project:ChatMaster
[multi-message conversation]
```

## Troubleshooting

### "No active draft found"
You don't have an interview in progress. Start one:
```
/report start category:Error
```

### Bot doesn't respond to my messages
Make sure you:
- Started with `/report start` or accepted the interview offer
- Are in the same server where you started
- Mention the bot if continuing a paused interview

### Draft has wrong information
Just correct it in your next message:
```
You: Actually the title should be "Search fails for special characters"
```

Or use the keyword:
```
You: title: Search fails for special characters
```

### Want to start over
```
/report abandon
/report start category:Error
```

---

*See also: [AI Report User Guide](AI_Report_User_Guide.md) for quick single-message reports*

*Last Updated: 2026-01-31*
