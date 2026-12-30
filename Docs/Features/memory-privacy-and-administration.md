# Memory, Privacy & Administration

## Overview

ChatMaster remembers context across conversations, respects your privacy with GDPR-compliant data controls, and provides comprehensive administration tools for server owners. Whether you want the bot to remember your preferred name, need to download a copy of your data, or manage AI usage across your server, these features have you covered.

---

## Features

### AI Memory System

ChatMaster can remember things about you across conversations. When you tell the bot your name, pronouns, or other preferences, it stores that information and uses it in future interactions so you do not have to repeat yourself.

**How memories work:**

When you say something like "remember to call me Alex" or "remember my pronouns are they/them," the bot saves that preference permanently. The next time you chat, it already knows how to address you. The bot only stores a preference when you explicitly ask it to remember -- simply mentioning your name in conversation will not trigger automatic storage.

You can also ask the bot what it knows about you at any time:

```
@ChatMaster What do you know about me?
@ChatMaster What should you call me?
```

**Managing your memories:**

Use `/memory list` to see everything the bot has stored about you:

```
/memory list
```

Each preference is shown with an ID number, the preference type (such as "name" or "pronouns"), the stored value, and when it was last updated.

To remove a specific preference, use `/memory delete` with the ID shown in your list:

```
/memory delete memory_id:42
```

To download all your stored preferences as a file, use `/memory export`:

```
/memory export
/memory export format:json
/memory export format:text
```

This exports your preferences in either JSON (machine-readable) or plain text format.

---

### Context Intelligence

Beyond explicit preferences, ChatMaster uses a Context Intelligence system to recall relevant parts of your past conversations and provide more natural, human-like responses.

**How it works:**

When you reference something from a previous conversation -- for example, "remember when we talked about that Python project?" -- the bot detects the reference, searches through your conversation history, and retrieves the relevant context. It then uses that context naturally in its response without awkwardly announcing "as we discussed previously."

The system detects references in several ways:
- **Explicit references** such as "remember when," "you said," or "we talked about"
- **Implicit references** such as "that thing" or "like before"
- **Topic continuation** such as "back to" or "so about"

**Preference learning:**

The bot learns your preferences over time within each conversation session. It injects your stored preferences (like your preferred name) at the right moments -- at the start of a new conversation, when you say goodbye, and periodically during longer chats. This keeps interactions feeling natural rather than robotic.

---

### Chat History & Export

You can download your conversation history from any channel where you have chatted with the bot.

**Exporting chat history:**

```
/chat_export
/chat_export limit:1000
/chat_export format:html
/chat_export limit:500 format:markdown
```

| Parameter | Description | Default |
|-----------|-------------|---------|
| `limit` | Maximum number of messages to include (1-2000) | 500 |
| `format` | File format: `html`, `markdown`, or `json` | html |

**Format options:**
- **HTML** (default): A styled, readable webpage with timestamps, user names, and color-coded messages. Best for reading in a browser.
- **Markdown**: Plain text with formatting. Good for archiving or pasting into documents.
- **JSON**: Machine-readable data format. Useful for analysis or importing into other tools.

The export covers everyone's messages in the channel. A message built from a private repository you cannot read shows `[Hidden: built from a private repository you cannot read]` instead.

**Viewing your AI usage:**

Use `/llm stats` to see a summary of your AI chatbot usage:

```
/llm stats
```

This shows your total number of conversations and replies.

---

### Privacy Controls (GDPR Compliant)

ChatMaster takes your privacy seriously. The bot complies with GDPR, CCPA, and other international privacy regulations. You have full control over your data at all times.

#### View the Privacy Policy

```
/privacy info
```

This command shows you a detailed overview of:
- **What data is collected**: Conversation messages, command usage logs, user profiles (location, plans), and safety/compliance events (anonymized after 7 days)
- **How long data is kept**: Messages are automatically deleted after 30 days. Session logs are deleted after 30 days. Crisis events are anonymized after 7 days. User profiles are kept while you use the service.
- **Your rights**: You can access, export, delete, or opt out of data collection at any time
- **Security measures**: All data is encrypted at rest and in transit. Your data is never sold or shared with third parties.

