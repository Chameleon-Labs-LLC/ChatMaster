# ChatMaster Features

> A Discord bot combining retro BBS features, AI chatbot capabilities, and community management tools.

## Core Features

### AI Chatbot
- **Multi-Provider LLM Support** - Chat with GPT-5, Claude 4.5, Gemini 3, and more through a unified interface
- **AI Personalities** - Switch between different AI personas with unique speaking styles
- **Multi-LLM Conversations** - Get responses from multiple AI models simultaneously
- **Extended Thinking Mode** - Request deeper reasoning with natural phrases like "think deeply"
- **File Understanding** - Attach images, PDFs, and code files for the AI to analyze
- **Web Search** - Personalities can search the web for current information

### BBS Social Commands
- **User Presence** - See who's online with `/who` and detailed profiles with `/finger`
- **Location Tracking** - Set and display BBS-style locations
- **Messaging** - Page users, whisper privately, or broadcast to all online
- **Activity Plans** - Share what you're working on with `/plan`

### Community Management
- **Private Channels** - Create and manage personal channels with access control
- **Key-Based Access** - Grant temporary or permanent access keys to users
- **Self-Assignable Roles** - Let users join roles without moderator intervention
- **Contests & Leaderboards** - Run engagement contests with goal tracking
- **Polls** - Create single, multiple, or ranked-choice polls with image support

### Developer Tools
- **Repository Indexing** - Index GitHub repos for AI-powered code search
- **GitHub Issue Reporting** - Create issues directly from Discord with screenshot support

### Moderation
- **Anti-Spam / Anti-Raid Protection** - Automatically detect and mitigate coordinated spam and raid attacks with one-click banning

## Getting Started

### Talk to the AI
Mention @ChatMaster in any message to start a conversation:
```
@ChatMaster What's the best way to learn Python?
```

### Attach Files
Upload images, PDFs, or code files when mentioning the bot:
```
@ChatMaster [attach image] What's wrong with this screenshot?
```

### Switch Personalities
```
/be                    # List the personalities this server has
/be <name or number>   # Use one of them (e.g. /be Claude, if your server has it)
```

### Enable Extended Thinking
Include thinking phrases in your message:
```
@ChatMaster think deeply about this architecture problem...
@ChatMaster ultrathink - solve this complex math problem
```

## Feature Details

### AI Chatbot System

The chatbot responds when @mentioned or in DMs. It maintains conversation context per channel and supports multimodal inputs.

- Attach images (PNG, JPEG, GIF, WebP) up to 20MB
- Attach PDFs up to 10MB for document analysis
- Attach code files (.py, .js, .ts, etc.) for code review
- Rate limiting protects against abuse
- Conversation history tracked per session

**Web Search**: Some personalities can search the web. Supported providers:
- Claude Native Google Search (ToS compliant)
- OpenAI Native Search (ToS compliant)

**Retro flair**: now and then (about one reply in seven by default) a chat reply
ends with a retro computing emoji such as 💾, 🕹️ or 📟. Never in reports, after a
code block, or where the reply already ends in an emoji. Set by
`llm.retro_flair_probability` (0 turns it off).

**Response Actions (react instead of echo)**: When someone the bot is chatting
with sends a message that isn't a question or request (a joke, an aside, a lone
word), the bot no longer replies with text — it adds a fitting emoji reaction to
the message, or stays silent. Configured by `llm.enable_response_actions`
(default on). The bot never repeats a user's message back to them.

Moderation note: the emoji is chosen by the LLM, so users can try to talk the
bot into unfitting reactions the same way they can steer its text replies —
reactions carry the same trust level as any other bot output. Structured flows
(bug-report interviews) always get a text reply; reactions are never used there.

### Multi-LLM Conversations

Configure channels where multiple AI personas discuss topics together:
```
/multi_llm add personality:Claude      # Add Claude to the channel
/multi_llm add personality:GPT         # Add GPT to the channel
/personalities                         # See who's available
/continue rounds:3                     # Continue the discussion
```

