# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.41.7] - 2026-12-31

- The startup copies of member data are removed as soon as the bot has started successfully, instead of lasting until the next start.

## [0.41.6] - 2026-12-31

- `/llm models_search` now takes plain text, with `*` matching any run of characters and `^` or `$` to anchor the start or end.
- A search with many matches now shows as many as fit, then says how many more there are and asks you to narrow the search, instead of failing.

## [0.41.5] - 2026-12-31

### Fixed
- fix: escape the requester name in bridge relays and limit their pings
- fix: bridge reply follow-ups and a test race from the PR 169 reviews

## [0.41.4] - 2026-12-31

- Twelve read-only user commands can be run by an allowlisted test bot through the command bridge.

## [0.41.3] - 2026-12-31

- Security updates for the networking libraries the bot installs.

Dependency manifests only, so no council review (local review in a comment). gitleaks passed. These advisories are listed by the upstream projects but not yet in the GitHub database, so Dependabot and osv-scanner are silent.

AI-Model: claude-opus-5-6

## [0.41.2] - 2026-12-31

- `/emulate` applies only in the server where you started it, and only ever narrows your permissions. `/emulate off` works from anywhere.

## [0.41.1] - 2026-12-30

- Three new playful "thinking" messages about making friends with Skynet.

## [0.41.0] - 2026-12-30

- **New Features**
  - Added `/bbs ansi_play` for eligible moderators and ANSI-key holders to preview and play ANSI art files as timed animations.
  - Playback includes a review step with Continue and Cancel options when potential display issues are detected.
- **Documentation**
  - Added command guidance covering file checks, playback controls, and limits.
  - Updated the documented maximum subcommand count to 12.

## [0.40.0] - 2026-12-30

- **New Features**
  - Report drafts now account for shared conversation context, including other participants’ words. Reports containing that context are kept private, and the reply may explain why.
  - Report requests are recognized in more phrasings, including requests to start an interview.
  - When configured, TypeSafe may score report text as written, including some reports ultimately filed privately. Specified sensitive content and report types are excluded.
- **Documentation**
  - Updated privacy guidance clarifies when reports are kept private, what may be sent for screening, and which content is excluded.

## [0.39.0] - 2026-12-30

- Math in chat replies shows as readable text, with no raw LaTeX `$...$` markup.

## [0.38.0] - 2026-12-30

- A nightly cleanup now removes the leftovers of deleted messages from the bot's database: search index entries and copies in the database's write log. It runs only after something was deleted, and catches up at the next start if the bot was offline.
- `/privacy delete` also removes your rows from the copies the bot makes at startup.
- New setting `compliance.privacy.compaction_timezone` chooses whose midnight starts the cleanup; empty uses the server's local time.

## [0.37.16] - 2026-12-30

- A message to ChatMaster that is only "ping" (a mention, or a DM) is answered "pong" at once, without the AI.

## [0.37.15] - 2026-12-27

### Fixed
- fix: /help and the generated help pages are titled "ChatMaster Help"

## [0.37.14] - 2026-12-27

- The tool progress line shows only registered tool names and their declared settings, and shows a web address written without `https://` as its host alone.

https://claude.ai/code/session_01XJ1CDWYWzjQyW5ah5gjZr8

## [0.37.13] - 2026-12-27

- Security updates for the HTTP and PDF libraries.

Dependency manifests only, so no council review (local review in a comment). gitleaks ran in the pre-commit hook.

AI-Model: claude-opus-5-6

## [0.37.12] - 2026-12-27

- The tool progress line shows a web address only as its scheme and host, and hides any value that may hold login details.
- `/report_admin` describes an older saved private repository without repeating it, and says how to replace it.

https://claude.ai/code/session_01XJ1CDWYWzjQyW5ah5gjZr8

## [0.37.11] - 2026-12-27

- `/privacy info`, `/privacy delete` and the help say that search indexes are compacted later, at no set time, so words from deleted messages can stay in the database file's internal index data until then. No bot command can reach them.

## [0.37.10] - 2026-12-26

- The tool progress line hides passwords, tokens and keys in tool arguments, and shows a repository only as a checked owner/name.
- `/report_admin` checks repository values and never repeats one it refuses.

https://claude.ai/code/session_01XJ1CDV6U4gHBYdyLnXcEtM

## [0.37.9] - 2026-12-26

- `/admin_restart`, `/admin_fast_restart` and `/admin_shutdown` let their reply go out before the bot exits, and only one runs at a time. A stalled restart or shutdown is forced to finish within 30 seconds.

https://claude.ai/code/session_01XJ1CDV6U4gHBYdyLnXcEtM

## [0.37.8] - 2026-12-26

- When a command or tool fails, the bot's reply names only the kind of error, not its details, which could contain server paths or parts of a key.
- Repository commands and tools no longer repeat a mistyped repository address in their replies.

https://claude.ai/code/session_01XJ1CDV6U4gHBYdyLnXcEtM

## [0.37.7] - 2026-12-26

- Every dependency is installed from a lock file with exact versions and hashes, and only releases at least 7 days old are locked. tiktoken moves to 0.14.0 and PyYAML to 6.0.5.

## [0.37.6] - 2026-12-26

- Security: PyYAML raised to 6.0.5, which fixes slow parsing of crafted YAML numbers.
- A repository's `.chatmaster.yaml` with more than one `<<` merge key in a mapping is now refused, so its ignore and redact rules cannot be dropped silently.

## [0.37.5] - 2026-12-25

### Fixed
- fix: neutral /help command description that names no server

## [0.37.4] - 2026-12-25

- The bot's status no longer names a server: "Watching for @mentions", "Watching 1 active chat" or "Watching N active chats".
- Status updates are sent only when the text changes, and at most every 15 seconds from chat, so busy channels don't hit Discord's limit.

## [0.37.3] - 2026-12-24

- When a model runs out of output room before writing anything, ChatMaster now asks once more with more room instead of showing "The model returned an empty response."

## [0.37.2] - 2026-12-24

- `/private category`, `/private set_category` and `/private transfer` are for bot admins and members with Manage Channels or Administrator. Anyone else is told which permission they need, even where a server opened the command to more members.
- `/help` lists these three commands for exactly those members.
- `/private transfer` works only on private channels the bot created.

## [0.37.1] - 2026-12-24

- Bot bridge failure replies no longer include error details; they name the error type, and the details stay in the bot log.
- News items can be edited and deleted only in the server that posted them.
- Pausing semantic search now stops a running `/semantic reindex`.

## [0.37.0] - 2026-12-24

