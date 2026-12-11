# BBS Social Features

## Overview

ChatMaster brings the nostalgia of 1990s Bulletin Board Systems to Discord. If you remember dialing into a BBS to check who was online, read message boards, or leave a `.plan` file for your friends to find, these features will feel like coming home. Everything here works through Discord slash commands -- no phone line required.

These commands mimic classic BBS interactions: user profiles, paging, messaging, boards, and more. They are available to all users on the server, no special permissions needed.

---

## Features

### User Profiles

Every user on the server has a BBS-style profile that shows your info at a glance.

- **`/profile`** -- View your own profile, including your username, join date, roles, location, plan, away status, chat statistics, streak, and badges.
- **`/profile user:@Name`** -- View another member's profile to see what they're up to.
- **`/finger user:@Name`** -- The classic Unix/BBS `finger` command. Shows detailed information about a user: their online status, username, join date, account age, location, plan, away status, and current Discord activity. If you finger the bot itself, it shows its own feature list.

**Tip:** Your profile is richer when you set a location and plan. See the sections below to fill those in.

---

### Location & Status

Set where you are and what you're doing, just like updating your BBS profile in the old days.

- **`/bbs location text:'Seattle, WA'`** -- Save your location. This appears in your profile, your `/finger` output, and next to your name in `/who`. Locations are limited to 80 characters.
- **`/bbs where`** -- Check your own stored location.
- **`/bbs where user:@Name`** -- See where another user has set their location.
- **`/plan status:'Working on the mesh generator'`** -- Set your current activity, like a Unix `.plan` file. This shows up in `/who`, `/finger`, and `/profile`. Plans are limited to 200 characters.
- **`/plans`** -- See what everyone on the server is currently working on. Displays up to 20 active plans.
- **`/away message:'At lunch, back in 30 min'`** -- Mark yourself as away with a custom message. Other users will see your away status in `/who` and `/finger`.
- **`/away`** -- Clear your away status when you return. The bot will greet you with "Welcome back!"

---

### Who's Online

- **`/who`** -- The classic BBS "Who's Online" list. Shows all currently online members with their status indicator (green for online, yellow for idle, red for do-not-disturb), location, away status, and current plan. The ChatMaster bot appears at the top of the list, followed by up to 25 human members sorted alphabetically.

This is one of the most satisfying BBS throwbacks -- a quick scan to see who's around and what they're up to, just like the old days.

---

### Paging & Messaging

Classic BBS communication tools, from quick pages to private whispers.

#### Page & Reply
- **`/page user:@Friend message:'Hey, got a minute?'`** -- Send a page notification to another user. The page appears publicly in the channel with their mention, so they get notified. Think of it as tapping someone on the shoulder.
- **`/reply message:'Sure, give me 5 minutes'`** -- Quick reply to the last person who paged you. No need to remember who it was -- the bot tracks that for you.

#### Tell
- **`/tell user:@Friend message:'Check out #announcements'`** -- Send a message to another user in the channel. This posts publicly with the recipient mentioned so they see it.

#### Whisper (Private Messages)
- **`/whisper user:@Friend message:'This is just between us'`** -- Send a truly private message through the bot's whisper queue. The message is delivered directly to the recipient's DMs. Only you and the recipient can see it.
- **`/whisper user:@ChatMaster message:'Tell me a joke'`** -- You can also whisper to the bot itself for a private AI conversation. The bot responds with an ephemeral message only you can see.
- **`/whispers`** -- Read your received whisper history. Shows unread messages and marks them as read.
- **`/whispers mode:sent`** -- View whispers you have sent, including whether they have been read.

#### Wall (Moderator Only)
- **`/wall message:'Server maintenance in 10 minutes!'`** -- Broadcast a message to the entire server. This is a moderator-level command inspired by the Unix `wall` (write-all) command.

---

### BBS Posts

Post titled messages to channels, just like posting on a classic BBS message board.

- **`/bbs post title:'Python Tips' body:'Here are my top 5 productivity tips...'`** -- Create a titled post in the current channel. The title appears in bold above the message body.
- **`/bbs post title:'Meeting Notes' body:'Today we discussed...' channel:#project-updates`** -- Post to a specific channel instead of the current one.

**Note:** For cross-channel message searching, use the `/search` command, which lets you find messages across all accessible channels on the server.

---

### News & Announcements

Stay up to date with server-wide news, managed by your server admins.

- **`/news view`** -- View the 5 most recent news items posted by admins. Each item shows its title, content, author, and date.
- **`/news view count:10`** -- Show up to 10 news items if you want to catch up on more.

News items can be pinned by admins to stay at the top of the list. News management (creating, editing, deleting) is handled by server administrators using the `/news edit` and `/news delete` commands.