### Extended Thinking Modes

Supported models include reasoning capabilities. Trigger them naturally:

| Phrase | Effect |
|--------|--------|
| "ultrathink", "go all out" | Maximum reasoning budget |
| "think deeply", "step by step" | High reasoning |
| "analyze", "reason about" | Medium reasoning |
| "quick think" | Minimal reasoning |

### BBS Features

Classic bulletin board system commands:

| Command | Description |
|---------|-------------|
| `/who` | List online users |
| `/finger @user` | View detailed user info |
| `/bbs location NYC` | Set your location |
| `/bbs where @user` | Check someone's location |
| `/page @user` | Send a notification |
| `/plan Working on docs` | Share your activity |
| `/plans` | See everyone's activities |
| `/away BRB` | Set away status |

**PETSCII tiles.** Ask ChatMaster to draw something in PETSCII and it answers with a picture made of Commodore 64 graphic tiles. By default that is a full C64 screen (40 by 25 tiles) posted as emoji tiles, in a few messages after the reply; a small picture sits inline. Ask for colour, or for an image, and it is rendered as one image in the 16 C64 colours, at any size you name; a plain picture too large for tiles becomes an image too. Asking to colour a picture recolours the one it drew. It has its own copy of all 68 tiles and uses them in any server. Admins can also add tiles to their server so members can use them: `/bbs_admin petscii_install codes:a0-af` shows the tiles, their names and the emoji slots they use, and creates nothing until you press Install. `/bbs_admin petscii_list` shows what the server has.

### Contests & Achievements

**Contest Types:**
- Traditional - Most commands during the period wins
- First to ALL - Complete all user commands
- First to Group - Complete a command category
- First to Count - Reach N total commands

**Leaderboards:**
```
/bbs leaders            # Overall leaderboard
/bbs leaders type:weekly  # Weekly rankings
/bbs category group:games # Category leaderboard
/bbs streaks            # Daily streak rankings
/bbs badges             # View achievements
```

### Poll System

Create polls with multiple voting methods:

**Poll Types:**
- Single choice (default)
- Multiple choice with max selections
- Ranked choice using Instant Runoff Voting

**Features:**
- Draft mode with publish workflow
- Per-option image attachments for photo contests
- Configurable result visibility
- Role-restricted voting

```
/poll create title:"Best logo?" type:ranked_choice
/poll add_image poll:1 option_number:1 image:[attach]
/poll publish poll:1
/vote poll:1 option:A rank:1
```

### Private Channels

Create personal spaces with controlled access:

```
/private create name:my-space     # Create your channel
/toggleaccess                     # Toggle private area visibility
/invite_channel @user             # Grant someone access
/uninvite_channel @user           # Revoke access
```

### Key-Based Permissions

Grant temporary capabilities to users:

```
/key grant @user vip uses:10 minutes:60  # 10 uses, 1 hour
/key grant @user beta                     # Unlimited until revoked
/key revoke @user vip                     # Remove access
/key mine                                 # View your keys
```

### Repository Indexing

Index GitHub repositories for AI-powered assistance:

```
/repo index owner/repo indexing_mode:full  # Full code access
/repo index owner/repo indexing_mode:docs_only  # Docs only
/repo list                                 # See indexed repos
```

Then ask the AI about the code:
```
@ChatMaster How does authentication work in owner/repo?
```

You can also use a repository's initials in capitals: with `ImageAI` indexed, "How does IAI resize images?" is understood as a question about ImageAI. Initials shared by two indexed repositories in the server are not used. A deployment can add other names for a repository in `config.yaml` (`repo_aliases`); by default "MA" and "Maestro" mean the Chameleon Labs website repository (CL), where Maestro lives. A word alias such as Maestro counts in any case.

**Security Features:**
- Trade secret filtering (redacts API keys, passwords)
- Per-user access control (none/filtered/full)
- Query audit logging
- Blocked credential queries

### GitHub Issue Reporting

