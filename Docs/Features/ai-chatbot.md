# AI Chatbot

## Overview

ChatMaster includes a full-featured AI chatbot that responds when you mention it by name or send it a direct message. It supports conversations with leading AI models from OpenAI, Anthropic, and Google, handles file attachments like images, PDFs, and code files, and can even search the web for current information. The bot remembers the context of your conversation within each channel, so you can ask follow-up questions naturally.

---

## Features

### Starting a Conversation

To talk to the AI, mention it in any channel where it is active:

```
@ChatMaster What's the best way to learn Python?
```

The bot will respond directly in the channel. You can then continue the conversation by mentioning it again with follow-up questions -- the AI will remember what you discussed earlier in that channel.

You can also send a **direct message** (DM) to ChatMaster. Open a DM with the bot and type your message without needing to mention it.

**Key points:**
- The bot maintains a separate conversation context for each channel and DM
- Previous messages in the channel are used as context, so follow-ups work naturally
- The bot only responds when mentioned or in DMs -- it does not read or respond to every message

---

### File Attachments

ChatMaster can analyze files you upload alongside your messages. Simply attach a file when mentioning the bot, and ask your question about it.

```
@ChatMaster What's in this image? [attach screenshot.png]
```

```
@ChatMaster Review this code for bugs [attach app.py]
```

```
@ChatMaster Summarize this document [attach report.pdf]
```

#### Supported File Types

| Category | Formats | Size Limit |
|----------|---------|------------|
| **Images** | PNG, JPEG, GIF, WebP, BMP, TIFF | 20 MB per file |
| **Documents** | PDF, ODT, DOCX, TXT, MD, CSV, HTML, JSON, XML | 10 MB per file |
| **Code** | .py, .js, .ts, .java, .c, .cpp, .cs, .rb, .go, .rs | 10 MB per file |

#### Multi-File Analysis

You can attach **multiple files** in a single message and even mix file types. For example, attach two Python files and ask the bot to compare them:

```
@ChatMaster Compare these two files [attach file1.py, file2.py]
```

#### Referencing Previous Attachments

If you shared an image or file earlier in the conversation, you can refer back to it without re-uploading. Just say something like:

```
@ChatMaster Change the background on that image
```

```
@ChatMaster What was in the previous file?
```

The bot will search recent conversation history to find the attachment you are referring to.

It only finds your own files. It looks back through the current conversation and up to 10 minutes before it began, so you can post an image first and then mention the bot about it. (On a server where the bot answers in a new thread, it looks only from the moment you mention it; reply to the image instead.) It never reaches back into a conversation that has already ended, or one you cleared with `/llm reset`.

To point at one specific file, however old, reply to your own message that holds it and mention the bot in the reply. Replying to someone else's message does not share their file with the bot.

#### Attachment Help

For a quick reference on supported formats and tips, use:

```
/help command:attachments
```

---

### Extended Thinking

Some AI models support an **extended thinking** mode that makes the AI spend more time reasoning through complex problems before answering. This is especially useful for math, logic puzzles, code debugging, and architectural decisions.

You can trigger extended thinking by including natural phrases in your message:

| Phrase | Thinking Level |
|--------|---------------|
| "ultrathink", "go all out", "full power", "no limits" | Maximum -- the AI uses its full reasoning capacity |
| "think deeply", "step by step", "think hard", "take your time", "chain of thought" | High -- thorough, careful reasoning |
| "think about this", "reason about", "analyze" | Medium -- moderate reasoning |
| "quick think", "fast think", "brief think" | Low -- light reasoning for faster responses |

**Example:**

```
@ChatMaster ultrathink -- Is this algorithm correct for finding shortest paths in a weighted graph with negative edges?
```

```
@ChatMaster Step by step, walk me through how this SQL query works
```

**Which models support extended thinking:**