#### Export Your Data

```
/privacy export
```

Downloads all your personal data in JSON format. The export includes:
- Your profile information (location, settings)
- Recent conversation messages (last 500)
- Active keys and capabilities
- Timestamps for all data

The file is sent privately -- only you can see it.

#### Delete Your Data

```
/privacy delete
```

Deletes your personal data from the bot's stored data. This includes:
- All conversation messages
- All session history
- Command usage logs
- Your profile information
- Plans and away status

The deleted text is overwritten in the database at once; a nightly cleanup then clears what is left (search index entries and copies in the database's write log), normally that night, at the bot's next start if it was offline, or on a later night if the database is busy. Messages you posted in Discord channels are not deleted by this command.

**This action cannot be undone.** After deletion, you can continue using ChatMaster, and new data will be stored according to the privacy policy. Use this command if you want a fresh start or are leaving the service.

#### View Safety & Compliance Measures

```
/privacy compliance
```

Shows a comprehensive overview of all active safety features and legal compliance:
- **AI Disclosure**: You are always notified when chatting with an AI
- **Crisis Detection**: Automatic detection of crisis situations with resources (988 Suicide & Crisis Lifeline)
- **Health Safety**: Blocks medical impersonation (California AB-489 compliant)
- **Multi-Language Support**: Safety features work in English, Spanish, French, German, and Portuguese
- **Legal Compliance**: GDPR (EU), CCPA/CPRA (California), UK GDPR, SB-243, LGPD, PIPEDA, and PDPA

**Data retention schedule:**
| Data Type | Retention Period |
|-----------|-----------------|
| Conversation messages | 30 days, then auto-deleted |
| Session logs | 30 days, then auto-deleted |
| Crisis/safety events | 7 days, then anonymized |
| User profiles | Kept while you use the service |
| Automated cleanup | Runs every 24 hours |

For privacy questions or concerns, contact the Data Protection Officer for your server. If the server's admins have set one, `/privacy info` shows the address.

---

### Administration Commands

The following commands are available to server administrators and moderators. Regular users do not have access to these features.

#### Channel Management

Control where the bot is active in your server.

**Exclude a channel** (prevent the bot from responding to mentions):

```
/channel exclude
```

Run this in the channel you want to silence. The bot will stop responding to mentions in that channel.

**Re-include a channel** (allow the bot to respond again):

```
/channel include
```

**See which channels are excluded:**

```
/channel list_excluded
```

**See which channels are active** (organized by category):

```
/channel list_included
```

---

#### Server Broadcasting

Send important announcements to all online users using the classic Unix-style wall command:

```
/wall message:"Server maintenance in 10 minutes -- please save your work!"
```

This requires the Manage Roles permission.

---

#### LLM Monitoring (Admin/Moderator)

Moderators and administrators have additional tools for monitoring AI usage across the server.

**Server-wide AI statistics:**

```
/llm stats
```

When used by a moderator or admin without specifying a user, this shows a global summary including total conversations, total replies, and the top 10 most active AI users.

**Inspect a specific user's stats:**

```
/llm stats user:@someone
```

**Review a user's conversation history:**

```
/llm history user:@someone
/llm history user:@someone limit:100
/llm history user:@someone start:2026-01-01 end:2026-01-31
```

This displays recent AI conversations for the specified user with timestamps, channels, and message previews. Each entry includes a jump link to the original message in Discord.

| Parameter | Description | Default |
|-----------|-------------|---------|
| `user` | The member whose history you want to view | Required |
| `limit` | Maximum messages to show (5-200) | 50 |
| `start` | Start date filter (YYYY-MM-DD) | None |
| `end` | End date filter (YYYY-MM-DD) | None |

**Export conversation history:**

```
/llm export user:@someone
```

Downloads conversation history as a CSV file for record-keeping or analysis.

**Replies built from private repositories:** when a member's conversation read a private (restricted) repository, the bot's replies in that conversation, and the member's own later messages there (which may quote them), are marked. `/llm history`, `/llm export` and `/chat_export` show a marked message (other than your own) only to a bot admin, or to a viewer who holds a current grant on every repository it names, at the same level or higher, given to them directly or to one of their roles. A channel grant does not count here. Anyone else sees `[Hidden: built from a private repository you cannot read]` in its place, with the time, channel and role kept. The number hidden is recorded with the audit-log entry. A reply is also marked when an earlier marked reply was read back into its conversation, for example by memory recall or a history search. In a shared conversation, such as a thread, every member's later replies carry the marks of what anyone in it read, because those replies may quote it. Replies stored before this check existed (before the release that added it) carry no mark and are shown as before. When a recall falls back to the channel's Discord messages, the bot's own earlier answers are left out, because Discord keeps no record of which private repositories they drew on. A repository that has since been made public still needs a grant, because an old reply may quote a revision that was never published. With group context on, messages from a conversation that read a private repository are never shown to the other members of the channel. Semantic recall and the semantic channel search never bring a marked message into another member's conversation, and in direct messages they search only your own messages. In a multi-personality conversation, a message from a member whose conversation read a private repository marks the replies that follow, so they are hidden the same way.

---

#### News Management

Create, edit, and manage server news items that users can view with `/news view`.

**Create or edit a news item:**

```
/news edit
/news edit news_id:1
```

This opens a form where you can enter a title, body, author name, and choose whether to pin the item. When editing, provide the news ID to update an existing item.

**Delete a news item:**

```
/news delete news_id:2
```

**List all news items:**

```
/news list
```

---

#### Data Administration

Administrative tools for managing server-wide data.

**View server data statistics:**

```
/data_admin guild_stats
```

Shows counts of records stored for your server across all major data tables, including user profiles, LLM messages, bot interactions, BBS stats, and memories.

**Export all server data:**

```
/data_admin export_guild
```

Downloads all data associated with your server as a JSON file. Useful for backups or server migration.

---

## Common Questions

**Q: How do I make the bot remember my name?**
A: Say "remember to call me [your name]" in a conversation with the bot. For example: "@ChatMaster remember to call me Alex." The bot will store that preference and use it going forward. You can verify with `/memory list`.

**Q: Does the bot read all my messages?**
A: No. The bot only reads messages where it is directly mentioned or messages sent to it in DMs. It does not monitor or store messages from general channel conversation.

**Q: How long are my conversations stored?**
A: Conversation messages are automatically deleted after 30 days. An automated cleanup process runs every 24 hours to enforce this.

**Q: Can I delete my data without leaving the server?**
A: Yes. Use `/privacy delete` to remove your data from the bot's stored data. You can continue using ChatMaster afterward -- the bot will simply start fresh with no history for you.

**Q: Who can see my data?**
A: Your conversation data is private. Moderators and administrators can view AI conversation history using `/llm history`, but your `/privacy export` and `/memory list` results are only visible to you (sent as ephemeral messages that only you can see).

**Q: What data is included in a privacy export?**
A: The `/privacy export` command includes your profile information, recent conversation messages (up to 500), active keys, and timestamps. The file is sent privately to you in JSON format.

**Q: Can the bot remember things from other servers?**
A: Preferences are stored per server. If you use ChatMaster on multiple servers, each server has its own separate set of preferences and memories.

**Q: How do I stop the bot from responding in a specific channel?**
A: Server administrators can use `/channel exclude` in any channel to prevent the bot from responding there. Use `/channel include` to re-enable it.

**Q: What happens to my data if the bot detects a crisis situation?**
A: Crisis and safety events are anonymized after 7 days. Personal details are removed, and only anonymized records are retained for compliance purposes.

**Q: How do I contact someone about my privacy?**
A: Run `/privacy info`. If the server's admins have set a Data Protection Officer contact, it is shown there.

---

*ChatMaster is developed by Chameleon Labs. Join us at https://discord.gg/chameleonlabs*
