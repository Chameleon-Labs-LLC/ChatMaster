# Personalities & Multi-LLM Conversations

## Overview

ChatMaster offers multiple AI personalities, each with its own speaking style, expertise, and temperament. You can switch between personalities to get different perspectives, or use Multi-LLM mode to have several personalities discuss a topic together in a single channel -- like a group conversation with different AI minds.

---

## Features

### Browsing Personalities

Use `/be` to see all available personalities. Each entry shows the personality's name, a short description, and any special capabilities (such as web search or GitHub analysis).

```
/be
```

You can also view full details about a specific personality, including its description, speaking style, and the model powering it:

```
/personality show personality:Sysop
```

To download a complete personality reference in HTML or PDF format:

```
/personality show personality:all format:html
```

### Switching Personalities

To switch the bot's personality for your own conversations, use `/be` followed by a personality name or number from your server's `/be` list:

```
/be <name>
/be 3
```

You can also use `/personality select`, which works the same way:

```
/personality select personality:<name>
```

Once you switch, all your conversations with the bot will use that personality's speaking style and behavior until you switch again. Your personality choice is personal -- it does not affect other users.

If you have not chosen a personality, the bot uses the server's default personality.

### Personalities You May Find

Each server has its own list, and admins can create, edit and delete personalities, so run `/be` to see what your server actually has. The setup scripts can create these, but none of them is guaranteed to exist on a given server:

| Personality | Style | Best For |
|-------------|-------|----------|
| **Default** | The standard helpful, concise assistant | General questions, casual conversation |
| **Sysop** | Authoritative, technical, no-nonsense admin | System questions, technical topics |
| **ChatBot 3000** | Quirky, enthusiastic 90s AI | Fun conversations, retro tech trivia |
| **Dial-Up Dan** | Nostalgic modem-era guide with patience | Lighthearted help, internet history |
| **Arcade Ace** | Energetic gamer with competitive spirit | Gaming discussions, quests and challenges |
| **Mailbox Mike** | Formal, organized message board moderator | Structured answers, email and forum topics |
| **SupportBot** | Repository-aware tech support specialist | Bug reports, codebase questions |
| **Claude** | Coder-friendly AI for developers | Code review, debugging, architecture |

Your server may also have additional custom personalities created by admins.

---

### Multi-LLM Conversations

Multi-LLM mode lets you have a group conversation where multiple AI personalities respond to your messages in turn. Each personality brings its own perspective, creating a dynamic roundtable discussion.

#### Starting a Group Conversation

Mention personality names in your message to invite them into the conversation:

```
Hey Sysop and Dial-Up Dan, what was the best BBS software?
```

Both Sysop and Dial-Up Dan will respond one at a time, with short pauses between responses to create a natural conversation flow.

You can also mention @ChatMaster without naming specific personalities. In that case, the bot selects 2-4 random personalities to respond.

```
@ChatMaster What do you think about AI art?
```

#### How the Conversation Flows

1. You post your message mentioning one or more personalities.
2. Each personality responds in turn, one at a time.
3. Between responses, you will see typing indicators and short 2-5 second delays that simulate natural conversation pacing.
4. After all personalities have responded, that counts as one "round."
5. The conversation runs for 3 rounds by default, then pauses.
6. Personalities do not read code repositories during a multi-LLM conversation, whatever their Tools setting says. Ask a personality directly in normal chat for repository questions.

#### Joining an Active Conversation

You can jump into an active multi-LLM conversation at any time by sending a message in the channel. Your message is added to the conversation context, and the personalities will take it into account in their next round of responses.

#### Extending a Conversation

When the conversation reaches its round limit, you will see a notice that it has completed. To keep going:

```
/multi_llm continue
/multi_llm continue rounds:5
```

The default is 3 additional rounds if you do not specify a number.

#### Stopping a Conversation

To end a conversation early:

```
/multi_llm stop
```

Only the person who started the conversation or a moderator can stop it.

#### Staying Quiet with /hush

`/hush` (or saying "hush") also applies to multi-LLM channels: while you are
hushed, mentioning a personality name in ordinary conversation (for example,
discussing "Claude") will not start a new group conversation from your
messages. To resume, @mention the bot in a message.

