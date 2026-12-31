# ChatMaster Video Script - User Features

**Target Duration:** 20-25 minutes
**Audience:** All Discord server members
**Prerequisites:** Basic Discord usage knowledge

---

## INTRODUCTION (30 seconds)
**[Screen: ChatMaster server welcome screen]**

> "Welcome to ChatMaster - a Discord bot that brings the nostalgia of 1990s Bulletin Board Systems to your server. This video covers all features available to regular users. No special permissions needed!"

---

## SECTION 1: GETTING STARTED (2 minutes)

### 1.1 Basic Commands
**[Screen: General chat channel]**

> "Let's start with the basics."

**Commands to demonstrate:**
```
/ping
```
- Quick connectivity test
- `@ChatMaster ping` (or `ping` in a DM) gives the same "pong" without a model call

```
/help
```
- Show command overview with categories

```
/help command:bbs_post
```
- Detailed help for specific command

```
/help_inline
```
- Show full inline help overview in Discord
- Commands grouped by category and filtered by permissions

---

## SECTION 2: AI CHATBOT BASICS (4 minutes)

### 2.1 Starting a Conversation
**[Screen: Chat channel]**

> "The heart of ChatMaster is its AI assistant. Let's chat!"

**Demonstrate:**
```
@ChatMaster Hello! What can you do?
```
- Show bot responds with introduction

```
@ChatMaster What's the weather like in Paris?
```
- Show bot continues context

```
/hush
```
- Silence the bot

```
@ChatMaster Are you still there?
```
- Show bot responds again after being mentioned

### 2.2 File Attachments
**[Screen: Prepare files - image, PDF, code file]**

> "ChatMaster supports multimodal conversations with files."

**Commands to demonstrate:**
```
@ChatMaster What's in this image? [attach: screenshot.png]
```
- Show image analysis

```
@ChatMaster Explain what this code does [attach: script.py]
```
- Show code analysis

```
@ChatMaster Summarize this document [attach: report.pdf]
```
- Show PDF processing

```
@ChatMaster Compare these two files [attach: file1.py, file2.py]
```
- Show multi-file analysis

```
/attachments
```
- Show full attachment help guide

### 2.3 AI Features
**Commands to demonstrate:**
```
/quote
```
- Random AI-generated quote

```
/quote criteria:'Einstein about relativity'
```
- Specific quote request

```
/motd
```
- Show daily message

```
/claude
/claude enabled:off
/claude delay:0
```
- View or change your thinking messages (the short status line shown while the bot works)
- `delay` is the pause before the answer, 0-10 seconds
- Until you choose, the bot-wide default applies
- Level: user

**PETSCII pictures:** ask the bot to draw something "in PETSCII" (or Commodore 64 style), e.g. `@ChatMaster draw me a house in PETSCII`
- By default the bot draws a full Commodore 64 screen, 40 tiles wide and 25 rows, out of PETSCII tile emoji, posted after its reply in a few messages
- A small picture (up to 6 rows of 8 tiles) sits inline in the reply; any plain picture up to a full screen is posted as tiles
- Ask for colour, or for an image, and the picture is rendered as one image in the 16 Commodore 64 colours; so is a plain picture too large for tiles (`draw it 80x50`)
- Ask "make that picture colour" and it recolours the picture it just drew instead of drawing a new one
- Works in every server; a server's own `petscii_xx` emoji are used when an admin has installed them
- Level: user

```
/llm models_search pattern:claude*opus
```
- Find models by name, ignoring case; `*` matches anything, `^` and `$` anchor to the start and end
- Level: user

---

## SECTION 3: AI PERSONALITIES (4 minutes)

### 3.1 Exploring Personalities
**[Screen: Chat channel]**

> "ChatMaster has multiple AI personalities to chat with."

*Which personalities exist varies by server (admins create, edit and delete them). Use the names your demo server's `/be` list shows; `<name>` below is a placeholder.*

**Commands to demonstrate:**
```
/be
```
- Show the personalities this server has, numbered, with descriptions

### 3.2 Switching Personalities
**Commands to demonstrate:**
```
/be <name or number>
```
- Switch to one of the listed personalities

```
@ChatMaster Tell me about BBS systems
```
- Show how the chosen personality's tone differs

```
/be <another name or number>
```
- Switch to a second personality

```
@ChatMaster Remember the 90s internet?
```
- Compare the two responses

### 3.3 Viewing Personality Details
**Commands to demonstrate:**
```
/personality show personality:<name>
```
- Show complete personality configuration
- Explain system prompt, temperature, model settings

---

## SECTION 4: MULTI-LLM CONVERSATIONS (3 minutes)

### 4.1 Understanding Multi-LLM
**[Screen: Multi-LLM enabled channel]**

> "Have multiple AI personalities discuss topics together!"

**Commands to demonstrate:**
```
/multi_llm_guide
```
- Show comprehensive guide

```
/personalities
```
- Show personalities configured for this channel

### 4.2 Starting Group Conversations
**Demonstrate:**
```
@ChatMaster @<name> @<name> What are your thoughts on quantum computing?
```
- Show all three respond in turn