| Provider | Models with Thinking Support |
|----------|------------------------------|
| OpenAI | o1, o1-pro, o3, o3-pro, o3-mini, o4-mini, GPT-5.2, GPT-5.2 Pro |
| Anthropic | Claude Opus 4.6, Claude 4.5 Opus, Claude 4.5 Sonnet, Claude 4 Opus, Claude 4 Sonnet |
| Google | Gemini 3.1 Pro Preview, Gemini 3 Flash Preview, Gemini 3, Gemini 2.5 Pro, Gemini 2.5 Flash, Gemini 2.5 Flash Lite |

If you request extended thinking with a model that does not support it, the bot will still answer your question -- it just will not use the special reasoning mode.

---

### Web Search

Some AI personalities have **web search** enabled, allowing the bot to look up current information before answering. When a personality has search enabled, the bot automatically detects questions that need up-to-date information (questions about recent events, current news, "today", "latest", etc.) and searches the web.

**Supported search methods:**
- **Provider-native search** -- Anthropic and Google models execute web searches directly on the provider's servers, using their own search infrastructure (no third-party API required). Anthropic uses its built-in web search tool; Google uses Google Search natively.
- **Serper search** -- used as a fallback for models or configurations that do not support native search.

The bot automatically selects the best search method for the active model. You do not need to do anything special to trigger a search. If the active personality has search enabled and your question looks like it needs current information, the bot will search automatically.

To see which personalities have search enabled, use:

```
/actors
```

Personalities with web search will be indicated in the listing.

---

### Supported AI Models

ChatMaster connects to multiple AI providers, giving you access to a wide range of models. The active model depends on which **personality** is selected (see the Personalities documentation).

#### OpenAI Models

| Model | Best For |
|-------|---------|
| GPT-5 | General-purpose conversations, writing, analysis |
| GPT-5.2 / GPT-5.2 Pro | Reasoning tasks with thinking support; Pro for maximum capability |
| GPT-5.2 Instant | Fast, low-cost tasks where speed matters |
| GPT-4.1 / GPT-4.1 Mini / GPT-4.1 Nano | Capable general assistant with up to 1M token context |
| GPT-4o / GPT-4o Mini | Multimodal conversations with images |
| o1 / o1 Pro | Deep reasoning, math, and logic |
| o3 / o3 Pro / o3 Mini | Advanced reasoning with flexible effort levels |
| o4 Mini | Fast, efficient reasoning |

#### Anthropic Models

| Model | Best For |
|-------|---------|
| Claude Opus 4.6 | Latest flagship -- code, analysis, adaptive thinking (128K output) |
| Claude 4.5 Opus | Creative writing, nuanced reasoning |
| Claude 4.5 Sonnet | Balanced speed and intelligence |
| Claude 4 Opus / Sonnet | Strong all-around performance |
| Claude 3.5 Sonnet | Fast, efficient responses |

#### Google Models

| Model | Best For |
|-------|---------|
| Gemini 3.1 Pro Preview | Most advanced reasoning, 1M token context |
| Gemini 3 Flash Preview | Fast, frontier-class performance at lower cost |
| Gemini 3 | Latest production model with thinking and large context |
| Gemini 2.5 Pro / Flash / Flash Lite | Reasoning with massive context windows |
| Gemini 2.0 Pro / Flash | Large context, general purpose |
| Gemini 1.5 Pro / Flash | Long documents, large context (legacy) |

#### Browsing Available Models

You can explore available models with these commands:

```
/llm models                              -- List all configured models
/llm models_search pattern:claude        -- Search by name (* matches anything)
/llm models_capabilities                 -- View model capabilities
```

---

### Rate Limiting

To keep things fair for everyone, ChatMaster limits how many AI messages each user can send per minute. The default limit is **4 messages per minute** per user, but server administrators can adjust this.

If you hit the rate limit, the bot will let you know. Simply wait a moment before sending your next message.

---

### Session Management

#### Silencing the Bot

If you want the bot to stop responding in a channel temporarily, use:

```
/hush
```

The bot will stop replying to messages in that channel. To resume the conversation, simply mention the bot again:

