# ChatMaster Video Script - Admin & Moderator Features

**Target Duration:** 15-20 minutes
**Audience:** Server administrators and moderators
**Prerequisites:** Appropriate Discord permissions on your server (see below)

> **Discord Permission Requirements:**
> - **Admin commands** require the **Administrator** permission on your Discord server.
> - **Moderator commands** require **Manage Roles** and/or **Manage Channels** permissions.
> - Available permissions vary by guild/server configuration. Contact your server owner if you need access.

---

## INTRODUCTION (30 seconds)
**[Screen: Discord Server Overview]**

> "Welcome to ChatMaster's admin and moderator features tour. This video covers all administrative commands for managing your BBS-style Discord server. Make sure you have Manage Roles and Manage Channels permissions to follow along."

---

## SECTION 1: MODERATION & ADMINISTRATION (3 minutes)

### 1.1 Channel Exclusion Management
**[Screen: Text channel with bot active]**

> "Let's start with channel management. Sometimes you want the bot silent in specific channels."

**Commands to demonstrate:**
```
/exclude_channel
```
- Show bot stops responding to mentions
- Try mentioning bot - no response

```
/include_channel
```
- Re-enable bot responses
- Mention bot - gets response

```
/list_excluded_channels
```
- Show all excluded channels

```
/list_included_channels
```
- Show all LLM-enabled channels organized by category

```
/channel group_context mode:on
```
- (Moderator) Two people chat in the channel; mention the bot and ask about what the other person said
- The bot follows the group conversation instead of treating each person separately
- `mode:off` turns it back off; `mode:status` shows the current state

**Note:** *Pause after each command to show the result*

---

### 1.2 Broadcasting Messages
**[Screen: General channel]**

> "Need to reach everyone? Use the wall command - a classic Unix-style broadcast."

**Commands to demonstrate:**
```
/wall message:'Server maintenance in 10 minutes - please save your work!'
```
- Show message appears prominently in channel
- Explain requires Manage Roles permission

### 1.2a Indexing a Private Repository (moderator; grant: bot administrator)
```
/repo index repo_url:owner/private-repo
```
- Nobody can search a private repository until access is granted, and the reply to `/repo index` says so under "Who can use it"
- A bot administrator who indexes it gets `full` access automatically; a grant they already have (for example `filtered`) is kept as it is
- A moderator who is not a bot administrator gets no access; a bot administrator grants it with `/repo access`

### 1.2b Granting Access to a Private Repository (bot administrator)
```
/repo access repo_url:owner/private-repo access_level:filtered user:@someone
/repo access repo_url:owner/private-repo access_level:full role:@Developers
/repo access repo_url:owner/private-repo access_level:filtered channel:#dev
/repo access repo_url:owner/private-repo access_level:none role:@Developers
```
- Choose exactly one target: `user`, `role` or `channel`
- A role grant covers every member who holds the role, checked each time they ask; a member who loses the role loses access
- A channel grant covers everyone who can post in that channel or its threads, and the bot's answers stay visible there
- `@everyone` cannot be granted; a role or channel is granted only in the server that indexed the repository
- When several grants apply, the highest level wins (`full` over `filtered`)
- `/repo status` shows how many users, roles and channels hold a grant, and sends a bot administrator the list privately

### 1.2b-i Reviewing Access to Private Repositories (bot administrator)
```
/repo audit
/repo audit repo_url:owner/private-repo user:@someone
/repo audit repo_url:owner/private-repo page:2
```
- Records each access decision on a private repository through the bot (info, file, search, symbols): allowed ✅ or denied 🚫, with the repository, the file or query, and the reason for a denial. ✅ means the bot was allowed to read it, not that the read itself succeeded
- Shows matching entries newest first, 10 per page; `page:2` and on reach older ones, and `limit` shows fewer per page
- Entries are kept when a repository's index is removed (`/repo remove`), and each records the repository it was written for, so `repo_url` still finds them, and a later index of another repository under the same entry does not take them over
- Public repositories are not recorded
- In a server it shows that server's entries; in a direct message, only global repositories' entries
- Level: bot administrator

### 1.2c Reviewing Spam Bursts Caught Without an Alert Channel (moderator)

**[SCREEN: Run `/antispam channel channel:#mod-alerts`]**