```
/multi_llm continue rounds:3
```
- Extend the conversation

```
/multi_llm stop
```
- Stop the conversation

---

## SECTION 5: AI MEMORY & HISTORY (3 minutes)

### 5.1 Memory Management
**[Screen: After some AI conversations]**

> "ChatMaster remembers things across conversations."

**Commands to demonstrate:**
```
/memory_list
```
- Show stored memories

```
/memory_list explicit_only:True
```
- Show only explicit memories

```
/memory_delete memory_id:123
```
- Remove specific memory

### 5.2 Exporting Data
**Commands to demonstrate:**
```
/memory_export format:html
```
- Export memories to HTML

```
/chat_export limit:500 format:markdown
```
- Export chat history (everyone's messages in the channel; messages built from a private repository you cannot read are hidden)

```
/llm_stats
```
- Show your AI usage statistics

---

## SECTION 6: BBS USER PROFILE (4 minutes)

### 6.1 Setting Up Your Profile
**[Screen: General channel]**

> "Create your BBS-style profile with location and plan."

**Commands to demonstrate:**
```
/bbs_set_location text:'San Francisco, CA'
```
- Set location

```
/bbs_where
```
- View your location

```
/plan status:'Working on Python automation scripts'
```
- Set your current activity

### 6.2 Profile Features
**Commands to demonstrate:**
```
/away message:'Out to lunch, back in 30 min'
```
- Set away status

```
/away
```
- Clear away status

```
/profile
```
- View your own profile

```
/profile user:@FriendName
```
- View another user's profile

### 6.3 Classic BBS Commands
**Commands to demonstrate:**
```
/finger user:@FriendName
```
- Detailed Unix-style user info

```
/who
```
- See who's online with locations, plans, away status

```
/plans
```
- View everyone's current plans

```
/stats
```
- Your statistics

```
/stats user:@FriendName
```
- View friend's stats

```
/time
```
- Server time, bot uptime and the ChatMaster version (user level). You can also ask the bot what version it runs

---

## SECTION 7: BBS COMMUNICATION (3 minutes)

### 7.1 Paging System
**[Screen: Chat channel with friend online]**

> "Classic BBS paging for quick notifications."

**Commands to demonstrate:**
```
/page user:@Friend message:'Hey, got a minute to talk?'
```
- Send a page

**[Switch to friend's view]**
- Show page notification received

```
/reply message:'Sure! What's up?'
```
- Quick reply

### 7.2 Direct Messaging
**Commands to demonstrate:**
```
/tell user:@Friend message:'Check out #announcements'
```
- Send direct message in channel

---

## SECTION 8: BBS BOARDS (3 minutes)

### 8.1 Posting to Boards
**[Screen: Board channel]**

> "Post titled messages like classic BBS forums."

**Commands to demonstrate:**
```
/bbs_post title:'Python Tips' body:'Here are my top 5 Python productivity tips...'
```
- Create titled post

```
/bbs_post title:'Meeting Notes' body:'Today we discussed...' channel:#project-updates
```
- Post to specific channel

### 8.2 Board Features
**Commands to demonstrate:**
```
/bbs_scan
```
- Show all boards

```
/bbs_scan board:#announcements
```
- Check specific board

```
/bbs_subscribe board:#announcements
```
- Subscribe to board notifications

```
/bbs_search keywords:'python automation'
```
- Search across boards

```
/bbs_unsubscribe board:#announcements
```
- Unsubscribe from notifications

---

## SECTION 9: NEWS & ANNOUNCEMENTS (1 minute)

**[Screen: General channel]**

> "Stay updated with server news."

**Commands to demonstrate:**
```
/news
```
- Show recent 5 items

```
/news count:10
```
- Show more items

---

## SECTION 10: PRIVATE CHANNELS (3 minutes)

### 10.1 Getting Access
**[Screen: Server channel list]**

> "Get your own private channel space."

**Commands to demonstrate:**
```
/toggleaccess
```
- Toggle access role visibility

```
/mychannel
```
- Jump to or create private channel

### 10.2 Inviting Others
**[Screen: Your private channel]**

**Commands to demonstrate:**
```
/invite_channel user:@Friend
```
- Directly grant access to friend

```
/invite_server
```
- Get ChatMaster server invite link (if applicable)

### 10.3 Key System Basics
**Commands to demonstrate:**
```
/keys
```
- Show your keys/capabilities

```
/channel_check_access channel:#vip-lounge
```
- Check if you can access protected channel

```
/join_channel channel:#vip-lounge
```
- Attempt to join (may need key from moderator)

---

## SECTION 11: REPORTS & FEEDBACK (2 minutes)

### 11.1 Submitting Reports
**[Screen: General channel]**

> "Report bugs or suggest features with built-in tracking."

**Commands to demonstrate:**
```
/report category:Error title:'Bot not responding' details:'When I mention the bot in #general, nothing happens'
```
- Submit bug report
- Show duplicate detection
- Point out the public note in the channel (title and link shown only for public repos)

```
/report category:Suggestion title:'Add dice notation help' details:'Would be great to have /roll show example dice notations'
```
- Submit feature suggestion

**Note:** *Show the duplicate matching interface if it appears*

```
/report project project:ImageAI category:Error title:'Crash' details:'...' visibility:Private
```
- Some projects post reports publicly in redacted form. Before anything is posted you see exactly what would go up (title, category, description and fields only: no name, user ID, server, attachments or screenshot links) and choose **Post publicly**, **File privately** or **Cancel**. Cancel keeps the report saved and posts nothing.
- `visibility:Private` skips the question. The **Security** label, attachments, DMs and anything that may contain personal or sensitive details are always filed privately.
- `/reports list by:me` also lists your public redacted issues, which carry no user ID.

```
@ChatMaster error for ChatMaster. The serch button does nothign.
```
- A report drafted in chat is proofread first: the preview fixes small spelling and grammar mistakes and says so. **Use my wording**, or typing `orig` while the preview is open, files your exact words.

### 11.2 Quick Feedback & Suggestions
**[Screen: General channel]**

> "Two fast shortcuts for reaching the ChameleonLabs team directly."

**Commands to demonstrate:**
```
/feedback text:The QS import flow takes too many clicks
```
- Send feedback about ChatMaster or any ChameleonLabs product
- AI routes it to the right team; preview and confirm before anything is sent
- Leave `text` empty to open a form instead

```
/suggest text:'Add CSV export' project:ImageAI
```
- Top-level alias for `/report suggest` — the report wizard preset to Suggestion
- Files a GitHub issue with the `enhancement` label via the project registry

### 11.3 Your Data and Privacy
**[Screen: General channel]**

> "See what the bot keeps about you, and delete it."

**Commands to demonstrate:**
```
/privacy info
/privacy delete
```
- `/privacy info` shows what is stored, how long it is kept, and how deleted messages are cleaned up: a nightly cleanup removes what is left of them in the database file
- `/privacy delete` removes your stored data, including the copies the bot makes at each start; messages you posted in Discord channels stay there

---

## SECTION 12: FUN & GAMES (2 minutes)

### 12.1 Dice Rolling
**[Screen: General or games channel]**

> "Classic BBS door game features!"

**Commands to demonstrate:**
```
/roll dice:1d6
```
- Simple six-sided die

```
/roll dice:2d20
```
- Two twenty-sided dice

```
/roll dice:3d6+5
```
- Complex notation with modifier

```
/roll dice:4d10-2
```
- Another complex example

### 12.2 Magic 8-Ball
**Commands to demonstrate:**
```
/eightball question:'Will I finish this project today?'
```
- Classic Magic 8-Ball responses

```
/eightball question:'Should I learn Rust?'
```
- Another question

---

## CONCLUSION (30 seconds)
**[Screen: Server overview]**

> "You've now explored all the user features of ChatMaster! From AI conversations with personality and file attachments, to classic BBS features like profiles, paging, and boards, ChatMaster brings retro computing culture to modern Discord. Have fun exploring!"

**[End screen with links]**
- Documentation: Link to docs
- GitHub: Repository link
- Discord: Support server invite
- See also: Admin/Moderator Features video

---

## FILMING NOTES

**Pacing:**
- Slightly slower pace than admin video
- Allow viewers to see command syntax clearly
- Show results for 3-4 seconds each

**Screen Setup:**
- 1920x1080 resolution
- Discord in light mode for visibility
- 110-120% zoom for readability
- Clean channel sidebar (minimize DMs)

**Demonstration Tips:**
- Use a test server with sample data
- Have files prepared for attachment demos
- Use real-looking example data (not "test test test")
- Show both successful and unsuccessful outcomes where relevant

**Voice Notes:**
- Friendly, approachable tone
- Explain concepts, not just commands
- Connect to BBS nostalgia where appropriate
- Emphasize fun and community features

**Post-Production:**
- Add command text overlays
- Highlight important UI elements
- Add chapter markers
- Include captions
- Retro-style transitions between sections (optional)

---

## CHAPTER MARKERS (for YouTube description)

```
0:00 - Introduction
0:30 - Getting Started
2:30 - AI Chatbot Basics & File Attachments
6:30 - AI Personalities
10:30 - Multi-LLM Conversations
13:30 - AI Memory & History
16:30 - BBS User Profile & Classic Commands
20:30 - BBS Communication (Paging & Messaging)
23:30 - BBS Boards System
26:30 - News & Announcements
27:30 - Private Channels & Key System
30:30 - Reports & Feedback
32:30 - Fun & Games
34:30 - Conclusion
```

---

## BONUS CONTENT IDEAS

**Quick Tips Segment (2 min):**
- How to organize your workspace
- Best practices for AI conversations
- Creative uses of personalities
- How to make great board posts

**Troubleshooting Common Issues:**
- Bot not responding? Check channel exclusions
- Can't access private area? Use /toggleaccess
- Memory not working? Check retention settings
- Files not uploading? Check size limits

**Easter Eggs & Hidden Features:**
- Special personality interactions
- Command aliases
- Advanced search operators
- Keyboard shortcuts (if any)