```
@ChatMaster Are you still there?
```

#### Exporting Your Conversations

You can download a copy of your AI conversation history:

```
/chat_export
```

This exports your messages and the bot's replies so you can save them for reference. You can choose different formats:

```
/chat_export limit:500 format:markdown
```

#### Viewing Your Usage

To see statistics about your AI usage (how many messages, which models, etc.):

```
/llm stats
```

---

### AI Memory

ChatMaster can remember things across conversations. Over time, the bot learns your preferences and recalls relevant context from past interactions.

When you ask about something you said earlier ("remember when…", "what did I say before?"), the bot looks back only through your own conversation with it in that channel, across your earlier sessions. It does not read other people's conversations with the bot. In a thread, everyone shares one conversation, so the thread's whole history counts.

**Managing your memories:**

```
/memory list                    -- See what the bot remembers about you
/memory list explicit_only:True -- Show only memories you explicitly asked it to remember
/memory delete memory_id:123    -- Remove a specific memory
/memory export format:html      -- Export all your memories
```

---

### AI Personalities

ChatMaster offers multiple AI **personalities** -- each with a unique speaking style, knowledge focus, and underlying model. Switch between them to get different perspectives.

```
/be                             -- List the personalities this server has
/be <name or number>            -- Switch to one (e.g. /be Claude, if your server has it)
/personality show               -- View details about the current personality
```

For full details on personalities, see the [Personalities documentation](personalities-and-multi-llm.md).

---

## Common Questions

**Q: How do I start talking to the bot?**
Mention the bot by name in any channel where it is active (for example, `@ChatMaster hello`) or send it a direct message.

**Q: Does the bot read all my messages?**
No. The bot only reads and responds to messages where it is directly mentioned or messages sent as DMs. It does not monitor general channel conversations.

**Q: Why is the bot not responding?**
There are a few possible reasons:
- The bot may be hushed in that channel (try mentioning it to wake it up)
- The channel may be excluded from bot responses (ask a moderator)
- You may have hit the rate limit (wait a moment and try again)
- The AI service may be temporarily unavailable

**Q: Can I attach multiple files at once?**
Yes. You can attach several files in a single message and even mix different types (images, code, documents). The bot will analyze all of them together.

**Q: What happens if my file is too large?**
Images must be under 20 MB and documents/code files must be under 10 MB. If a file exceeds the limit, the bot will let you know. Try compressing or splitting the file.

**Q: How do I make the bot think harder about a problem?**
Include a thinking phrase in your message, like "think deeply", "step by step", or "ultrathink". This works with models that support extended thinking (most modern models from OpenAI, Anthropic, and Google).

**Q: Can the bot search the internet?**
Some personalities have web search enabled. When you ask a question that needs current information, those personalities will automatically search the web. Use `/actors` to see which personalities support web search.

**Q: How do I stop the bot from replying?**
Use `/hush` to silence the bot in the current channel. Mention it again when you want it to resume. Saying "hush" or "be quiet" also works when you mention the bot or reply to it, in a DM, in a multi-personality channel, or while you have a conversation going with it (in that case it hushes even if you meant someone else). Outside those cases the bot ignores those words, so telling a friend to be quiet doesn't make it reply.

**Q: Can I change which AI model the bot uses?**
Yes, by switching personalities with `/be`. Each personality uses a specific model. Use `/actors` to see the available options and which model each one uses.

**Q: Is my conversation private?**
Conversations in server channels are visible to other members of that channel, just like any other Discord message. DMs with the bot are private between you and the bot. Use `/privacy info` for full privacy details and `/privacy export` to download your data.

**Q: How do I export my chat history?**
Use `/chat_export` to download your conversation history. You can specify a format (`markdown`, `html`) and limit how many messages to include.

---

*ChatMaster is developed by Chameleon Labs. For more help, use `/help` in Discord or visit [docs.chameleonlabs.ai](https://docs.chameleonlabs.ai).*