Create issues directly from Discord:

```
/report project project:ImageAI category:error title:"Bug" details:"..."
/report user @user reason:Harassment
```

**AI-Powered Reports**: Describe issues naturally and the bot drafts a report:
```
@ChatMaster I found a bug in ImageAI where the video export fails...
```

**Issue caps and auto-investigation** (admin): every path that files a GitHub
issue from a report is capped per rolling 24 hours, by default 5 per user and
25 per server (DM reports have only the per-user cap). Over a cap, the report is
still saved, the user is told no GitHub issue was filed, and for a server
report the bot tries to DM admins who follow report alerts (no admin DM for a
DM report). Admins change the caps with
`/report_admin caps per_user:N per_server:N` (0 = unlimited), and turn automatic
investigation off for one project with
`/report_admin edit_repo name:ImageAI investigate:false`, which adds
`[skip-agent]` to the issues it files. The setting follows the GitHub repo: if
two project names point at the same repo, turning it off for either one affects
both.

### Anti-Spam / Anti-Raid Burst Protection

Automatically detects coordinated spam bursts (the same message posted to several
channels within ~1 second, or rapid-fire flooding of one channel), times the
offenders out for 7 days, deletes the burst, and posts a one-click **Ban all**
proposal to a moderation channel. The proposal shows when the timeout expires and
links to any other messages the accounts posted. Configure with
`/antispam status`, `/antispam enabled on|off`, and `/antispam channel #ch`.

If a burst is caught while no usable alert channel is set, the offenders are
still timed out and the burst deleted, and the incident is kept. Setting a
channel with `/antispam channel` posts those earlier incidents there (up to 10
per run) with the same **Ban all** and **Dismiss** buttons, and
`/antispam status` shows how many are waiting.

### Privacy Controls

GDPR-compliant data management:

```
/privacy info          # View privacy policy
/privacy export        # Download your data
/privacy delete        # Request data deletion
/privacy compliance    # View safety measures
```

### Cost Auditing

Every model call the bot makes is counted: tokens in and out, and an estimated cost from public list prices. No message content is stored with it.

- `/llm cost` shows totals for the server grouped by model, user, channel, feature or day, for the last 30 days or a date range
- `/llm cost_export` sends a CSV, as totals or one row per model call
- Open to bot admins, server administrators, and extra users (per server) and roles the bot owner lists in the configuration
- A model with no known price is shown as unpriced; its tokens are still counted
- The figures are a best-effort estimate: a few calls can go uncounted under heavy load, and a call made only from a button is counted without a member or server, and the report decision model (its own service, not a chat model) is not counted
- `/privacy delete` detaches your usage rows from you; the anonymous rows keep their time, server and model

## Configuration Options

| Option | Description | Default |
|--------|-------------|---------|
| `llm.model` | Default LLM model | gpt-4o |
| `llm.per_minute_limit` | Rate limit per user | 4 |
| `llm.enable_tools` | Enable tool calling | true |
| `discord.command_scope` | guild or global | guild |

## Supported Models

| Provider | Models | Features |
|----------|--------|----------|
| OpenAI | GPT-5, GPT-4.1, GPT-4o, o1/o3/o4 | Vision, extended thinking (o-series) |
| Anthropic | Claude 4.5 Opus/Sonnet, Claude 4, Claude 3.5 | Vision, extended thinking |
| Google | Gemini 3, Gemini 2.5/2.0, Gemini 1.5 | Vision, extended thinking |

## Supported File Types

**Images:** PNG, JPEG, GIF, WebP, BMP, TIFF (max 20MB)

**Documents:** PDF (max 10MB)

**Code/Text:** .py, .js, .ts, .json, .md, .txt, .csv, and more

## Help Commands

```
/help                    # Show links to online documentation
/help category:BBS       # Filter by category
/help_inline             # Show full inline help overview in Discord
```

---

*ChatMaster is developed by Chameleon Labs. Join us at https://discord.gg/chameleonlabs*