"If a spam burst was caught while no usable alert channel was set, the accounts were timed out but nobody saw a review message. Setting the alert channel with `/antispam channel` now posts those earlier incidents there, up to 10 per run, with the usual Ban and Dismiss buttons. `/antispam status` shows how many are still waiting."

- Dismiss lifts only the timeout that incident set. If a moderator or a newer incident has set a different timeout since, it is left in place and the message says so
- If Ban all or Dismiss cannot act on an account (for example, its role is above the bot's), the incident still closes and the message names the account, so you can finish by hand in Discord
- A review message the bot posted but did not manage to save is found in the channel's recent history and is not posted a second time
- If the alert channel is changed while earlier incidents are being posted, the rest go to the new channel
- Level: moderator

### 1.2d Suspicious Posters (moderator)

**[SCREEN: Run `/antispam suspicious state:on`]**

"Some accounts join, post 'looking for developers' or 'need a partner in the US' across channels and over days, and never answer anyone who asks for details. With suspicious-poster alerts on, the bot scores posts that look like recruiting or a business offer, or repeat an earlier post, with the decision model. A post that reads like a scam, comes from someone who never replies to anyone, or looks automated counts as an offense. The alert channel gets a notice with the post, links, the reasons and the offense count, plus Dismiss, Timeout and Kick buttons. The poster is never told."

```
/antispam suspicious state:on
/antispam suspicious_action action:timeout offenses:3 duration_hours:24
/antispam suspicious_action action:kick offenses:5
/antispam suspicious_action action:none
```
- Off by default; it needs an alert channel (`/antispam channel`) and a working decision model
- If the decision model's API key (`TYPESAFE_API_KEY`) is missing, the checks are off in every server; `/antispam status` says so
- Posts that pass the local check are sent to the decision model provider to be scored, the same service report visibility uses; most messages never leave the bot
- Alerts go only to an alert channel in the same server; an offense whose alert could not be posted does not count and never triggers an action
- The buttons need the matching permission: Timeout needs Moderate Members, Kick needs Kick Members. Dismiss stays available after an action, so a false positive can still be cleared
- `timeout` is temporary and ends on its own (at most 672 hours, 28 days); `kick` removes the member, who can rejoin with an invite; bans stay a moderator's decision
- An offense counts for 30 days; a dismissed flag does not count. Once a member is at the set number, each further offense acts again, so a kicked member who rejoins can be kicked on their next offense
- Turning on an automatic timeout or kick needs your own Moderate Members or Kick Members permission; any moderator can set it back to `none`
- "Never replies to anyone" counts only after the bot has watched the server for 24 hours since it started or alerts were turned on
- Bot owner settings in `config.yaml` (`anti_spam.suspicious_posters`): `enabled: false` turns the checks off in every server; `calls_per_hour` (default 60) caps decision-model calls per server in a rolling hour, and `0` means no limit. Posts past the cap are skipped, not queued. Each member can still trigger at most one call every 5 minutes
- Offense records are deleted after 90 days. They are moderation records, so `/privacy delete` does not remove them
- The same post is checked at most once a day; moderators, admins and trusted bots are never checked
- `/antispam status` shows the setting, and warns about a missing Kick Members permission when the action is kick

### 1.3 Rebuilding a Repository Index (moderator)
```
/repo index repo_url:owner/repo rebuild:True
```
- Re-clones the repository and rebuilds its index from the current content
- Use it when the Access field of `/repo status` (or `/repo index`) reads "Treated as private: the indexed commit is not public on GitHub" (the result the last visibility check recorded, for example after a force-push), or when a search or file read was refused with advice to rebuild

### 1.4 Adding PETSCII Tile Emoji (admin)
```
/bbs_admin petscii_install codes:a0-af
/bbs_admin petscii_install codes:0x7b $7D a9s mode:both
/bbs_admin petscii_list
```
- Adds Commodore 64 PETSCII graphic tiles to the server as custom emoji, named `petscii_a0`, `petscii_a9s` and so on
- Codes are hex, with or without `0x` or `$`, single or as ranges; `s` marks the lower case set; `all` takes every tile
- First shows a preview: the tiles, their names, anything skipped (not a graphic, a duplicate, already installed), and "Creates 12 emoji. This server has 31 of 50 static slots free." Nothing is created until you press **Install**
- If the request needs more slots than are free, only the first tiles that fit are created
- Needs the bot's **Create Expressions** permission; the bot never edits or deletes existing emoji
- Admins only (Administrator or Manage Expressions). ChatMaster draws with its own copy of every tile whether or not a server installs any

### 1.5 Restarting or Stopping the Bot (admin)
```
/admin_restart
/admin_fast_restart
/admin_shutdown
```
- `/admin_restart` saves state, closes connections and restarts; `/admin_fast_restart` restarts without the graceful steps; `/admin_shutdown` stops the bot
- Each replies first, then exits about two seconds later. Through the bot bridge it waits until the bridge has posted its reply (at most 10 seconds)
- Only one restart or shutdown runs at a time: while one is pending, another is refused with "A restart or shutdown is already in progress."
- A restart or shutdown that stalls is forced to finish after 30 seconds (a restart still restarts when the bot runs under its supervisor), so a stuck bot recovers without host access
- Admins only

---

## SECTION 2: KEY MANAGEMENT SYSTEM (4 minutes)

### 2.1 Understanding Keys
**[Screen: Show keys documentation or overview]**

> "ChatMaster uses a capability key system inspired by Major BBS. Keys grant temporary or permanent permissions to users."

### 2.2 Granting Keys
**[Screen: User profile visible]**

> "Let's grant some keys to a user."

**Commands to demonstrate:**
```
/key_grant user:@TestUser key:invite_all
```
- Explain: Permanent, unlimited uses

```
/key_grant user:@TestUser key:channel_invite uses:5 minutes:1440
```
- Explain: 5 uses, expires in 24 hours

```
/key_grant user:@TestUser key:noai
```
- Explain: Special key that denies LLM access

### 2.3 Listing and Revoking Keys
**Commands to demonstrate:**
```
/key_list user:@TestUser
```
- Show guild and global keys

```
/key_revoke user:@TestUser key:channel_invite
```
- Remove the temporary key

---

## SECTION 3: CHANNEL KEY PROTECTION (3 minutes)

### 3.1 Protecting Channels with Keys
**[Screen: Private or VIP channel]**

> "You can protect channels by requiring users to have specific keys."

**Commands to demonstrate:**
```
/channel_require_key channel:#vip-lounge key:vip_access
```
- Show channel is now protected

### 3.2 User Perspective
**[Screen: Switch to regular user view]**

```
/channel_check_access channel:#vip-lounge
```
- Show user doesn't have access

```
/join_channel channel:#vip-lounge
```
- Show failure without key

**[Switch back to admin]**
```
/key_grant user:@TestUser key:vip_access
```

**[Switch back to user]**
```
/join_channel channel:#vip-lounge
```
- Success! User can now access

### 3.3 Removing Protection
**[Screen: Admin view]**
```
/channel_remove_requirement channel:#vip-lounge
```
- Channel returns to normal permissions

---

## SECTION 4: REPORTS MANAGEMENT (3 minutes)

### 4.1 Viewing Reports
**[Screen: Show channel for reports]**

> "ChatMaster includes a built-in bug and feature tracking system."

**Commands to demonstrate:**
```
/reports_list
```
- Show all recent reports with stats

```
/reports_list category:Error status:Open
```
- Filter by category and status

```
/reports_list order:Newest
```
- Sort by different criteria

### 4.2 Exporting Reports
**Commands to demonstrate:**
```
/reports_doc
```
- Generate markdown document of all reports

```
/reports_doc category:Suggestion status:Open limit:50
```
- Filtered export

**Note:** *Show the generated document file*

### 4.3 GitHub Issue Caps and Auto-Investigation (Admin)
**Commands to demonstrate:**
```
/report_admin caps
/report_admin caps per_user:5 per_server:25
```
- View or set how many GitHub issues reports can file per 24 hours (0 = unlimited). Over a cap, the report is still saved and in a server the bot tries to DM admins who follow report alerts (`/reports alerts`). Reports sent in DMs have only the per-user cap.

```
/report_admin edit_repo name:ImageAI investigate:false
```
- Stop automatic investigation for one project: its new issues carry `[skip-agent]`. Project names that share the same GitHub repo are all affected.

```
/report_admin add_repo name:MyBot repo:your-org/your-bot public:True private_repo:your-org/your-bot-private
/report_admin edit_repo name:MyBot public:False
/report_admin edit_repo name:MyBot public:False private_repo:none
```
- Admin only. Mark a project public so reports may be posted there in redacted form after the reporter agrees; everything else goes to the private repository. `public:True` needs a `private_repo` (given now or already stored) that differs from the repo, ignoring case.
- Both repositories are checked against GitHub before anything is saved: the repo must be public and the private repo must be private. A refusal names the repository and the failed check, and nothing is stored. Setting `private_repo` without `public:True` is allowed, and the private repo is still checked. If someone else changes the same project while it is being checked, nothing is saved; run the command again. A change made while a report is being filed takes effect once that filing ends.
- `repo` and `private_repo` must be plain GitHub `owner/name` values: a full URL, a `.git` suffix or a `.`/`..` segment is refused, and the refusal does not repeat the value. Rows stored before this check are left as they are.
- Within one server, a repository cannot be one project's public repo and another project's `private_repo`. `add_repo` and `edit_repo` refuse a command that would set that up, in either direction, and name the other project. Two projects may share a private repo. A clash stored before this check is not removed; it is refused the next time either project's repo or visibility settings are changed.
- `public:False` stops redacted public posting and keeps the private repo, so every report then goes, in full, to the private repo. `private_repo:none` clears it, and is refused while the project is public; once it is cleared, full reports go to the main repo again, so the command is saved only when GitHub says the main repo is private (it is refused when GitHub says public or cannot be reached). The same check applies to turning `public` off on a project with no private repo, and to moving a project that had a private repo or was public to another repo without either. Moving a project that never had either is not checked, so its repo must be private. A public project moved while staying public needs the new repo to be public. An internal repository (every member of the enterprise can read it) is not accepted as private.
- `/report_admin remove_repo` on a project that is public or has a private repo, and moving such a project to another repo, are checked against GitHub for the old repo only when that would leave another route filing full reports into it unprotected, and nothing else still protects it: another project in this server with no protection of its own (named in the refusal), an enabled default report target with none of its own, or a plain project in another server (never named). They are then saved only when GitHub says the repo is private. A blocked route does not count; a disabled plain project still files and counts.
- A plain project (no private repo, not public) cannot be added for, or changed onto, a repository that another server has marked public or given a private repository. The refusal does not say which server; set a private repository for the project instead. Reports already decided for a protected project are never filed into a plain one: if the project loses its protection while a report is on its way, that report is saved and not posted.
- The bot never sends a full report to a repository that has a private repository configured for it in the same server. A project with no private repository files full reports into its main repository, so that repository must be private.
- Direct messages, and servers with no project of their own for a report, use the bot's `github_issues` settings and never inherit another server's private repository: when the server's own project for that repository gives it a private repository, the report goes there in full (this takes precedence when both are set); otherwise, when `github_issues.private_repo` is set, the report goes there in full; otherwise, if any server has marked that repository public or given it a private repository, such a report is saved and not posted to GitHub.
- A disabled project marked public files nothing on GitHub, also when another project or the `github_issues` fallback names its repository.
- Without a working decision model (the `decision_model:` settings and the `TYPESAFE_API_KEY` environment variable) every report to a public project files privately.

```
/report_admin list_repos
```
- Admin only, and only you see the reply. Lists each project with how it files full reports now, for the categories it lists: **public** (redacted posts; full reports in the private repository, named), **private-only** (full reports in the private repository, named), **plain** (full reports in the project's own repository) or **blocked** (its settings are not valid, or its repository is protected in another server, which is not named; reports are saved and not posted). A disabled public project shows "public (disabled: nothing is filed)". When a project takes its policy from another project of this server or the default report target on the same repository, the line says so and shows its own setting. Long lists come in several messages.
- Filings run one at a time up to GitHub's answer, each bounded: when GitHub does not answer in time (about 25 seconds per request, 60 seconds up to GitHub's answer), the report is saved and the reporter is told it may or may not have reached GitHub. Recording the link afterwards is not cut short.

---

## SECTION 5: ASSET MANAGEMENT (2 minutes)

### 5.1 Uploading Assets
**[Screen: Have ANSI art file ready]**

> "Assets are versioned files like ANSI art or SVG graphics that can be reused."

**Commands to demonstrate:**
```
/asset_upload name:rrose file:[attach rose.ans] type:ansi
```
- Upload first version

```
/asset_upload name:rrose file:[attach rose_v2.ans] type:ansi note:Fixed colors
```
- Upload new version with note

### 5.1a Playing ANSI Animations (moderators and ANSI key holders)
```
/bbs ansi_play file:[attach anim.ans]
/bbs ansi_play file:[attach anim.ans] seconds_per_frame:2
```
- The bot checks the file first and lists anything Discord can't show as drawn (lines that wrap on phones, bright or 256 colours, blinking, skipped codes), with Continue and Cancel buttons
- Each clear-screen or cursor-home code starts a frame; one message is edited once per frame, one a second or slower, and the last frame stays
- A frame over Discord's 2000-character message limit, more than 300 frames, or faster than one frame a second can't be played

### 5.2 Asset Information and Sending
**Commands to demonstrate:**
```
/asset_info name:rrose type:ansi
```
- Show version history with notes

```
/asset_send name:rrose type:ansi target:@TestUser
```
- Send asset to channel, optionally mention user

---

## SECTION 6: NEWS MANAGEMENT (2 minutes)

### 6.1 Creating News Items
**[Screen: General channel]**

> "Manage server announcements with the news system."

**Commands to demonstrate:**
```
/news_edit
```
- Modal opens for creating news
- Fill in: Title, Body, Author, Pinned (yes/no)
- Submit and show news ID

### 6.2 Editing and Deleting News
**Commands to demonstrate:**
```
/news_edit news_id:1
```
- Edit existing news item (only items posted in this server; another server's id answers "not found")

```
/news
```
- Show news as users see it

```
/news_delete news_id:2
```
- Remove a news item (only items posted in this server)

---

## SECTION 7: LLM MONITORING (3 minutes)

### 7.1 User LLM Statistics
**[Screen: User with chat history]**

> "Monitor AI usage across your server."

**Commands to demonstrate:**
```
/llm_stats
```
- Show global summary and top users

```
/llm_stats user:@TestUser
```
- Show specific user stats

### 7.2 LLM History
**Commands to demonstrate:**
```
/llm_history user:@TestUser limit:20
```
- View recent AI conversations

```
/llm_history user:@TestUser start:2025-01-01 end:2025-01-31
```
- Filter by date range
- A reply built from a private repository shows as `[Hidden: built from a private repository you cannot read]` unless you are a bot admin or hold a grant on that repository directly or through a role (moderator level; a channel grant does not count)

### 7.3 Exporting History
**Commands to demonstrate:**
```
/llm_history_csv user:@TestUser limit:1000
```
- Export to CSV file
- Show the file download

---

### 7.4 Cost Auditing
**Level:** bot admins, server administrators, and the users and roles listed
under `llm.cost_audit` in `config.yaml`.

**Commands to demonstrate:**
```
/llm cost
/llm cost group_by:user days:7
/llm cost_export detail:True days:7
```
- `/llm cost` shows token use and estimated cost for the server, grouped by
  model, user, channel, feature or day
- `/llm cost_export` sends the same as a CSV, as totals or one row per model
  call; no message content is included
- Costs are estimates from the providers' published list prices (from the
  ChameleonLabs model registry, refreshed daily); a model with no known
  price is shown as unpriced
- A bot admin can run either command in a DM to cover all servers
- Extra viewers are listed per server in `llm.cost_audit.viewer_user_ids`
  (`{server id: [user ids]}`); a plain list reaches every server the user
  shares with the bot
- A date the bot cannot read is refused with the format to use

## SECTION 8: MULTI-LLM CONFIGURATION (2 minutes)

### 8.1 Channel Configuration
**[Screen: Multi-LLM enabled channel]**

> "Configure multi-personality AI conversations."

**Commands to demonstrate:**
```
/multi_llm_list channel:#ai-chat
```
- Show configured personalities

```
/configure_channel max_rounds:5 compression_threshold:15
```
- Adjust conversation limits

### 8.2 Personality Management
**Level:** moderator/admin. **Who can change what:** a moderator can edit,
delete or restore only **this server's** personalities. Shared personalities,
which every server uses, can be changed only by the bot owner. A moderator who
picks a shared one in `/personality edit` is offered a **Copy to this server**
button, and then edits the server's copy. `/llm upgrade` follows the same rule.
`<name>` below is a personality this server owns.

**Personality models:** `/personality create` and `/personality edit` accept a
model only from OpenAI, Anthropic, or Google (a family ref such as
`anthropic/opus`, or a model from the autocomplete list). A model naming any
other provider, or containing a URL, is refused. A stored personality whose
model fails this rule chats on the bot's default model instead.

**Commands to demonstrate:**
```
/personality show personality:<name>
```
- View full personality details

```
/personality edit personality:<name> description:Grumpy BBS admin temperature:0.8
```
- Edit personality settings (this server's personalities only)

```
/personality edit personality:<shared name>
```
- Shows "not found, or not yours to edit" and the **Copy to this server** button

```
/personality delete personality:<name>
/personality restore personality_id:<ID from the delete message>
```
- Soft-delete and restore (this server's personalities only)

```
/personality show personality:<name>
```
- Verify changes

---

## SECTION 9: PRIVATE CHANNEL MANAGEMENT (1 minute)

### 9.1 Channel Ownership Transfer
**[Screen: Private channel]**

**Commands to demonstrate:**
```
/reclaim channel:#private-olduser new_owner:@NewUser
```
- Transfer channel ownership
- Show new owner gains full permissions

### 9.2 Default Private Category and Transfers (bot administrator, or Manage Channels / Administrator)
**Commands to demonstrate:**
```
/private category
/private set_category category:#Private
/private transfer channel:#private-olduser new_owner:@NewUser
```
- Show, then set, the category where new private channels are created; transfer a private channel's ownership
- Members without Manage Channels or Administrator (and not bot administrators) are refused with a message naming the permission, even where a server opened the command to them in Server Settings → Integrations

---

## SECTION 10: UTILITY COMMANDS (1 minute)

### 10.1 Help System
**Commands to demonstrate:**
```
/help
```
- Show links to online documentation at docs.chameleonlabs.ai

```
/help_inline
```
- Show full inline help overview in Discord

### 10.2 Tool Round Limit (Admin)
**Commands to demonstrate:**
```
/toolconfig
/toolconfig max_iterations:10
```
- Show the current limit on tool rounds per reply, then raise it
- Mention that replies and tool calls have no time limit; when the round limit is reached, ChatMaster answers from what its tools found so far

---

## CONCLUSION (30 seconds)
**[Screen: Server overview]**

> "You've now seen all the administrative features of ChatMaster. The key management system provides fine-grained access control, reports help track issues, and the LLM monitoring keeps your AI usage transparent. Check the user features video to see what your members experience."

**[End screen with links]**
- Documentation: Link to docs
- GitHub: Repository link
- Discord: Support server invite

---

## FILMING NOTES

**Pacing:**
- Keep transitions smooth
- Allow 2-3 seconds after each command execution
- Show results clearly before moving on

**Screen Setup:**
- Use 1920x1080 resolution
- Discord in light mode for better visibility
- Zoom to 110% for better text readability
- Close unnecessary channels/DMs

**Voice Notes:**
- Speak clearly and at moderate pace
- Emphasize command names
- Explain "why" not just "what"

**Post-Production:**
- Add command overlays for clarity
- Timestamp chapters in description
- Add captions for accessibility

---

## CHAPTER MARKERS (for YouTube description)

```
0:00 - Introduction
0:30 - Channel Management
3:30 - Key Management System
7:30 - Channel Key Protection
10:30 - Reports Management
13:30 - Asset Management
15:30 - News Management
17:30 - LLM Monitoring & History
20:30 - Multi-LLM Configuration
22:30 - Private Channel Management
23:30 - Utility Commands
24:30 - Conclusion
```

### Semantic search reindex (admin)
```
/semantic reindex
```
- Indexes this server's messages that have no search vector yet.
- If an admin pauses semantic search (`/semantic toggle enabled:false`) while it runs, the reindex stops before its next batch and replies that it stopped, with the count indexed so far.