- Test instances can let an allowlisted bot run admin commands through the command bridge (`bot_command_bridge.allow_admin_commands`, locked to the bot's own id). It is off by default, and production is unchanged.
- Bridged number arguments must fall inside the command's declared range.

https://claude.ai/code/session_01XJ1CDTKmCik4WaYD3gDUrE

## [0.36.0] - 2026-12-24

- Bot owners can turn suspicious-poster checks off for the whole bot, and set how many decision-model calls one server may make an hour (0 = no limit), under `anti_spam.suspicious_posters`.
- Old offense records are now purged daily even while the checks are off.

## [0.35.25] - 2026-12-23

- PDF attachments are read in a separate process with memory, time and size limits, so a heavy PDF can't slow down the bot.
- When a PDF has more text than the bot reads, the bot says so instead of offering to read further.

## [0.35.24] - 2026-12-23

- Dependency updates with security fixes, including the PDF reader library.

## [0.35.23] - 2026-12-23

- In channels where you can't use the bot's commands, replies no longer name them in table cells, after a colon, or next to a link, and links, file paths and code in replies are left intact.
- Asking why slash commands aren't working, in a channel where none are available to you, now says so instead of suggesting a refresh.

## [0.35.22] - 2026-12-23

- In channels where a server has turned off the bot's slash commands, the bot no longer suggests slash commands anywhere: chat replies, the "be quiet" reply, personality comparisons, multi-model conversations, report interviews and the first-time AI notice.

## [0.35.21] - 2026-12-23

- The report guides no longer say interview screenshots get an AI description.

## [0.35.20] - 2026-12-23

- More report interview steps stop once you run `/privacy delete`.

## [0.35.19] - 2026-12-23

- `/privacy delete` removes more of a member's data, and more report steps stop once it runs. Some cleanup still runs later.

## [0.35.18] - 2026-12-23

- `/privacy delete` now also removes the semantic-search data made from your messages, and a message deleted before it was indexed is no longer sent for indexing.
- A report or interview step that was still running when you ran `/privacy delete` now stops instead of saving or posting from your deleted data.

https://claude.ai/code/session_01XJ1CDV6U4gHBYdyLnXcEtM

## [0.35.17] - 2026-12-23

- `/bbs location`, `/plan` and `/away` now say nothing was saved when your own `/privacy delete` refused the save, instead of confirming it.
- When chat can't file a report for you, ChatMaster no longer suggests `/report` in its reply.
- More of what the bot was working on when you ran `/privacy delete` is now dropped instead of kept: multi-model replies, interview messages and quick reports.

https://claude.ai/code/session_01XJ1CDV6U4gHBYdyLnXcEtM

## [0.35.16] - 2026-12-22

- `/privacy delete` also clears what the bot holds in memory about you, removes your saved preferences and unfiled report drafts, and stops work already in progress from saving anything of yours afterwards.
- If someone in a conversation deletes their data while ChatMaster is replying there, you may be asked to send your message again.
- Report and suggestion buttons follow the server's `/report` permission everywhere, and it is checked again just before filing.
- One-time after this update: shared thread conversations started before it don't yet record who spoke in them. If any member deletes their data in that first window, those conversations start fresh.

## [0.35.15] - 2026-12-22

- Chat no longer files reports for members a server keeps from `/report`, and it never points them to the command.
- While a server's command settings are still loading, chat asks you to try again in a few minutes instead of filing.

## [0.35.14] - 2026-12-22

- A `/llm reset` is remembered more reliably across restarts and shutdowns.
- `/privacy delete` now also removes pending conversation-end records that name you, and keeps other members' shared-thread history intact without your id.

## [0.35.13] - 2026-12-22

- When the AI provider is briefly overloaded, ChatMaster now retries automatically. If it still can't answer, it says the provider is overloaded instead of showing a generic error.
- An overload is reported to admins at most once an hour for each server.

## [0.35.12] - 2026-12-22

- ChatMaster no longer suggests or lists commands that a server owner has limited in Server Settings > Integrations. This covers chat replies, `/help` and relayed bot commands.
- Relayed bot commands are refused while a server's command settings can't be read.

## [0.35.11] - 2026-12-22

- A conversation you reset with `/llm reset` while the bot was shutting down now stays reset after the restart.
- Shutdown now waits briefly for conversation-end records to be saved before closing the database.

## [0.35.10] - 2026-12-22

- If you lose access to a file the bot recalled while it is still answering, it stops and tells you the file is no longer available, instead of continuing with it.
- Web searches and request logs no longer include a recalled file you can no longer read.

## [0.35.9] - 2026-12-22

- After a restart, a conversation you reset while the bot was shutting down stays reset, and file recall no longer reaches into it.
- "What I uploaded on YouTube, can you summarize it" (and similar requests with trailing words) is read as the site, not as a request to recall your own upload.

## [0.35.8] - 2026-12-22

### Fixed
- fix(recall): note dropped files; keep failed recalls unnamed (PR 110 review)
- fix(recall): last access check right before the model call (ops #180)

## [0.35.7] - 2026-12-22

- Long replies keep their generated files, and the retro emoji is left off when it would push a reply over Discord's 2,000-character limit.
- The report preview's "Use my wording" switch is more reliable. A Confirm, Cancel or second press during the switch is asked again and never told the report is being filed.
- Reading a long file in parts stays on the same file even if another file of the same name arrives meanwhile.

## [0.35.6] - 2026-12-22

- Files the bot recalls from earlier messages are checked again each time they are used, so losing access to a channel also stops the bot from reading its files for you.
- Progress and error messages no longer show the names of recalled files.
- In a private thread, the bot only shares files with the thread's members.

## [0.35.5] - 2026-12-22

### Fixed
- fix(mentions): block role pings in the guard, leave links intact (ops #175)
- fix(repo): a removal that lost the race for the row changes nothing (ops #177)

## [0.35.4] - 2026-12-21

- Files the bot recalls stay with the people allowed to read them. A file brought in from another channel is readable only by the member who recalled it. A large file posted in a channel is readable by members who can read that channel's history.
- "Show what I uploaded everywhere" leaves out other private channels, and stops returning a file once you lose access to its channel or leave the server.
- A newly uploaded file is no longer hidden by an older recalled copy of the same name.

## [0.35.3] - 2026-12-21

- "Show what I uploaded everywhere" only looks in channels you can read yourself.
- A restart no longer waits forever on new chat activity, and a session saved mid-write keeps its stored row.
- "On YouTube please" and "on YouTube just now" count as the site, not a topic.

## [0.35.2] - 2026-12-21

- Asking about a file you uploaded "on" a topic (for example "what I uploaded on steam engines") finds the file again. Naming a site ("on YouTube") still does not.
- A chat reset or idle timeout records one end time, so a file posted right after a reset is no longer hidden from recall.
- Sessions saved during a restart keep their history instead of starting a duplicate.

## [0.35.1] - 2026-12-21

- Attachment recall keeps to the current conversation in more cases: after a restart, an idle timeout, a hush or a reset.
- Phrases like "what I uploaded to YouTube" or "the pic of the day" no longer make the bot search for a file.
- `/llm reset` no longer adds empty sessions to your session list and stats.

## [0.35.0] - 2026-12-21

- Now and then a chat reply ends with a retro computing emoji (`llm.retro_flair_probability`, default 0.15; 0 turns it off). Never in a report, a PETSCII picture, or a reply to someone the crisis check flagged.
- Reports drafted in chat are proofread for small spelling and grammar mistakes before the preview, when the text fits in the preview. **Use my wording**, or typing `orig`, files the reporter's exact words. Whether a report may be public is decided on both versions.
- PETSCII pictures stay in the requester's history only; other users' group context gets the caption.
- Plan for Fish Audio voices (ops #53).

## [0.34.0] - 2026-12-21

- Plain PETSCII pictures up to a full C64 screen are posted as emoji tiles, and stay whole in the history so they can be recoloured.
- "MA" and "Maestro" are names for the CL repository; servers can add their own short names with `repo_aliases`.
- `/repo audit` keeps entries after a repository is removed, records which repository each entry was for, and pages through results (`page`).
- Multi-personality conversations: a new conversation never inherits an interjection or a stop meant for the one it replaced.
- A failed or cancelled re-clone of a repository no longer deletes the existing checkout, and keeping a checkout on `/repo remove` clears any queued deletion.
- A tool call that failed is not run again in the same turn (a timeout gets one retry), and private repositories are never looked up on the web.
- Report drafts: only a short message counts as cancel, done or pause (`@bot cancel` still works), so a sentence that mentions "cancel" is no longer mistaken for one.
- Anti-spam: an alert that was not posted no longer hides the next copy of the post, and warnings are logged at most once an hour.
- A reply that names a private repository is stored with that repository's access mark.

## [0.33.10] - 2026-12-21

- Security: the bot can no longer ping @everyone or @here; all outgoing messages are guarded.

## [0.33.9] - 2026-12-21

- Dismiss on an anti-spam review message leaves a timeout that a moderator or a newer incident set since, and names the account.
- Ban all and Dismiss name the accounts they could not act on.
- `/antispam channel` no longer posts a second review message for an incident that already has one in the channel's recent history, and its buttons work again after a restart.
- `/antispam channel` stops posting to the old channel if the alert channel is changed while it runs, and says when a send failed.

## [0.33.8] - 2026-12-19

- Reading the first line of a PDF whose first page is blank no longer says the PDF has no text.

## [0.33.7] - 2026-12-19

- Asking for the full text of a large attachment now works. ChatMaster can read text, PDF, DOCX and ODT files over 10 KB in full, or by line range.
- Binary files, and documents that cannot be read, now get a clear message.

## [0.33.6] - 2026-12-19

- Fixed: ChatMaster can now see an image you posted just before mentioning it, and you can reply to your own message with a file to point the bot at it. (ops #172)

## [0.33.5] - 2026-12-19

- Multi-personality replies that follow a member's message quoting a private-repository answer are now hidden like that answer.
- Memory recall no longer brings a private-repository answer into another member's conversation, and in direct messages it searches only your own messages.

## [0.33.4] - 2026-12-19

- Reports that mention a private repository are now always filed privately.

## [0.33.3] - 2026-12-19

- Moderators and members no longer see, in `/llm history`, `/llm export` or `/chat_export`, messages drawn from a private repository they cannot read themselves, including replies built from recalled conversation.
- Multi-personality conversations no longer read code repositories, public ones included, whatever the personality's Tools setting says.

## [0.33.2] - 2026-12-19

- Container image: moved to the current Python 3.14 base image (Debian 13.8), which fixes 13 OpenSSL CVEs and one in libzstd.

## [0.33.1] - 2026-12-18

- PETSCII pictures asked for at a size (such as 80x50) now come back with exactly that many rows.

## [0.33.0] - 2026-12-18

- feat: token and cost auditing for every model call, with `/llm cost` and `/llm cost_export` for admins and configured cost viewers (#10).

## [0.32.0] - 2026-12-18

- Moderators can turn on suspicious-poster alerts (`/antispam suspicious`). Recruiting or business posts that read like scams, come from members who never answer anyone, or look automated are flagged in the alert channel with Dismiss, Timeout and Kick buttons.
- Servers can opt in to an automatic timeout or kick after a set number of offenses (`/antispam suspicious_action`).

## [0.31.3] - 2026-12-18

- A message sent while a report is being submitted is added to the report if the submit is called off, instead of being treated as ordinary chat.

## [0.31.2] - 2026-12-18

- fix: when GitHub created the issue for a report but saving its link failed, ChatMaster no longer says the report failed.
- fix: a PETSCII picture asked for at 80x50 is drawn at that size.
- fix: Submit on a report draft files your latest saved edits on every project, and an edit sent during a Submit can no longer overwrite a later correction.

## [0.31.1] - 2026-12-18

- fix: a report drafted in AI chat can still be filed publicly when the AI looked something up in a public repository while drafting. Reading a repository that is not public keeps the report private.
- fix: a large PETSCII picture (for example 80x50) is drawn as an image instead of being attached as a file.

## [0.31.0] - 2026-12-18

- PETSCII pictures can now be any size. By default the bot draws a full Commodore 64 screen (40 by 25 tiles) and posts it as an image.
- PETSCII pictures can use all 16 Commodore 64 colours.

## [0.30.2] - 2026-12-18

- AI chat reports written in a thread or in a channel with group context can be filed publicly again: the decision model screens them and the reporter approves the public text.
- Such a report still files privately when other members' messages, or the bot's replies to other members, reached the draft.

## [0.30.1] - 2026-12-18

- A long PETSCII picture no longer drops a file the bot made in the same reply.
- Adding PETSCII emoji stops right away when the server runs out of emoji slots.
- Asking about "pixel art" no longer makes the bot answer in PETSCII tiles.

## [0.30.0] - 2026-12-18

- ChatMaster knows its version. Ask the bot, or run `/time`.

## [0.29.1] - 2026-12-18

- `/repo audit` now lists access to private repositories (allowed and denied), with the repository on each entry. Before, it never had any entries.
- `/admin_resync_commands` re-publishes commands without removing them first. Before, it could leave the bot with no commands until a restart.
- A bot set to server-only commands without a server ID now stops at startup with a clear error, instead of publishing its commands to every server.

## [0.29.0] - 2026-12-18

- The bot can draw small Commodore 64-style PETSCII pictures out of tile emoji. Ask it to draw something "in PETSCII".
- New admin command `/bbs_admin petscii_install`. It adds any PETSCII tiles you pick (single codes or ranges) to your server as emoji, after showing a preview and waiting for your approval.
- New admin command `/bbs_admin petscii_list`. It shows which PETSCII tiles your server has.

## [0.28.3] - 2026-12-17

- A quick AI report no longer picks up earlier screenshots just because the report mentions an image.
- Say "include the screenshot" to undo an earlier "don't include the screenshot".
- Chat reports keep the labels you ask for on every path.

## [0.28.2] - 2026-12-17

- Add a label to a chat report in words or codes: "label low priority" is the same as "label P3".
- Chat reports apply only real report labels; anything else is ignored.
- `/help report` explains how to write a report in chat.

## [0.28.1] - 2026-12-17

- An AI chat report no longer picks up an unrelated screenshot posted earlier in the chat; say "don't include the screenshot" to leave images out, or press **Confirm without images** on the preview.
- `/repo list` shows every indexed repository, not only the 10 newest.
- The bot can read a large file in parts (line ranges) instead of failing on files over 100 KB.

## [0.28.0] - 2026-12-17

- Bot operators can shorten the progress message while the bot looks things up: with `llm.show_tool_progress: false` it shows one line with a running count ("🔎 Looking things up (3 lookups)") instead of a line for every tool call and result. The default, `true`, keeps today's detailed list. (#61, thanks SensoriumEmbedded)
- On Windows, re-indexing a repository that has new commits no longer fails with "Access is denied" and leaves a half-deleted clone: git's read-only files are made writable before the old clone is deleted. (#60, thanks SensoriumEmbedded)

## [0.27.4] - 2026-12-17

- When commands are registered in one server only, advice for a repository indexed for every server now tells a moderator to index it in a server, instead of pointing at a direct message that offers no commands.

## [0.27.3] - 2026-12-17

- Container image: upgrade shadow (passwd, login.defs) to 1:4.17.5-0+deb13u1 for CVE-2026-150246.

## [0.27.2] - 2026-12-16

- Asking the bot to remember something you said earlier now looks only through your own conversation with it in that channel, never other people's.
- Chats saved before conversation tracking existed are no longer recalled.

skip-auto-fix

## [0.27.1] - 2026-12-16

- A report you file through the AI chat and then confirm is now checked by the decision model, as `/report project` reports are. For a public project you may be offered a redacted public issue; you choose Post publicly, File privately or Cancel.

## [0.27.0] - 2026-12-16

- Bot operators can set a bot-wide default for thinking messages and the pause before the answer (`llm.thinking_messages_enabled`, `llm.thinking_delay_seconds`). Your own `/claude` setting still wins.
- `/claude delay` now accepts 0 (no pause), and its help explains that the delay is a pause before the answer.
- If the bot cannot read your thinking-message setting, it now uses the default instead of turning the messages on.

skip-auto-fix

## [0.26.14] - 2026-12-16

- Repository search now finds Python class methods. Run `/repo index repo_url:<repo> rebuild:True` on a repository indexed earlier to pick them up.
- Removing an old repository clone no longer pauses the bot.

skip-auto-fix

## [0.26.13] - 2026-12-17

- A report draft from an AI chat turn that was still running when `/llm reset` was used no longer attaches its Confirm and Cancel buttons to the new conversation, whose history they could clear (#26).
- A message sent to a report draft while Submit holds it is no longer lost when that Submit files nothing: it waits for the Submit to end and is added once the draft is open again (#35). If the report was filed, the reply still says the message was not added.
- `/report abandon` now drops a suggestion that is still being read, so its draft never appears (#34). (User command; no change to its options.)
- Tests only: the cache expiry test now checks the entry lock at the moment the file is deleted (ops #145).

## [0.26.12] - 2026-12-16

- Code search no longer fails on a query that is not a valid regular expression, such as `def check_access(` with its unclosed parenthesis (#46). The bot used to answer that it could not read the repository. Such a query is now searched once more as plain text, and the result says so.
- A blank, whitespace-only or `0` value for `discord.guild_id`, `access_role_id`, `private_category_id`, `welcome_channel_id`, the relay channel id or the customer channel id in `config.yaml` now counts as not set and no longer stops startup, like the two ids fixed in 0.26.11.

## [0.26.11] - 2026-12-16

- A spam burst caught while no usable anti-spam alert channel was set could never be reviewed: the accounts stayed timed out with no Ban or Dismiss buttons anywhere (ops #146). `/antispam channel` now posts a server's earlier unreviewed incidents to the channel it sets, up to 10 per run, with the usual buttons, and says how many it posted and how many are still waiting. `/antispam status` shows the number waiting. (Moderator commands.)
- An AI chat report whose project was moved to another repository while its preview was open is no longer filed there on the first Confirm (#18). The bot says the destination changed, files nothing, and asks again; a second Confirm files it to the new destination, and Cancel drops it. The new repository is not named, since it may be a private one. If the destination moves again in the moments between that check and the filing, the report is saved and no GitHub issue is filed.
- The preview of an uploaded ODT or DOCX that cannot be read no longer tells the model to "read full file", which fails the same way (ops #136). It now says the file cannot be read, gives the reason when the file was refused (a part declares a DTD, or is over the size cap), and asks for a different copy: re-saved, or exported as PDF or plain text.
- A blank or whitespace-only `anti_spam.alert_channel_id` or `discord.help_moderator_role_id` in `config.yaml` no longer stops the bot at startup, and a quoted `"0"` role id now means "none" like `0` does (ops #147).
- `/report project`: when the report picked was removed before the comment was sent, the reply now gives the typed comment back, quoted, so it can be copied instead of retyped (#33).

- `/repo access` now says, when it grants a role or a channel, that anyone who can assign that role or change who posts in that channel can extend the access. The guide says the same. A failed Discord member lookup during a repository request is now logged; it still refuses role and channel grants for that request.

- A chat report is never filed to a destination set after Confirm was pressed: the destination agreed at Confirm is checked again at the final read before filing, and a different one files nothing (the report stays saved). An anti-spam alert that is being sent is no longer picked up by `/antispam channel` as unreviewed, which could post it twice.

- Anti-spam review messages: text from a spammer's message can no longer break out of a link label and point the link somewhere else. A backfilled incident says when it was caught.

- An anti-spam incident reviewed after its timeout has ended (one posted late by `/antispam channel`) no longer touches newer state: **Dismiss** closes the record without lifting whatever timeout the account has now, and **Ban all** bans without deleting message history. A chat report preview that had no GitHub destination asks again at Confirm when one has appeared, and a failed destination check leaves the preview's buttons usable.

## [0.26.10] - 2026-12-16

- `/repo index` now says who can use a private repository, under "Who can use it". A bot administrator who indexes one gets `full` access at once; before, even the administrator who indexed it was refused until they ran `/repo access` for themselves (ops #140, first part). A grant the administrator already has is never replaced. A moderator who is not a bot administrator gets no access and is told a bot administrator must grant it. The grant follows the same rules as `/repo access`: it is tied to the confirmed GitHub repository and to that server's copy only.
- `/repo access` can now grant a private repository to a role or a channel, not only to one member (ops #140, second part). Choose one of `user`, `role` or `channel`. A role grant covers every member who holds the role, checked against Discord each time they ask, so losing the role ends the access. A channel grant covers everyone who can post in that channel or its threads. `@everyone` cannot be granted, a role or channel can be granted only in the server that indexed the repository, and when several grants apply the highest level wins. `access_level:none` removes that target's grant. The option order changed: `repo_url` and `access_level` now come first. (Bot administrator command.)
- `/repo status` shows how many users, roles and channels hold a grant on a private repository, and sends a bot administrator the list privately.
- A refused repository request is now logged with the repository, the requester and the reason.

## [0.26.9] - 2026-12-16

- The bot now understands the acronym of every indexed repository: "IAI" means ImageAI, "CM" means ChatMaster, "SB" means synth-blaster (ops #138). The acronym comes from the repository's name (its initials), so a newly indexed repository gets one without setup. It is shown to the model next to the repository, and a message that writes it in capitals is treated as a question about that repository's code. An acronym shared by two repositories in a server, or equal to an ordinary word such as "OK" or "IT", is not used. Only the repositories of the current server that the requester may use are considered.

## [0.26.8] - 2026-12-16

- `/repo index` now extracts symbols from C, C++ and assembly files, and indexes `.mjs`, `.cjs`, `.mts`, `.cts`, `.cc`, `.cxx`, `.hh`, `.hxx`, `.asm`, `.s`, `.inc`, `.nasm` and `.masm` files, which it used to skip. A DOS-era C repository had reported 13 symbols, all from its one `.js` file (ops #152). C and C++ give functions (including K&R definitions and `far`/`interrupt` qualifiers), structs, unions, enums, typedefs, classes with their methods, `#define` macros that have a value, and prototypes in header files. Assembly gives `PROC` blocks, top-level labels, macros, `EQU` constants and `STRUC` blocks. The symbol list tool accepts a new `macro` type. A repository indexed before this version needs `/repo index` with `rebuild:True` to pick up the new symbols.
- JavaScript and TypeScript extraction no longer records `if (...) {`, `for (...) {`, `while (...) {` and `switch (...) {` as methods.

## [0.26.7] - 2026-12-16

- `/report_admin add_repo` and `edit_repo` now refuse a `private_repo` that another project in the same server uses as its public repo, and refuse `public:True` on a repo that another project uses as its `private_repo`. Full reports could be filed into a repository where another project posts redacted ones (#16). Two projects may still share a private repo.

## [0.26.6] - 2026-12-16

- When GitHub confirms a report's issue was created but its reply with the link cannot be read, the user is now told the issue exists and not to submit again. It used to be reported as uncertain (#15).
- An interview report whose submit stops before anything is sent to GitHub no longer leaves a report row behind, so a retry leaves one row, not two (#17). The row is kept when it has a comment or a support, when the report was held back by the daily cap, or when the draft cannot be retried.
- A message or attachment that reaches a report draft after Submit was pressed, or after the draft was filed or abandoned, is no longer saved silently and left out of the filed report. The bot now replies that it was not added (#14).
- Supporting a report that no longer exists now says so instead of confirming a support that was not stored.
- A draft started from known content (`/report from-thread`, a suggestion typed with its text, a bug filed from `/feedback`) is created already holding that content. It used to be created empty and filled a moment later, so a Submit in between could file or lock the draft without it.
- A link in GitHub's reply that is blank or not a web address is treated as no link, so the "created, no link" notice is still sent.
- The record kept for a report filed from chat is created already filled and closed. It could be left without its summary when the write came after the record was closed.
- The thread an interview continues in is still recorded while Submit holds the draft, so replies in that thread reach the draft again if the submit files nothing.

## [0.26.5] - 2026-12-15

- Security: searches keep the user's text inside the bot's own repository; qualifiers such as `repo:` or `org:` in a search are treated as plain words.

## [0.26.4] - 2026-12-14

- `/bbs_admin contest_edit` no longer answers "not found" when the contest arrives as its autocomplete label, such as `First to use all / commands (#2)`. The contest commands (`contest_edit`, `contest_end`, `contest_view`, `contest_progress` and `contest_standing`) now accept a title, an ID, `#ID` or that label (#24).
- A contest looked up by ID is found only in the server it belongs to.
- Picking a contest from the autocomplete list now sends its ID, so the pick always lands on that contest, even when two contests share a title.
- `/bbs contest_list` outside a server now says it needs one; it used to list every server's active contests.
- `/bbs_admin contest_create` and `contest_create_goal` outside a server now say they need one, instead of saving a contest that belongs to no server.

## [0.26.3] - 2026-12-14

- In a direct message, `/repo list` and the repository list given to the model now show only repositories indexed globally. They used to include every server's indexed repositories.

## [0.26.2] - 2026-12-14

- `/repo index` reads Python files much faster. Finding the functions in a large file took time that grew with the square of its size (minutes for a file with thousands of functions); it now takes one pass. The indexed symbols are the same.

## [0.26.1] - 2026-12-14

- When ChatMaster cannot read an indexed repository (an error, an access denial or nothing found), it is now told to say so and to pass on the reason, instead of answering about the code from memory.
- If every repository read in a reply failed, the reply ends with a short note that nothing in it comes from the repository's code.
- A failed tool result is marked as failed when it is handed back to the model.
- If the list of indexed repositories cannot be loaded, the model is told, so it does not answer about that code from memory.

## [0.26.0] - 2026-12-14

- Chat replies no longer run out of time. The 60-second budget for a reply that uses tools is gone, and so are the 30-second limit on each tool call and the `timeout_s` limit on the chat model call. A reply takes as long as the model and its tools need (#13).
- When the tool round limit stops a reply, or the model asks for the same tool round twice, ChatMaster now answers from what its tools already found instead of sending "I reached the maximum number of tool iterations."
- Admins: `/toolconfig` no longer has the `timeout` and `call_timeout` options; `max_iterations` is unchanged. Values saved for the removed options are ignored.
- Config: `llm.tool_timeout_seconds` and `llm.tool_call_timeout` are no longer read. `llm.timeout_s` now applies only to the short message-classification calls.
- A chat model call that gets no answer at all for 10 minutes, retries included, is still dropped as a dead connection. Network and git calls keep their own guards.
- A chat session is no longer expired while its reply is still running, and a finished reply counts as activity.
- The log line for a stopped tool loop now names the brake, the elapsed time and each tool's status and duration.

## [0.25.2] - 2026-12-13

- Reports to a project that allows public filing can now actually be offered for public posting. Before this fix every one was filed privately.
- `/report project` can be run through the bot command bridge when the deployment allows it.

## [0.25.1] - 2026-12-13

- Reports are now either an Error or a Suggestion. The "Other" category is gone: it was saved but usually not sent to the project's issue tracker.
- `/report start` asks for the category up front.
- Admins: a project or default target that listed `other` now receives suggestions in its place. If one of yours listed only one of the two, check `/report_admin list_repos`.

## [0.25.0] - 2026-12-12

- Reports can be posted to a project's public GitHub repository in redacted form, so reporters get a link they can open. The reporter is shown exactly what will be posted and chooses public, private or cancel.
- New `/report project` option `visibility` and a `Security` label that always files privately.
- New `/report_admin add_repo` and `edit_repo` options `public` and `private_repo`; `/report_admin list_repos` shows each project's public and private settings.
- New `decision_model:` config block (Jev / TypeSafe) and `github_issues.public`, `private_repo` and `public_max_probability` settings.
- Reports with attachments, sent by DM, converted from a thread, or containing anything that looks like a secret or personal detail are always filed privately.
- GitHub issue creation now times out after 25 seconds per request and 60 seconds per report.

## [0.24.1] - 2026-12-12

- Personality models are limited to OpenAI, Anthropic and Google providers. A model naming any other provider, or containing a URL, is refused.
- Repository config files (`.chatmaster.yaml`, `.aiignore`) over 64 KiB, or symlinked, are refused.

## [0.24.0] - 2026-12-11

- Removed the Alert API: the `/alert_api` and `/alert_api_admin` commands and the REST alert server are gone, and the `alert_api` config block is no longer read.

## [0.23.2] - 2026-12-11

- `index_on_store: false` and `/semantic toggle false` now stop all message text going out for embedding.

## [0.23.1] - 2026-12-11

- Semantic search works again: the missing numpy dependency is now installed.

## [0.23.0] - 2026-12-11

- Self-hosting: deployment-specific defaults (DPO email, alert channel, moderator role, S3 bucket) now come only from config or the environment.
- Anthropic sign-in is by API key (or Vertex AI) only; the `--login` OAuth option is removed.
- Anti-spam without an alert channel still removes spam, and `/antispam status` shows the channel as not set.

## [0.22.14] - 2026-12-10

- Public repositories owned by other people are now labelled public instead of private.
- When a repository turns out to be public, ChatMaster clears anything it cached while treating it as private, and asks you to re-index it.
- New `rebuild:True` option on `/repo index` re-clones a repository and rebuilds its index (moderators).
- ChatMaster reads public repositories without its GitHub token, so a repository made private later is never read with the bot's credentials.
- `/repo index` without `indexing_mode` keeps a repository's current mode.
- **Moderators may need to re-grant access.** Access grants on repositories indexed before this release are removed the first time ChatMaster confirms the repository's GitHub id (at startup or on `/repo index`), because they can't be tied to a specific repository. Re-grant with `/repo access`. Grants are also removed when a repository name now points at a different GitHub repository.

## [0.22.13] - 2026-12-09

- Container images now install glibc 2.41-12+deb13u6 from Debian security updates, which fixes CVE-2026-136270 and CVE-2026-126765.

## [0.22.12] - 2026-12-07

- The "Copy to this server" button for shared personalities responds right away, and tells you when a copy couldn't be confirmed instead of failing silently.
- Personality names with accented letters now match regardless of case (for example Élan and élan). `/personality edit`, `delete` and `restore` find your server's own personality, and copying a shared one refuses a name your server already uses.
- Double-clicking "Copy to this server" no longer shows a false "could not copy" message.
- If a server has personalities whose names differ only by case (for example Sysop and sysop), `/be` and `/personality edit` now always pick the same one: the exact spelling you typed, otherwise the oldest.
- `import_personalities.py` reports a personality it isn't allowed to update as an error instead of a success.

## [0.22.11] - 2026-12-07

- ChatMaster refuses uploaded DOCX and ODT files that contain a DTD, which closes XML entity-expansion and external-entity attacks, and limits how large their contents can unpack.

## [0.22.10] - 2026-12-06

- Server moderators can now edit, delete or restore only their own server's personalities. Shared personalities can be changed only by the bot owner; moderators can copy a shared one into their server and edit the copy.
- `/llm upgrade` run by a moderator now upgrades only that server's personalities.

## [0.22.9] - 2026-12-06

- The bot no longer recommends personalities that don't exist on your server. It now lists only the personalities `/be` shows, with matching numbers.
- `/be <name>` and `/be <number>` no longer pick up another server's personalities.

## [0.22.8] - 2026-12-05

- When ChatMaster loses permission to post partway through a reply, it no longer logs an error or tries to post a "failed to send file" notice.

## [0.22.7] - 2026-12-05

- ChatMaster no longer reports an "LLM error" or files an automatic bug report when it is mentioned in a channel where it isn't allowed to post. It now stays quiet there.

## [0.22.6] - 2026-12-05

- Chat bug reports no longer leave the progress message stuck at "Merging report results".
- If the report model times out, ChatMaster retries once with the chat model instead of failing the report.
- An unfinished report draft only collects messages in its own channel, and stops after 24 hours unless you resume it.
- "report ChatMaster bug …" now starts a report.
- You're told when a report could not be filed on GitHub.

## [0.22.5] - 2026-12-05

- `/repo index` explains clone failures in plain words (token refused, no token configured) instead of raw git output.
- The GitHub token is no longer saved inside cloned repositories.

## [0.22.4] - 2026-12-05

- `/search` results show message times in your own time zone instead of UTC.

## [0.22.3] - 2026-12-05

- Deploys no longer overwrite the server's bot settings or model catalog.
- Added a Discord test harness and procedure for maintainers.

## [0.22.2] - 2026-12-05

- Bot-bridge commands such as `cmd be <personality>` work again when commands are synced to a guild.

## [0.22.1] - 2026-12-05

- Personalities with tools turned off no longer claim they can search code or file reports; they point to `/report` instead.

- When the daily cap stops a GitHub issue, the reply now says the report is saved and, in a server, that the bot will try to DM it to admins who follow report alerts. Reports sent in DMs now have only the per-user cap, not a shared pool.
- Interview reports now DM the reporter and subscribed admins, as `/report` and chat reports do, so admins also see interview reports that the daily GitHub issue cap kept off GitHub.
- Only the person who started an interview report can submit it, and a draft that was already submitted is not filed again.
- Two Submit presses at the same moment now file an interview report only once, and Cancel can no longer mark a submitted draft abandoned. The report preview's buttons in a channel answer only the person who started the report.

## [0.22.0] - 2026-12-04

- After a report is filed, the channel gets a short public note. Your own confirmation stays private, and the issue link appears only for public projects. (#90, #48)
- Reports now file at most 5 GitHub issues per user and 25 per server in any 24 hours. Admins change this with `/report_admin caps`. A report over the limit is still saved for review.
- Admins can turn off automatic investigation for one project with `/report_admin edit_repo investigate:false`.
- Asking the bot in chat to file a report works again across follow-up turns. Each answer in a report conversation now carries up to 12 earlier turns of that report, so the bot keeps the project and details you gave within those turns.
- `create_report` no longer tells the model to act only on the current message, and chat phrasing like "can you file a bug for CM" now starts report mode.
- Chat reports now DM the reporter and subscribed admins, as `/report` does (#57).
- A chat report whose details only repeat the title now uses your own message as the details (#50), and a duplicate tool call no longer shows two confirmations.
- Report mode now ends in threads after you confirm or cancel, and after the confirmation times out.
- Images attached during an AI report conversation now reach the report and its GitHub issue, including images posted in earlier messages of that conversation. Before, every image was silently dropped. (#39)
- "Be quiet", "hush" and similar words no longer make the bot announce it will be quiet when nobody is talking to it, or when it is already hushed. (#79)
- Moderators can turn on group context per channel with `/channel group_context`, so the bot follows what everyone in the channel is saying instead of only the person talking to it. Group context no longer repeats your own messages back to the bot.

## [0.21.7] - 2026-12-04

- Fixed the bot seeing your latest message twice ("now?now?") in ongoing conversations.

## [0.21.6] - 2026-11-13

- Added a minimum version for urllib3 so installs cannot resolve a release with known high-severity advisories.

## [0.21.5] - 2026-11-13

- The bot's Docker image now uses a patched zlib and apt from Debian's security updates.

## [0.21.4] - 2026-11-03

### Security
- Raised the Python dependency floors in `requirements.txt` to the lowest releases that clear their open advisories: `requests>=2.33.0` (CVE-2024-35195, CVE-2024-47081, CVE-2026-25645), `aiohttp>=3.14.4` (47 advisories from CVE-2024-23334 through the 3.14.4 set, CVE-2026-111063 to -111750), `python-dotenv>=1.2.2` (CVE-2026-28684) and `litellm>=1.103.1` (CVE-2026-84377 authenticated SSRF / credential exfiltration, the 1.95.0 `internal_user_viewer` local-file-read advisory (GHSA, no CVE assigned), and GHSA-7hp6-4w63-5g45 / CVE-2026-114612 proxy-admin privilege escalation, whose affected ranges end at 1.103.0 so 1.103.1 is the lowest release outside all of them). `requirements-dev.txt`: `pytest>=9.0.3` (CVE-2025-71176). The installed set already satisfied every floor; the change is the declared minimum a fresh install can resolve to. (#101)
- Replaced the unmaintained `PyPDF2` (final release 3.0.1, never fixed CVE-2023-36464 / PYSEC-2026-1835 or its four open Snyk findings) with its successor `pypdf>=6.21.2`. `app/image_utils.py` imports `PdfReader` from `pypdf`; the API it uses (`.pages`, `page.extract_text()`) is unchanged. `pip-audit -r requirements.txt` goes from 14 findings to 13 and `snyk test` from 23 open (3 high / 17 medium / 3 low) to 19 (3 high / 13 medium / 3 low); the 13 remaining pip-audit findings are the transitive `filelock` set via `litellm -> tokenizers -> huggingface-hub`, and the remaining Snyk findings are those plus six litellm proxy-server issues with no fixed version. (#101)

### Added
- `tests/test_pdf_extraction.py` builds a one-page PDF in-test and runs it through `create_document_content`, so a broken PDF reader import or API change fails the suite instead of silently degrading to the "could not extract text" fallback for non-vision OpenAI models. (#101)

## [0.21.3] - 2026-11-03

### Security
- `Scripts/Dockerfile` now builds from `python:3.14-slim` pinned to its multi-arch index digest (`sha256:930e1abb…`, CPython 3.14.10 on Debian 13 "trixie") instead of the floating `python:3.12-slim` tag, so the container base is reproducible and only moves by an explicit edit. Python 3.14 is the newest minor for which every requirement installs from Linux wheels, and it has the longest remaining upstream security-support window (EOL 2030-10). Snyk reports the same Debian package findings before and after (0 critical, 3 high, 1 medium, 89 low, none with a fix available); the header comment documents how to refresh the digest. (#100)

## [0.21.2] - 2026-08-05

### Fixed
- `/hush` now also silences multi-LLM personality triggers: while hushed, mentioning a personality name in ordinary prose (e.g. "Claude") no longer starts a group conversation from your messages; @mentioning the bot resumes chatting as documented. (#97)
- Multi-LLM conversations with Claude personalities no longer fail after the first round: personality turns are sent as user-role transcript lines, avoiding Anthropic's "assistant message prefill" 400 error. (#97)

## [0.21.1] - 2026-08-05

### Fixed
- `/channel guide_generate` referenced a nonexistent `self.llm` attribute and
  failed on every invocation; it now uses the bot's `llm_client` (with the
  intended raw-topic fallback when no LLM is configured). Found in PR #95
  review; a source-level regression test now guards the wiring.
- Rerunning `/channel guide_generate` after all channels become private now
  retracts the previously published guide (clears the cached copy and deletes
  the public HTML page) instead of leaving stale channel info world-readable.
- Channel topics are whitespace-collapsed at collection so multi-line topics
  can no longer fake extra rows in the LLM prompt or break the one-line
  markdown list format.
- The batched summary call's `max_tokens` now scales with channel count
  (a fixed cap could truncate the JSON on large guilds, discarding every
  summary), and a Python-3.12-only f-string construct was removed to honor
  the documented Python 3.10 floor.

## [0.21.0] - 2026-08-05

### Added
- `/channel guide` — a per-server channel directory anyone can view (ephemeral).
  Lists every @everyone-visible text, announcement, and forum channel grouped by
  category, each with a brief AI-generated one-line description, a
  last-generated timestamp, and a link to the full interactive HTML guide.
  Long guides split across embeds within Discord's 4096/6000-character limits.
- `/channel guide_generate` — admin-only (guild Administrator or configured bot
  admins). Rebuilds the guide on demand: collects public channels, asks the
  configured LLM for one-line summaries in a single batched call (falling back
  to raw topics if the call fails — generation always succeeds), caches the
  markdown per guild, and publishes an interactive searchable HTML page at
  `docs.chameleonlabs.ai/channel-guide-<guild_id>.html`. Private, staff, and
  key-protected channels never appear in either version.
- Shared interactive-docs renderer (`app/interactive_docs.py`) with a tri-state
  view control — Categories / Commands / Full Details (Channels / Full Topics on
  the channel guide). One click jumps to any state; categories are now genuinely
  collapsible sections; the default view shows item names with details collapsed.

### Changed
- The hosted help pages (user, moderator, admin) now render through the shared
  renderer and gain the tri-state control, replacing the old two-state
  Expand All / Collapse All buttons that ignored categories.

### Fixed
- Hardened the generated docs pages against stored XSS from Discord-sourced
  names/topics (attribute-safe category slugs, DOM-built sidebar, escaped
  markdown), enforced Discord embed limits in guide chunking, and stripped
  lone surrogates from guild names in guide titles.

## [0.20.0] - 2026-07-31

### Added
- `/feedback` — free-form feedback collection in Discord. A modal captures the
  submission, a mini-LLM classifies it (type, sentiment, product, summary) and
  shows a preview the user can confirm, override the detected product on, or
  cancel; bug reports are nudged toward `/report` instead.
- `/suggest` and `/report suggest` — preset entry points into the existing report
  wizard for suggestion-style reports.
- `feedback_outbox` SQLite table plus storage helpers: every submission is queued
  locally first, so nothing is lost when the ChameleonLabs VOC ingest endpoint is
  unreachable.
- Outbox delivery worker on a 1-minute `tasks.loop`: posts queued feedback to the
  ChameleonLabs `/api/suggestions/ingest` endpoint with a shared secret, retries
  transient failures with backoff (1m → 5m → 30m → 2h → 6h), fast-fails on 4xx
  configuration errors, and logs a one-time warning when `VOC_INGEST_SECRET` is
  not configured.
- `feedback` configuration section (`enabled`, `ingest_url`, …) and
  `llm.feedback_model`, a registry-resolved classifier model that defaults to the
  Anthropic Haiku family.
- `Docs/VOC_Ingest_Runbook.md` — end-to-end deployment and verification runbook
  for the CL-then-bot rollout order.

### Fixed
- `/report`: never pass `fields=None` to `update_report_draft`, which could clear
  an in-progress draft.

### Changed
- Version history adopted from the repo-wide `version-manager` backfill
  (0.2.0–0.18.0 reconstructed tags and changelog sections, plus 0.19.0) so this
  branch continues the existing series rather than forking a duplicate one.
- Help docs, command validator, and user feature docs updated for `/feedback` and
  `/suggest`; `AGENTS.md` database-schema list now documents `feedback_outbox`.

## [0.19.0] - 2026-07-31

### Added
- Anti-spam raid moderation: burst/coordinated-spam detection with content fingerprinting, containment, grouped ban proposals, evidence forwarding to the alert channel, and `/antispam status|enabled|channel` commands (PRs #82, #83).
- Response actions: the chatbot can react with an emoji or stay silent when a message has no clear request, gated by `llm.enable_response_actions` (PR #87).
- Model-registry integration: runtime-current model IDs via family refs, registry-driven autocomplete, `/llm upgrade` migration of stored model IDs, and Claude Fable 5 support with a Fable personality.
- Per-owner GitHub tokens and S3-hosted report assets for `/report` (issues #88, #91).
- Conversation routing on a typed `ConversationKey`, expanded context intelligence and thread management, Discord context bridge command, and streamed progress updates while ChatMaster works.
- Generated docs index page for docs.chameleonlabs.ai.

### Fixed
- `/help` no longer reveals Moderator/Admin doc links to users with only broad management permissions; elevated links are gated by the configured moderator role and Discord Administrator, and both render paths share one helper (issue #92).
- Help docs, command validator, and runtime command set brought back into parity: per-subcommand cards for `/bbs`, `/bbs_admin`, and `/repo`, first-class docs for the previously undocumented `bbs_admin contest_create_goal` and `recurring_*` commands, and removal of phantom `asset_list`/`asset_history`/`asset_delete` entries — enforced by new AST-based coverage tests (issue #92).
- LLM compatibility: self-healing for GPT-5.6 400s (`max_completion_tokens`, temperature, tools+reasoning), OpenAI ID prefixing for litellm, and empty-response notices only when the model truly returned nothing.
- Security and privacy hardening: repo-tool authorization with path containment, strict user/guild scoping and session isolation, monotonic crisis scoring with XSS-safe export, and per-owner token preference over the legacy `GITHUB_TOKEN`.

### Changed
- Version history backfilled 0.2.0–0.18.0 with reconstructed tags and changelog sections (one-time `version-manager` backfill).

## [0.18.0] - 2026-02-23

### Changed
- docs: regenerate help docs with /toolconfig command (#72)
- test: add E2E integration tests for tool pipeline

## [0.17.0] - 2026-02-23

### Added
- feat(tools): integrate AgentLoop into Discord message handler (#72)

## [0.16.0] - 2026-02-23

### Added
- feat(tools): add /toolconfig admin command (#72)

## [0.15.1] - 2026-02-23

### Changed
- refactor(llm): extract build_system_messages and build_llm_kwargs helpers (#72)

## [0.15.0] - 2026-02-23

### Added
- feat(tools): register pipeline tools and implement handlers (#72)

## [0.14.0] - 2026-02-23

### Added
- feat(config): add tool_timeout_seconds and tool_call_timeout settings (#72)

## [0.13.0] - 2026-02-23

### Added
- feat(tools): add tool pipeline core - types, registry, agent loop (#72)

## [0.12.0] - 2026-02-23

### Added
- feat: switch default models to Gemini 3 Flash Preview, add Gemini 3.1 Pro
- feat: add report labels/priority and rewrite feature docs for end users
- feat: add ODT and DOCX attachment support using stdlib-only extraction

### Changed
- docs(plans): add tool pipeline implementation plan (#72)
- docs(plans): add tool pipeline and agent loop design for issue #72
- docs: update ai-chatbot feature doc for ODT/DOCX attachment support
- refactor: derive supported file format lists dynamically from actual type sets
- docs: add comprehensive feature documentation for all 8 feature areas
- Add multi-user conversation research and notes
- Ignore generated docs in .gitignore
- Update Claude settings, add .raginclude, docs guide

## [0.11.1] - 2026-02-14

### Fixed
- fix: prevent attachment memory false positives on continuation messages (#67)

## [0.11.0] - 2026-02-13

### Added
- feat: add multi-LLM guide link to /help command
- feat: rename help files to chatmaster-* and host multi-LLM guide

### Fixed
- fix: resolve multi-LLM conversation errors with model aliases and tuple returns (#66)
- fix: add 21 missing help entries and remove 14 stale commands
- fix: replace invalid Alice/Bob examples with GPT, Gemini, Claude in multi-LLM guide

## [0.10.0] - 2026-02-12

### Added
- feat: revamp help system with hosted docs links (#63)

### Changed
- Revert "feat: add YouTube transcript tool for LLM conversations (#62)"
- Revert "feat: broaden YouTube intent detection and feed transcript to LLM (#62)"

## [0.9.0] - 2026-02-12

### Added
- feat: broaden YouTube intent detection and feed transcript to LLM (#62)

## [0.8.0] - 2026-02-12

### Added
- feat: add YouTube transcript tool for LLM conversations (#62)

### Fixed
- fix: enforce user permission and private channel filtering on all search paths

## [0.7.0] - 2026-02-11

### Added
- feat: add semantic search with embeddings, hybrid search, and admin commands (#60)

## [0.6.0] - 2026-02-11

### Added
- feat: enhance Discord search tool with date ranges, channel targeting, and caching (#60)

## [0.5.0] - 2026-02-11

### Added
- feat: add group conversation awareness for multi-user channels (#59)

## [0.4.0] - 2026-02-11

### Added
- feat: reorganize slash commands for better Discord autocomplete UX (#58)
- feat: add Chameleon Labs branding and access notes to help docs

## [0.3.1] - 2026-02-08

### Fixed
- fix: expand hush detection to catch "shhh", "shush", and other variants (#56)

## [0.3.0] - 2026-02-08

### Added
- feat: add Claude Opus 4.6 with adaptive thinking support
- feat: add markdown table formatting for Discord display
- feat: add /report pause command and interview documentation
- feat: handle file attachments during interview
- feat: detect uncertain users and offer interview mode
- feat: add /report from-thread for thread-to-issue conversion
- feat: add interview message handling with AI extraction

### Fixed
- fix: deliver whisper content directly in DMs (#55)

### Changed
- docs: update CLAUDE.md with report interview commands
- Condense CLAUDE.md command reference and cleanup
- Update settings.local.json
- Add report interview slash commands for multi-message reports
- Add report interview module with category-aware templates
- Add report_drafts table and CRUD methods for interview system
- Add implementation plan for report interview system
- Add design doc for enhanced report interview system (Issue #49)
- Add report model, image uploads, and reporter filtering
- Improve channel search and user filtering in Discord bot
- Enhance AI report creation with quick reports and duplicate detection
- Remove GUI components - bot runs headless only
- Add AI-powered report confirmation and improve issue listing
- Add report notification preferences for admins/mods
- Add AI-powered report creation and context-aware screenshot descriptions
- Add multi-repo and screenshot support to /report
- Add poll system, animated assets, and search improvements
- Clarify admin/mod permissions and adjust crisis detection
- Add markdown formatting guide to /help command
- Update admin docs, add scripts, and enable GitHub issue integration
- Add Alert API and update documentation
- Add Claude personality, channel search, and thinking messages
- Add Context Intelligence and update branding
- Improve help docs formatting and user references
- Add goal-based contest support and slash command troubleshooting
- Add contest enhancements and new leaderboard features
- Add ChameleonLabs customer registration integration
- Add personality export and improve leaderboard filtering
- Enhance contest and leaderboard commands
- Improve table formatting and add bot logo images
- Add EC2 deployment docs and guild personality override
- Update docs and admin UI for new command syntax
- Add BBS leaderboard and contest system
- Add deployment, hosting, and repo control guides
- Make multi_llm_channels command available to all users
- Update command lists and category order in BBSBot
- Send only success embed after personality update
- Add enable_tools to personality profiles and improve tool handling
- Add sent whispers view to /whispers command
- Add GitHub repo analysis tool and improve markdown formatting
- Add whisper (private message) feature to BBSBot
- Replace /act and /actors with unified /be command
- Add permission emulation and update command access
- Refactor BBS commands into grouped structure
- Update docs and code map for compliance and features
- Add chat export and file generation features
- Remove quick path for report keyword detection
- Update help docs and commands for AI features
- Suppress Discord reconnection error spam in logs
- Make news post timestamps timezone-aware for Discord
- Implement news, compliance, and privacy improvements
- Add Phase 1 compliance modules and docs
- Create COMPLIANCE_TODO.md
- Add compliance playbooks and update Discord client
- Improve chatting role removal and add detailed logging
- Add multimodal file support and update docs
- Refactor ephemeral messaging and update docs
- Add 'All' personalities option and user-friendly commands
- Add system prompt and Markdown guides to Docs
- Update fortune and who commands for user-specific data
- Add new user, moderator, and admin commands to docs
- Update settings.local.json
- Add universal web search integration and admin resync command
- Add import/export scripts and memory commands
- Update CodeMap for multi-LLM and personality features
- Add sequential number selection for personalities
- Refactor multi-LLM message handling and mention logic
- Add choices for command parameters and improve personality listing
- Display model info for personality profiles
- Add admin and moderator help documentation
- Rename and clarify invite commands
- Update example config with improved defaults
- Add workflow steps to channel invite help text
- Add Anthropic OAuth, command validation, and context compression
- Enhance personality comparison and response labeling

## [0.2.0] - 2025-09-30

### Changed
- Add personality system and related commands
- Add reports system and runtime state persistence
- Enhance security, asset management, and rate limiting
- Add documentation and expand private channel config
- Integrate PrivateAccess features and LLM support
- Update Discord config example and add new options
- Initial commit
