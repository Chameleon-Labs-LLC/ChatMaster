# Multi-LLM Conversations - User Guide

ChatMaster supports **multi-personality AI conversations** where multiple AI personalities respond to your messages in turn, creating a dynamic group chat experience with artificial intelligence.

## 🎭 How It Works

### Starting a Conversation

Mention **any personality name** or **ChatMaster** in your message to start a multi-LLM conversation:

**Examples:**
- `"Hey Sysop, what do you think?"` → Triggers Sysop personality
- `"@ChatMaster help me"` → Triggers 2-4 random personalities
- `"Let's hear from Einstein and Tesla"` → Both personalities respond in order

### Real-Time Response Flow

Here's what you'll see when personalities respond:

```
You: "Hey Sysop, what's the best BBS from the 90s?"
   ↓
[ChatMaster is typing...]
   ↓
🎭 Sysop
Major BBS on Galacticomm, hands down. Those door games were legendary...
   ↓
[2-5 second delay, typing indicator...]
   ↓
🎭 TechieHelper
Well, I'd say Wildcat! BBS had better file management...
   ↓
[2-5 second delay...]
   ↓
🎭 RetroGamer
Don't sleep on WWIV! The messaging system was ahead of its time...
```

**Key Features:**
- Each personality responds **one at a time** (not all at once)
- **Random 2-5 second delays** between responses for natural conversation flow
- Responses appear **immediately** as they're generated
- Each response is in a **separate message** with the personality's name

## 📋 Available Commands

### Personality Management

**Create a New Personality:**
```
/personality_create name:Sysop description:Grumpy BBS admin
  system_prompt:You are a grumpy 90s BBS sysop
```

**Edit an Existing Personality:**
```
/personality_edit personality:Sysop description:Even grumpier BBS admin
/personality_edit personality:Helper temperature:0.9
```

**Delete a Personality (Soft-Delete):**
```
/personality_delete personality:OldPersonality
```
*Note: Deleted personalities are marked as unavailable but can be restored with `/personality_restore` (admin only).*

**Restore a Deleted Personality (Admin Only):**
```
/personality_restore personality_id:42
```
*Restores a previously deleted personality, making it available for use again.*

**List All Personalities:**
```
/actors
```

**Set Your Personal Bot Personality:**
```
/act personality:Sysop
```

### Conversation Controls

**Continue the Conversation:**
```
/continue              # Continue for 3 more rounds (default)
/continue rounds:5     # Continue for 5 more rounds
```

**Stop the Conversation:**
```
/stop                  # Only the starter or moderators can stop
```

**Configure Channel Settings (Moderators Only):**
```
/configure_channel max_rounds:5                    # Set max rounds before requiring /continue
/configure_channel compression_threshold:15        # Set context compression threshold
/configure_channel max_rounds:3 compression_threshold:10
```

## ⚙️ How Conversations Work

### Conversation Rounds

- **Default**: Personalities respond for **3 rounds** then pause
- Each round = all mentioned personalities respond once
- Use `/continue` to add more rounds
- Use `/stop` to end early

### Context Compression

- After **10 messages** (configurable), ChatMaster compresses the conversation history
- Uses AI to create a summary of previous context
- **Dynamic retention**: Automatically calculates messages to keep based on active participants
  - Formula: `min(max_limit, num_personalities + num_active_users + 2)`
  - Example: 4 personalities + 3 active users = keeps 9 messages (4+3+2)
  - Tracks active users automatically as they join the conversation
  - Maximum configurable in `config.yaml` (default: 20 messages)
- Prevents token limit issues in long conversations
- Threshold can be changed per-channel by moderators

### Dynamic vs. Explicit Personalities

**Explicit (you choose):**
```
"What do you think, Sysop and TechieHelper?"
→ Sysop and TechieHelper respond in that order
```

**Dynamic (ChatMaster chooses):**
```
"@ChatMaster what should I do?"
→ ChatMaster selects 2-4 random personalities to respond
```

## 🎨 Response Format

Each personality response appears as an **embed**:

```
┌─────────────────────────────────┐
│ 🎭 Personality Name             │
├─────────────────────────────────┤
│ The actual response text from   │
│ the AI personality appears here │
│                                 │
│ Multi-LLM Conversation          │
└─────────────────────────────────┘
```

This makes it easy to see which personality is speaking.

## 💡 Tips & Best Practices

1. **Start specific**: Mention personalities by name to control who responds
2. **Use /continue wisely**: Don't let conversations run too long without compression
3. **Create diverse personalities**: Mix different styles, tones, and expertise
4. **Set good prompts**: The `system_prompt` defines the personality's behavior
5. **Experiment with temperature**: Lower (0.3-0.5) = more focused, Higher (0.8-1.0) = more creative

## 🛠️ Advanced Features

### Model Overrides

Each personality can use a different AI model:
```
/personality_create name:GPT5Expert model:gpt-5-chat-latest ...
/personality_create name:ClaudeExpert model:claude-sonnet-4-6 ...
```

### Temperature Settings

Control response randomness per-personality:
- `0.3` - Very focused and deterministic
- `0.7` - Balanced (default)
- `1.0` - Very creative and random

### Guild-Specific vs. Global Personalities

- **Guild-specific**: Only available in one server
- **Global**: Available everywhere (admins only)

## 📊 Monitoring

**View Conversation Settings:**
```
/configure_channel    # Shows current settings for the channel
```

**Check Available Personalities:**
```
/actors               # Lists all personalities you can use
```

## ❓ Troubleshooting

**Q: Personalities aren't responding**
- Make sure you spelled the personality name correctly
- Check `/actors` to see available personalities
- Try mentioning ChatMaster to trigger dynamic mode

**Q: Conversation stopped after 3 rounds**
- This is normal! Use `/continue` to keep going
- Moderators can increase `max_rounds` via `/configure_channel`

**Q: Responses are getting slow**
- Context might be too long - compression happens automatically at the threshold
- Use `/stop` to end and start fresh
- Moderators can lower `compression_threshold`

**Q: Can't stop a conversation**
- Only the person who started it or moderators can use `/stop`
- Let it finish its rounds naturally

## 🚀 Getting Started

1. **Create your first personality:**
   ```
   /personality_create name:MyBot description:Helpful assistant
     system_prompt:You are a helpful and friendly AI assistant
   ```

2. **Start a conversation:**
   ```
   "Hey MyBot, tell me a joke"
   ```

3. **Enjoy the multi-AI chat experience!**

---

*For more help, use `/help` or ask in your server's support channel.*