---

### Leaderboards & Contests

Compete with other server members through leaderboards and organized contests.

#### Leaderboards
- **`/bbs leaders`** -- Show the overall user leaderboard, ranking members by command usage.
- **`/bbs leaders type:commands`** -- See which commands are used the most.
- **`/bbs leaders type:channels`** -- See which channels are the most active.
- **`/bbs leaders type:bots`** -- See bot activity rankings.
- **`/bbs streaks`** -- View the daily streak leaderboard. Keep your streak alive by using commands every day.
- **`/bbs category group:games`** -- See the leaderboard for a specific command category (bbs, social, games, and more).
- **`/bbs badges`** -- View your earned achievement badges. Badges are awarded for milestones like 100 commands, 7-day streaks, and beyond.

**Note:** Admins and moderators are excluded from leaderboard rankings by default to keep competitions fair.

#### Contests
- **`/bbs contest_list`** -- See all active contests and goal quests running on the server.
- **`/bbs contest_view id:1`** -- View full details for a specific contest including rules, prizes, and current standings.
- **`/bbs contest_standing contest:'Weekly Challenge'`** -- Check your rank in a contest.
- **`/bbs contest_progress contest:'Command Master'`** -- Track your progress in goal-based contests.

**Contest Types:**
- **Traditional** -- The member with the most commands during the contest period wins.
- **Goal Quest (All)** -- First to use every user-level command wins automatically.
- **Goal Quest (Group)** -- First to complete all commands in a specific category (like social, games, or bbs).
- **Goal Quest (Count)** -- First to reach a target number of total commands wins.

---

### Miscellaneous

Classic BBS utilities and fun extras.

- **`/stats`** -- View your personal statistics: join date, account age, chat message count, bot reply count, current plan, streak, and badges.
- **`/stats user:@Name`** -- View another member's statistics.
- **`/time`** -- Show the current server time (UTC) and how long the bot has been running. A staple of every good BBS.
- **`/fortune`** -- Receive your daily fortune cookie. Each user gets one unique AI-generated fortune per day -- wise, witty, or whimsical. Come back tomorrow for a new one.
- **`/motd`** -- Display the Message of the Day. Generated daily with a retro BBS flavor, welcoming you to the server.
- **`/quote`** -- Get a random AI-generated quote.
- **`/quote criteria:'Einstein about relativity'`** -- Request a quote on a specific topic or in the style of a specific person.
- **`/options`** -- View or change your personal display settings. Currently supports `full_width` mode for leaderboard tables.

---

## Common Questions

**Q: Do I need any special permissions to use these commands?**
A: No. All the commands listed on this page are available to every member of the server. Only `/wall` requires moderator permissions.

**Q: What is a "plan" and why should I set one?**
A: The `.plan` file is a tradition from Unix and early BBS systems. Users would write a short note about what they were working on, and anyone who "fingered" them would see it. In ChatMaster, your plan shows up in `/who`, `/finger`, and `/profile`. It is a great way to let people know what you are up to.

**Q: How is `/whisper` different from `/tell` and `/page`?**
A: `/page` and `/tell` post messages publicly in the channel (with the recipient mentioned so they get notified). `/whisper` is fully private -- the message is delivered to the recipient's DMs and stored in a private queue. Only the sender and recipient ever see it.

**Q: Can I whisper to the bot?**
A: Yes. Use `/whisper user:@ChatMaster message:'your question'` and the bot will respond privately with an ephemeral message that only you can see.

**Q: How do daily fortunes and MOTD work?**
A: Both are generated by the AI once per day. Your fortune is unique to you -- each user gets their own. The Message of the Day is shared across the server and refreshes daily.

**Q: Are admins and moderators included in leaderboard rankings?**
A: By default, no. Admin and moderator activity is excluded from leaderboard rankings to keep contests fair for regular members. Admins can choose to include themselves with the `include_admins:True` option.

**Q: What happened to `/bbs scan`, `/bbs subscribe`, and `/bbs search`?**
A: These board-browsing commands have been replaced by the `/search` command, which provides cross-channel message searching across the entire server. Use `/search query:'your search terms'` to find messages.

**Q: How do streaks work?**
A: Use any ChatMaster command each day to keep your streak alive. Your current streak and longest streak are tracked and displayed in your profile and on the streak leaderboard. Badges are awarded at milestones like 7 days, 30 days, and beyond.

---

*ChatMaster is developed by [Chameleon Labs](https://discord.gg/chameleonlabs). For the full command reference, use `/help` or visit [docs.chameleonlabs.ai](https://docs.chameleonlabs.ai).*
