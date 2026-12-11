# Contests, Polls & Games

## Overview

ChatMaster includes engagement features inspired by classic BBS door games -- contests with leaderboards, flexible polls with multiple voting methods, and fun mini-games. Whether you are competing for the top spot on the leaderboard, casting your ranked-choice vote, or rolling dice for your tabletop session, there is something here for everyone.

---

## Contests & Leaderboards

Contests are server-wide competitions where you earn points by using ChatMaster commands. Moderators set them up, but everyone can participate just by being active on the server.

### Contest Types

| Type | How You Win |
|------|------------|
| **Traditional** | Use the most commands during the contest period |
| **First to ALL** | Be the first to use every user-level command |
| **First to Group** | Be the first to complete all commands in a specific category (e.g., Social, Games, BBS) |
| **First to Count** | Be the first to reach a target number of total commands |

Traditional contests run on a timer and end on a set date. Goal-based contests (First to ALL, First to Group, First to Count) stay open until someone achieves the goal -- think of them as BBS Quests.

### Viewing Contests

| Command | What It Does |
|---------|-------------|
| `/bbs contest_list` | See all active contests and quests on your server |
| `/bbs contest_view id:3` | Get full details on a specific contest (by ID or title) |
| `/bbs contest_standing contest:'Weekly Race'` | Check your current rank in a contest |
| `/bbs contest_standing contest:3 user:@Friend` | Check a friend's rank |
| `/bbs contest_progress contest:'First to Social'` | See exactly which commands you still need for a goal-based contest |

### Leaderboards

Leaderboards track activity across the entire server, not just during contests. They update automatically as you use commands.

| Command | What It Shows |
|---------|--------------|
| `/bbs leaders` | Overall top users by total commands |
| `/bbs leaders type:commands` | Most popular commands on the server |
| `/bbs leaders type:channels` | Most active channels |
| `/bbs category group:games` | Top users in a specific command category |
| `/bbs streaks` | Who has the longest daily activity streak |
| `/bbs badges` | Your earned achievement badges |
| `/bbs badges user:@Friend` | Check someone else's badge collection |

**Leaderboard categories** include BBS, Social, Games & Fun, Private Channels, Channel Management, LLM & AI, Personality, Memory, Privacy, Repository, Utility, News, and Keys.

By default, admins and moderators are excluded from user rankings to keep things fair. If you want to see everyone, add `include_admins:True` to the command.

### Badges & Achievements

Badges are automatically awarded as you hit milestones. They come in two flavors:

**Command Milestones** -- Earned by reaching total command counts:

| Badge | Requirement |
|-------|------------|
| Century | 100 commands |
| Quarter Grand | 250 commands |
| Half Grand | 500 commands |
| Grand | 1,000 commands |
| Elite | 2,500 commands |
| Diamond | 5,000 commands |
| Legend | 10,000 commands |

**Streak Achievements** -- Earned by using at least one command every day:

| Badge | Requirement |
|-------|------------|
| Week Warrior | 7-day streak |
| Monthly Master | 30-day streak |
| Dedicated | 60-day streak |
| Centurion | 100-day streak |
| Year Champion | 365-day streak |

---

## Poll System

Polls let your server vote on anything from quick yes/no questions to ranked photo contests. Moderators create polls; everyone votes.

### Poll Types

- **Single Choice** -- Pick one option (the default)
- **Multiple Choice** -- Pick up to a set number of options
- **Ranked Choice** -- Rank your preferences in order; results are tallied using Instant Runoff Voting (IRV), where the least popular options are eliminated round by round until one wins a majority

### How to Vote

| Command | What It Does |
|---------|-------------|
| `/polls` | See all currently open polls on the server |
| `/vote poll:1 option:A` | Cast your vote in a single or multiple choice poll |
| `/vote poll:1 option:A rank:1` | Cast a ranked-choice vote (1 = your top pick) |
| `/vote poll:'Best Logo' option:'Design B'` | Vote by poll title and option text instead of numbers |