#### Viewing Available Personalities in a Channel

To see which personalities are available for multi-LLM conversations in a channel:

```
/personalities
/personalities channel:#ai-chat
```

#### Reading the Full Guide

For a comprehensive guide with examples and troubleshooting, use:

```
/multi_llm guide
```

This displays an interactive guide directly in Discord.

---

### Thinking Messages

While the bot processes your request, it displays whimsical status messages to let you know it is working. These range from retro-themed phrases like *"Buffering thoughts at 56k..."* and *"Querying the mainframe..."* to playful ones like *"Untangling the thought spaghetti..."* and *"Pondering the imponderables..."*

You can toggle these messages on or off and set the pause before the answer:

```
/claude                       # View your current thinking message settings
/claude enabled:on            # Turn thinking messages on
/claude enabled:off           # Turn thinking messages off
/claude delay:2.5             # Pause 2.5 seconds before the answer
/claude enabled:on delay:3    # Turn on with a 3-second pause
```

The delay is a pause between the thinking message and the answer; the thinking message itself stays in the channel. You can set it anywhere from 0 to 10 seconds, where 0 means no pause.

Until you change them, your settings follow the bot-wide default that the bot's operator sets (on, with a 1-second pause, unless they changed it).

---

### The Claude Personality

Claude is a special personality designed for developers and technical users. It is powered by Anthropic's Claude model and is optimized for:

- **Code review** -- paste code and get feedback on correctness, style, and potential issues
- **Debugging** -- describe a problem and Claude walks you through systematic troubleshooting
- **Architecture discussions** -- explore design trade-offs and best practices
- **Technical explanations** -- learn concepts with concrete examples

If your server has the Claude personality (run `/be` to check), switch to it with:

```
/be Claude
```

Claude has web search enabled, so it can look up current documentation and references. It also has access to GitHub repository tools when repos have been indexed on your server.

Claude's communication style is warm but professional. It prefers showing working code over abstract explanations, points out edge cases proactively, and is comfortable saying "I don't know" when something is uncertain.

---

## Common Questions

**Q: How do I see all available personalities?**
Use `/be` with no arguments. You will see a numbered list of every personality, along with descriptions and any special capabilities they have.

**Q: Does switching personalities affect other users?**
No. Your personality choice is personal. Other users keep their own selected personality. The server default applies to anyone who has not chosen one.

**Q: Can I talk to multiple personalities at once?**
Yes. Mention multiple personality names in your message (for example, "Hey Sysop and Claude, what do you think?") and each will respond in turn. This is the Multi-LLM feature.

**Q: What happens when a multi-LLM conversation reaches its round limit?**
The bot posts a notice that the conversation is complete. You can use `/multi_llm continue` to add more rounds, or `/chat_export` to download the conversation history.

**Q: Can I jump into someone else's multi-LLM conversation?**
Yes. Just send a message in the channel while a conversation is active. Your message will be included in the context for the next round of personality responses.

**Q: Why did the conversation stop after 3 rounds?**
Conversations pause after a set number of rounds (3 by default) to prevent runaway discussions. Use `/multi_llm continue` to keep going.

**Q: What are thinking messages?**
These are the brief, playful status messages you see while the bot is generating a response (things like *"Spinning up the thought drives..."*). Use `/claude` to toggle them on or off and set the pause before the answer.

**Q: How is Claude different from other personalities?**
Claude is specifically tuned for programming and technical work. It uses Anthropic's Claude model, has web search capabilities, and follows a communication style optimized for code-related conversations. Other personalities focus on different themes like retro computing, gaming, or general assistance.

**Q: Can I use `/personality show` to see what model a personality uses?**
Yes. Running `/personality show personality:Claude` (or any other name) displays the full configuration, including the model, temperature, and whether web search is enabled.

**Q: Who can create new personalities?**
Creating, editing, and deleting personalities requires moderator or admin permissions. Regular users can browse and switch between existing personalities.

---

*ChatMaster is developed by Chameleon Labs. Visit [docs.chameleonlabs.ai](https://docs.chameleonlabs.ai) for full documentation.*