For **multiple choice** polls, run the `/vote` command once for each option you want to select (up to the poll's limit).

For **ranked choice** polls, run the `/vote` command once for each ranking you want to assign. For example:
```
/vote poll:1 option:A rank:1
/vote poll:1 option:C rank:2
/vote poll:1 option:B rank:3
```

### Poll Features

- **Draft Mode** -- Polls start as drafts so moderators can add images and fine-tune settings before going live
- **Image Attachments** -- Each poll option can have an attached image, making photo contests possible
- **Result Visibility** -- Moderators can set results to show always, only after you vote, or only after the poll closes
- **Vote Changes** -- Moderators can allow or disallow changing your vote
- **Anonymous Voting** -- Polls can hide who voted for what
- **Timed Polls** -- Polls can have an end date (defaults to one week if none is set)

### Poll Admin Commands (Moderators Only)

Moderators and admins manage polls with the `/poll` command group:

| Command | What It Does |
|---------|-------------|
| `/poll create title:'Best logo?' options:'A, B, C'` | Create a new poll in draft mode |
| `/poll create title:'Quick vote' options:'Yes, No' publish:true` | Create and publish immediately |
| `/poll add_image poll:1 option_number:1 image:<upload>` | Attach an image to a draft poll option |
| `/poll remove_image poll:1 option_number:2` | Remove an image from a poll option |
| `/poll publish poll:1` | Open the poll for voting |
| `/poll close poll:1` | Close the poll and stop voting |
| `/poll close poll:1 announce:true` | Close and announce final results in the channel |
| `/poll results poll:1` | View current results (respects visibility settings) |
| `/poll edit poll:1 title:'Updated question?'` | Edit poll settings |
| `/poll list` | List all polls (draft, published, and closed) |
| `/poll delete poll:1` | Permanently delete a poll |

---

## Fun & Games

These are quick, casual commands inspired by classic BBS door games. No setup needed -- just jump in and play.

### Dice Roller

Roll dice using standard tabletop notation. Great for RPG sessions, random decisions, or settling arguments.

| Command | Result |
|---------|--------|
| `/roll dice:1d6` | Roll one six-sided die |
| `/roll dice:2d20` | Roll two twenty-sided dice |
| `/roll dice:3d6+5` | Roll three six-sided dice and add 5 |
| `/roll dice:4d10-2` | Roll four ten-sided dice and subtract 2 |

**Format:** `XdY` where X is the number of dice and Y is the number of sides. Add `+N` or `-N` for modifiers.

Limits: 1-100 dice, 2-1000 sides per die.

### Magic 8-Ball

Ask a yes/no question and receive a mystical answer. The 8-Ball has 20 possible responses ranging from "It is certain" to "Very doubtful."

```
/eightball question:'Will I finish this project today?'
/eightball question:'Should I learn Rust?'
```

### Fortune Cookie

Get your personal daily fortune -- a wise, witty, or whimsical message generated fresh by the AI. You get one unique fortune per day, so make it count.

```
/fortune
```

### AI Quote Generator

Get a famous (or infamous) quote generated by the AI. You can let it surprise you or steer it with criteria.

```
/quote
/quote criteria:'Einstein about relativity'
/quote criteria:'funny programming quotes'
```

---

## Common Questions

**Q: How do I join a contest?**
You do not need to sign up. If a contest is active on your server, your command usage is automatically tracked. Just use ChatMaster normally and check your standing with `/bbs contest_standing`.

**Q: What counts as a "command" for contests and leaderboards?**
Any slash command you run on the server counts. Chatting with the AI by mentioning the bot also counts as activity.

**Q: Do admin and moderator commands count?**
Admin and moderator commands are excluded from contest and leaderboard rankings by default to keep competitions fair.

**Q: How do streaks work?**
Use at least one command per day to keep your streak alive. Miss a day and it resets. Your longest streak is always remembered, even if your current one resets.

**Q: Can I change my vote in a poll?**
Only if the poll creator enabled vote changes when setting up the poll. Check the poll details to see if changes are allowed.

**Q: What is Instant Runoff Voting?**
In a ranked choice poll, if no option gets a majority of first-place votes, the option with the fewest votes is eliminated. Voters who ranked that option first have their vote transferred to their next choice. This continues round by round until one option has a majority.

**Q: Can I see poll results before voting?**
It depends on the poll settings. Some polls show results at all times, some only after you vote, and some only after the poll closes.

**Q: How many options can a poll have?**
Polls support 2 to 10 options.

**Q: Is my dice roll truly random?**
Yes. The dice roller uses a standard random number generator -- no weighted dice here.

**Q: Why did I get the same fortune twice?**
You get one fortune per day. If you run `/fortune` again on the same day, you will see the same one. Come back tomorrow for a new fortune.

---

*Need more help? Use `/help` to browse all available commands, or mention @ChatMaster and ask a question.*
