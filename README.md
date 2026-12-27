<p align="center">
  <img src="Images/Bot%20Logo-transparent.png" alt="ChatMaster logo" width="200">
</p>

# ChatMaster

**[Interactive user documentation](https://chameleon-labs-llc.github.io/ChatMaster/)** · **[Server registry](Docs/Server_Registry.md)**: find a ChatMaster community, or list your own server.

**Version 0.37.11**

A Discord bot that combines retro BBS features, private channel management, and an AI chatbot with multiple personalities.

## Quick Start
- Python 3.12+. Create a venv and install:
  - Linux/macOS: `python -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`
  - Windows (PS): `python -m venv .venv; .\\.venv\\Scripts\\Activate.ps1; pip install -r requirements.txt`
  - `requirements.txt` is a hashed lock, so pip checks every file's hash. Install it on its own: adding another package to the same `pip install` fails. To change dependencies, edit `requirements.in` and run `sh Scripts/lock_requirements.sh`.
- Configure ChatMaster in `config.yaml` (copy from `config.example.yaml`): set `discord.token`, `discord.guild_id`, `discord.access_role_id`, optional `discord.private_category_id`, and `discord.command_scope` (guild|global).
- For the chatbot, configure `llm` in `config.yaml` (model + API key). Supported via [litellm]: OpenAI (e.g. `gpt-5-latest`), Anthropic (`claude-3-5-sonnet-latest`), and Gemini (`gemini-1.5-pro-latest`). Set `OPENAI_API_KEY`/`ANTHROPIC_API_KEY`/`GEMINI_API_KEY` env or place keys in `config.yaml`.
- Run the ChatMaster bot: `python main.py [--scope guild|global]`

## Bot Setup and Permissions
- Create one application + bot (ChatMaster) in the Discord Developer Portal.
- Put the token in `config.yaml` (`discord.token`) or set `DISCORD_TOKEN` env.
- Intents: enable “Server Members” and “Presence” in Developer Portal.
- Intents (chatbot): also enable “Message Content” so the bot can read follow-up messages without explicit mentions.
- Scopes: `bot`, `applications.commands`.
- Permissions: Manage Roles, Manage Channels, Send Messages, Read Message History, Use Application Commands.
- Role hierarchy: the bot’s role must be above the access role (`discord.access_role_id`).
- The old PrivateAccess bot is deprecated.

## Private Channels (`/private` group) Configuration
- What it does
  - `/private mine` finds your private text channel and links you to it. If you don't have one, it creates one automatically.
  - Channels are hidden from `@everyone` and visible to the channel owner; if an access role is configured, members with that role can also see them.
  - Ownership is stored in the app DB so admins can transfer ownership with `/private transfer`.

- Minimal checklist
  1) Create an "access" role (e.g., `Private Access`) in your server.
  2) Create a category (e.g., `# Private`) where private channels should live.
  3) Invite the bot with permissions: Manage Channels, Manage Roles, Send Messages, Read Message History, Use Application Commands.
  4) In `config.yaml`, set `discord.guild_id`, `discord.access_role_id`, and optionally `discord.private_category_id`.
  5) Start the bot, then run `/private set_category category:#Private` if you didn't set `discord.private_category_id`.
  6) Members can run `/private mine` to jump to or create their channel; `/toggleaccess` gives them the access role to see the private area.

- Configure `config.yaml`
  - `discord.guild_id`: your server ID.
  - `discord.access_role_id`: the role that controls access to the private area. The bot uses this for `/toggleaccess` and channel visibility.
  - `discord.private_category_id` (optional): the default category for created private channels. You can also set this at runtime with `/private set_category`.
  - `discord.command_scope`: `guild` (fast updates while testing) or `global`. `guild` needs `discord.guild_id`; without one the bot stops at startup with an error instead of publishing its commands to every server. Run `python main.py --scope global` to publish globally on purpose.
  - Tip: enable Developer Mode in Discord → right‑click server/role/category → Copy ID.

- Discord role & category permissions
  - Bot's role must be above the access role in Role Hierarchy so it can grant/remove it.
  - Category setup (recommended):
    - On the private category, set `@everyone` → View Channel: Off (hidden by default).
    - Grant the access role View/Send/Read History: On (members with this role can see all private channels if you want a "shared private area").
    - For truly one‑to‑one channels (only owner + mods): leave `discord.access_role_id` unset or `0`. The bot then grants access only to the owner (and itself). If an access role is configured, the bot will explicitly add it to each channel, making those channels visible to anyone with that role regardless of category settings.
  - The bot always adds per‑channel overwrites so it retains Manage Channels and visibility even if the category is locked. If the category sync would block this, the bot desyncs the channel and re‑applies overwrites.

- What permissions the bot sets on created channels
  - `@everyone`: View Channel = Off
  - Access role (if configured): View/Send/Read History = On
  - Channel owner: View/Send/Read History = On
  - Bot user (+ its top role): View/Send/Read History = On, Manage Channels = On

- Using the commands
  - `/private mine`: jump to your channel or create it under the default category if one does not exist.
  - `/private create name [category]`: create a private channel with a chosen name, optionally under a different category.
  - `/toggleaccess`: add/remove the access role on yourself to show/hide the private area.
  - `/private set_category category`: set the default category used by `/private mine` and `/private create`.
  - `/private category`: display the current default category.
  - `/private transfer channel new_owner`: transfer channel ownership (updates stored owner and explicit overwrites).

- Limits and keys (optional, for admins/mods)
  - By default, members are limited to one private channel each.
  - Grant key `private_multi` to allow a member to create multiple private channels: `/key grant user:@member key:private_multi uses:0 minutes:0`.
  - Deny creation by granting `no_private` (useful for temporary restrictions).
  - Moderators can manage keys with `/key grant`, `/key revoke`, `/key list`. Members can view theirs with `/key mine`.

- Common pitfalls & troubleshooting
  - "Missing Manage Channels or role hierarchy insufficient."
    - Ensure the bot was invited with Manage Channels and its role is above the access role.
  - Member can't see the channel after `/private mine`.
    - If you rely on the access role for visibility, confirm the member has it (use `/toggleaccess`). If you want owner‑only channels, don't grant the access role at the category.
  - Category not set or wrong category used.
    - Set `discord.private_category_id` in `config.yaml` or run `/private set_category` after startup. Verify with `/private category`.
  - "You are not allowed to create private channels."
    - The member has a `no_private` key. Revoke it with `/key revoke` if appropriate.

## Testing
- After start, look for “Logged in as …” and “Synced N commands.”
- In your configured guild, press `/` and try the commands below.

## Slash Commands

Commands are organized into groups for easier discovery. Use `/help` for complete command list.

- **General**
  - `/help [command]` (ephemeral): Show available commands with autocomplete
  - `/hush` (ephemeral): Silence the chatbot until mentioned again
  - `/ping`: Health check

- **Multi-LLM Chat** (`/multi_llm` group - Admin)
  - `/multi_llm add <personality>`: Add an AI personality to multi-LLM channel
  - `/multi_llm remove <personality>`: Remove a personality from channel
  - `/multi_llm list [channel]`: Show configured models for a channel
  - `/multi_llm clear [channel]`: Remove multi-LLM config from channel
  - `/multi_llm channels`: List all multi-LLM enabled channels
  - `/multi_llm guide`: Show the Multi-LLM conversation guide
  - `/continue [rounds]`: Continue multi-LLM conversation
  - `/stop`: Stop active multi-LLM conversation
  - `/personalities`: Show available AI personalities in channel

- **Personality Management** (`/personality` group)
  - `/be [name]`: List or set personality
  - `/personality show <name>`: Show full personality details
  - `/personality create`: Create new personality (admin)
  - `/personality edit <name>`: Edit personality (admin)
  - `/personality delete <name>`: Delete personality (admin)
  - `/personality restore <name>`: Restore deleted personality (admin)
  - `/personality default <name>`: Set server default (admin)

- **Private Channels** (`/private` group)
  - `/private create <name> [category]`: Create your private channel
  - `/private mine`: Jump to or create your private channel
  - `/private set_category <category>`: Set default category (bot admin, Manage Channels or Administrator)
  - `/private category`: Show current private category (bot admin, Manage Channels or Administrator)
  - `/private transfer <channel> <new_owner>`: Transfer ownership (bot admin, Manage Channels or Administrator)
  - `/toggleaccess`: Toggle access role on yourself
  - `/invite_server`: Get server invite link
  - `/invite_channel <user> [channel]`: Grant member access to channel
  - `/uninvite_channel <user> [channel]`: Remove member's access

- **Channel Management** (`/channel` group)
  - `/channel join <channel>`: Join a key-protected channel
  - `/channel check <channel>`: Check if you have access (moderator)
  - `/channel require_key <channel> <key>`: Set key requirement (moderator)
  - `/channel remove_key <channel>`: Remove key requirement (moderator)
  - `/channel exclude <channel>`: Exclude from bot responses (moderator)
  - `/channel include <channel>`: Re-enable bot responses (moderator)
  - `/channel list_excluded`: Show excluded channels (admin)
  - `/channel list_included`: Show LLM-enabled channels (admin)

- **Key Management** (`/key` group)
  - `/key grant <user> <key> [uses] [minutes] [global_key]`: Grant key (moderator)
  - `/key revoke <user> <key> [global_key]`: Revoke key (moderator)
  - `/key list <user>`: List user's keys (moderator)
  - `/key mine`: Show your own keys

- **BBS Features** (`/bbs` and `/bbs_admin` groups)
  - `/bbs location <text>`: Save your location
  - `/bbs where [user]`: Show stored location
  - `/bbs post <title> <body> [channel]`: Post titled message
  - `/bbs scan [board]`: Show all bound boards
  - `/bbs subscribe <board>`: Subscribe to board notifications
  - `/bbs unsubscribe <board>`: Unsubscribe from notifications
  - `/bbs search <keywords>`: Search messages in boards
  - `/bbs leaders [type]`: Show BBS leaderboards
  - `/bbs_admin bind <channel>`: Bind channel as board (moderator)
  - `/bbs_admin unbind <channel>`: Unbind board channel (moderator)
  - `/bbs_admin list`: List all bound boards (moderator)
  - `/quote [criteria]`: Get an AI-generated quote

- **Repository Management** (`/repo` group)
  - `/repo index <url>`: Index GitHub repository (moderator)
  - `/repo list`: List indexed repositories
  - `/repo status`: Show indexing status
  - `/repo remove <repo>`: Remove repository (admin)
  - `/repo access <repo> <level> user|role|channel`: Manage access for a member, role or channel (admin)
  - `/repo audit <repo>`: View audit logs (admin)

- **News** (`/news` group)
  - `/news view [count]`: Show recent announcements
  - `/news edit [id]`: Add/edit news item (admin)
  - `/news delete <id>`: Delete news item (admin)
  - `/news list`: List all news with IDs (admin)

- **Memory** (`/memory` group)
  - `/memory list`: View your stored memories
  - `/memory delete <id>`: Delete a memory
  - `/memory export`: Export memories as file

- **LLM Stats** (`/llm` group)
  - `/llm stats`: Show LLM chat statistics
  - `/llm history <user>`: Show user's LLM history (moderator)
  - `/llm export <user>`: Export history to CSV (moderator)

- **Privacy** (`/privacy` group)
  - `/privacy info`: View privacy policy
  - `/privacy export`: Export your data (GDPR)
  - `/privacy delete`: Request data deletion (GDPR)
  - `/privacy compliance`: View compliance measures

## Logs & Troubleshooting
- Startup warning “Privileged message content intent is missing” is expected for slash‑only bots.
- If using the chatbot, you must enable Message Content intent in the Developer Portal; otherwise the bot can only read DMs and messages that directly mention it.
- 401/“Improper token” errors mean the token is invalid or revoked—reset in Developer Portal and update `.env`.
- Permission errors when toggling roles: ensure Manage Roles permission and role hierarchy (bot role above access role).

## Chatbot Behavior (mention‑gated)
- The bot replies only when mentioned first in a channel, or in DMs. After being mentioned, it continues in that channel until you use `/hush`.
- You can type `/follow_me` in any channel to continue the conversation there without mentioning each time.
- While waiting on the LLM, the bot shows a typing indicator.
- Rate limiting: configurable per user per minute (`llm.per_minute_limit`, default 4).
- Safety: if a provider returns a safety/policy block, the bot logs details, disables LLM access for that user, and DMs admins listed in `llm.admin_user_ids`.
- Personalities: Each user can select their own personality with `/act`. The bot maintains separate personality settings per user and per guild.
- Conversation history: Only sent to LLM when detecting hush/quiet requests. Most requests are stateless for faster responses.

## Web Search Capabilities

ChatMaster personalities can be configured with web search capabilities, allowing them to access current information beyond their training data.

**⚠️ ToS Compliance**: Only Claude and OpenAI native search methods are supported. Brave, Gemini grounding, and Perplexity have been removed due to Terms of Service restrictions on passing search results to AI systems.

### Available Search Methods

Configure search per personality using `/personality create` or `/personality edit`:

#### 1. **None** (Default)
```bash
/personality edit personality:Helper search_method:none enable_search:false
```
- **Cost**: Free
- **Setup**: None required
- **Best for**: General chatbot use without web access
- **Limitations**: Responses limited to training data (knowledge cutoff)

#### 2. **Claude** (Native Google Search) ✅ ToS Compliant
```bash
/personality edit personality:Analyst search_method:claude enable_search:true
```
- **Cost**: $10 per 1,000 searches + standard token costs
- **Setup**: Uses existing Anthropic API key (already configured for chatbot)
- **Works with**: Claude 3.5+, Claude 4+
- **Best for**: High-quality research with Claude's reasoning
- **How it works**: Native Google Search integration with agentic multi-step searches
- **Advantages**:
  - Agentic behavior - can perform multiple refined searches
  - Automatic citations from sources
  - Claude's advanced reasoning applied to search results
  - Available as of May 2025
- **ToS**: ✅ Anthropic Commercial Terms explicitly allow API chatbots and multi-user applications
- **Supported models**:
  - `claude-sonnet-4-6` (Sonnet 4.5)
  - `claude-opus-4-1-20250805` (Opus 4.1)
  - `claude-sonnet-4-6` (Sonnet 4)

#### 3. **OpenAI** (Native Web Search - Preview) ✅ ToS Compliant
```bash
/personality edit personality:Assistant search_method:openai enable_search:true
```
- **Cost**: Standard token pricing (included in API costs)
- **Setup**: Uses existing OpenAI API key (already configured for chatbot)
- **Works with**: Select OpenAI models (preview feature)
- **Best for**: OpenAI ecosystem integration
- **How it works**: Built-in web search for supported models
- **Advantages**:
  - Integrated into ChatGPT search experience
  - No additional costs beyond standard tokens
  - Seamless integration with OpenAI models
- **ToS**: ✅ OpenAI Services Agreement explicitly allows Discord bots and multi-user applications
- **Limitations**:
  - Preview/limited availability
  - Not all models support it yet
- **Supported models** (check OpenAI docs for current list):
  - `gpt-4o-search-preview` (when available)
  - May require specific model versions

### Quick Setup Examples

**Create a research-focused personality with Claude Search:**
```bash
/personality create \
  name:"Web Researcher" \
  description:"Researches current events and topics" \
  system_prompt:"You are a thorough researcher who searches the web for accurate, up-to-date information. Always cite your sources." \
  search_method:claude \
  enable_search:true
```

**Switch existing personality to use OpenAI native search:**
```bash
/personality edit \
  personality:Helper \
  search_method:openai \
  enable_search:true
```

**Disable search for a personality:**
```bash
/personality edit \
  personality:Helper \
  search_method:none \
  enable_search:false
```

### Search Method Comparison

| Method | Cost | API Key | Works With | ToS Status | Best Use Case |
|--------|------|---------|------------|------------|---------------|
| **None** | Free | None | All models | ✅ N/A | General chat without web access |
| **Claude** | $10/1k searches | Anthropic API (existing) | Claude 3.5+, 4+ | ✅ Compliant | High-quality research with reasoning |
| **OpenAI** | Token-based | OpenAI API (existing) | Select models (preview) | ✅ Compliant | OpenAI ecosystem integration |

**Removed (ToS Non-Compliant)**:
- ❌ **Brave**: Prohibited from passing results to ML systems
- ❌ **Gemini Grounding**: Prohibits "analyzing" grounding results
- ❌ **Perplexity**: Unable to verify API ToS compliance

### Configuration in config.yaml

```yaml
llm:
  # Global tool calling settings (for Claude/OpenAI native search)
  enable_tools: true
  max_tool_iterations: 5

  # API keys (already configured for chatbot)
  openai_api_key: ""      # For OpenAI native search
  anthropic_api_key: ""   # For Claude native Google Search
```

### API Key Setup

API keys are already configured for the chatbot - no additional keys needed for search:

```bash
# Same keys used for chatbot
export OPENAI_API_KEY="sk-..."       # For OpenAI search
export ANTHROPIC_API_KEY="sk-ant-..." # For Claude search
```

### Troubleshooting

**Search not working with Claude/OpenAI**
- Verify API key is set correctly (same key used for chatbot)
- Check model supports search:
  - Claude: 3.5+, 4+ models
  - OpenAI: `gpt-4o-search-preview` or compatible models
- Ensure search is enabled: `enable_search:true`
- Check `search_method` is set to `claude` or `openai`

**Tool calling errors (Claude only)**
- Make sure `llm.enable_tools: true` in config.yaml
- Check `llm.max_tool_iterations` is set (default: 5)
- Verify Claude model supports tool calling (3.5+, 4+)

**"Unknown or removed search method" warning**
- Using removed search method (brave, gemini, perplexity)
- Update personality: `/personality edit personality:X search_method:claude`
- Or disable search: `/personality edit personality:X search_method:none enable_search:false`

## Features
- **Multiple Personalities**: 6 distinct personality modes with different speaking styles and knowledge areas
- **Web Search**: Per-personality web search with ToS-compliant methods (Claude, OpenAI, or none)
- **Multi-LLM Chat**: Configure channels to get responses from OpenAI, Anthropic, and Gemini simultaneously
- **BBS-Style Commands**: Location tracking, board posting, retro theming
- **Private Channel Management**: User-controlled private channels with key-based permissions
- **Smart Context**: Bot is self-aware of its capabilities and available personalities
- **Comprehensive Logging**: All LLM interactions logged in `bbs_app_llm.log` with full request/response details
- **Stateless by Default**: Conversation history only sent when needed, reducing latency and token usage

## Multi-LLM Chat Setup

Multi-LLM channels allow you to get responses from multiple AI models in the same channel. Each model responds sequentially with its own perspective.

### Quick Setup
```bash
# 1. Add models to a channel (admin only)
/multi_llm_add channel:#ai-chat provider:openai model:gpt-5-chat-latest alias:GPT5
/multi_llm_add channel:#ai-chat provider:anthropic model:claude-sonnet-4-6 alias:Claude
/multi_llm_add channel:#ai-chat provider:gemini model:gemini-2.0-flash-latest alias:Gemini

# 2. (Optional) Protect the channel with a key
/channel_require_key channel:#ai-chat key:premium_llm
/key grant user:@someone key:premium_llm

# 3. Users can now chat in #ai-chat and get responses from all 3 models!
```

### Supported Providers
- **OpenAI**: `gpt-5-chat-latest`, `gpt-4o`, `gpt-4.1`, `gpt-4.1-mini`
- **Anthropic**: `claude-sonnet-4-6`, `claude-opus-4-1-20250805`, `claude-sonnet-4-6`
- **Gemini**: `gemini-2.0-flash-latest`, `gemini-2.5-pro`, `gemini-2.5-flash`

### Configuration
Set API keys in `config.yaml` or as environment variables:
```yaml
llm:
  openai_api_key: "sk-..."
  anthropic_api_key: "sk-ant-..."
  gemini_api_key: "AIza..."
  pool_size: 10  # Thread pool for concurrent requests
```

### Behavior
- All configured models respond to every message in multi-LLM channels
- Responses are sent sequentially as separate messages: `🤖 **GPT5** responds: ...`
- Order is randomized by default
- Rate limiting applies across all models
- Supports key-based channel access control
- DMs remain single-model only
- If a model fails, you'll see: `🤖 **Claude**: ❌ Error: ...`

## Personality Import/Export

ChatMaster supports importing and exporting personality profiles in JSON or YAML format. This allows you to:
- Share personality collections with other servers
- Back up your custom personalities
- Distribute pre-configured personality packs
- Version control your personalities in git

### File Format

Personalities can be stored in JSON or YAML format with the following structure:

#### JSON Format
```json
{
  "name": "My Personality Pack",
  "description": "Custom personalities for ChatMaster",
  "version": "1.0",
  "personalities": [
    {
      "name": "Tech Guru",
      "description": "Expert in programming and technology",
      "system_prompt": "You are a technical expert who helps with programming questions. Be precise and use code examples.",
      "model_override": "gpt-5-chat-latest",
      "temperature": 0.7
    },
    {
      "name": "Creative Writer",
      "description": "Helps with creative writing and storytelling",
      "system_prompt": "You are a creative writing assistant. Help users craft stories, develop characters, and improve their writing.",
      "temperature": 0.9
    }
  ]
}
```

#### YAML Format
```yaml
name: My Personality Pack
description: Custom personalities for ChatMaster
version: '1.0'
personalities:
  - name: Tech Guru
    description: Expert in programming and technology
    system_prompt: You are a technical expert who helps with programming questions. Be precise and use code examples.
    model_override: gpt-5-chat-latest
    temperature: 0.7
  - name: Creative Writer
    description: Helps with creative writing and storytelling
    system_prompt: You are a creative writing assistant. Help users craft stories, develop characters, and improve their writing.
    temperature: 0.9
```

### Field Reference

**Collection Metadata** (optional):
- `name` (string): Name of the personality collection
- `description` (string): Description of the collection
- `version` (string): Version identifier

**Personality Fields**:
- `name` (string, **required**): Unique name for the personality
- `system_prompt` (string, **required**): The system prompt that defines the personality's behavior
- `description` (string, optional): Brief description shown in `/actors` list
- `model_override` (string, optional): Override the default LLM model (e.g., `gpt-5-chat-latest`, `claude-sonnet-4-6`)
- `temperature` (number, optional): Controls randomness (0.0-2.0, default: 0.7). Higher = more creative, lower = more deterministic

### Import Personalities

Use the import script to load personalities from a file:

```bash
# Import from JSON file
python Scripts/import_personalities.py import personalities.json

# Import for a specific guild
python Scripts/import_personalities.py import personalities.json --guild 123456789

# Skip personalities that already exist
python Scripts/import_personalities.py import personalities.json --skip

# Update existing personalities with new data
python Scripts/import_personalities.py import personalities.json --update

# Import from YAML file (requires: pip install pyyaml)
python Scripts/import_personalities.py import personalities.yaml
```

**Import Options**:
- `--skip`: Skip personalities that already exist (by name)
- `--update`: Update existing personalities instead of skipping
- `--guild <id>`: Import as guild-specific personalities
- `--created-by <user_id>`: Set the creator user ID (default: 0 = system)

### Export Personalities

Export your current personalities to share or back up:

```bash
# Export to JSON
python Scripts/import_personalities.py export output.json

# Export to YAML
python Scripts/import_personalities.py export output.yaml --format yaml

# Export guild-specific personalities
python Scripts/import_personalities.py export guild_personalities.json --guild 123456789

# Export with custom metadata
python Scripts/import_personalities.py export pack.json \
  --name "ChatMaster Retro Pack" \
  --description "90s BBS themed personalities"
```

### Single Personality Files

You can also import single personalities without the collection wrapper:

```json
{
  "name": "Debug Bot",
  "description": "Debugging assistant",
  "system_prompt": "You help debug code. Always ask for error messages and stack traces.",
  "temperature": 0.5
}
```

### Multi-LLM Channel Configuration Import/Export

Export and import multi-LLM channel setups to replicate configurations across servers:

```bash
# Export all multi-LLM configurations
python Scripts/import_multi_llm_configs.py export configs.json

# Import configurations (requires channel mapping)
python Scripts/import_multi_llm_configs.py import configs.json --mapping channel_map.json
```

**Channel Mapping Format** (channel_map.json):
```json
{
  "ai-chat": 123456789,
  "gpt-test": 987654321
}
```

### Key Templates Import/Export

Share common key configurations across servers:

```bash
# Export default key templates
python Scripts/import_key_templates.py export key_templates.json

# View templates
python Scripts/import_key_templates.py import key_templates.json

# Grant all templates to a user
python Scripts/import_key_templates.py import key_templates.json --user 123456789 --guild 987654321
```

**Key Template Format**:
```json
{
  "name": "ChatMaster Key Templates",
  "templates": [
    {
      "key": "private_multi",
      "description": "Allows creating multiple private channels",
      "uses": 0,
      "minutes": 0,
      "global": false
    },
    {
      "key": "vip",
      "description": "VIP access (1 week)",
      "uses": 0,
      "minutes": 10080,
      "global": false
    }
  ]
}
```

### Other Import/Export Features

The following features could be added in the future:

1. **Board Bindings**: Export board channel mappings
2. **Theme Settings**: Share custom UI themes
3. **Conversation Settings**: Export compression thresholds and round limits
4. **Asset Collections**: Export versioned assets (ANSI art, etc.)

## Repository Management

ChatMaster can index GitHub repositories to provide AI-powered code assistance, documentation lookup, and symbol search. The bot answers questions about your code, searches for patterns, and helps with development tasks.

### Quick Start

1. **Index a repository** (moderator+). No configuration or restart is
   needed; a private repository needs a GitHub token that can read it (see
   GitHub Authentication below):
   ```bash
   /repo index repo_url:owner/repo indexing_mode:full
   ```

2. **Private repositories only: grant access** (administrator). A private
   repository is readable only by users with a grant:
   ```bash
   /repo access repo_url:owner/repo access_level:filtered user:@Dev
   ```

3. **Ask questions about the code**:
   ```
   @ChatMaster how does authentication work in owner/repo?
   @ChatMaster search for "async def" in owner/repo
   ```

### Commands

**User Commands:**
- `/repo list` - List all indexed repositories in this server
- `/repo status repo_url` - Show detailed stats for a repository (files, symbols, commit SHA, indexing mode)

**Moderator Commands:**
- `/repo index repo_url indexing_mode` - Index a GitHub repository
  - **repo_url**: `owner/repo` or full GitHub URL
  - **indexing_mode**: `full`, `docs_only`, or `structure_only`. Default: the repository's current mode when it is already indexed, `full` for a new one. A different mode rebuilds the index in that mode.
  - Example: `/repo index repo_url:torvalds/linux indexing_mode:docs_only`

**Admin Commands:**
- `/repo remove repo_url [delete_clone]` - Remove repository from index
  - **delete_clone**: `True` (default) or `False` - whether to delete cloned files
  - Example: `/repo remove repo_url:owner/old-project delete_clone:True`
- `/repo access repo_url access_level user|role|channel` - Grant/revoke access to private repos for a member, a role or a channel
  - **access_level**: `none` (revoke), `filtered` (safe), or `full` (unrestricted)
  - Example: `/repo access repo_url:owner/private-repo access_level:filtered role:@Developers`
- `/repo audit [repo_url] [user] [limit]` - View access audit logs
  - Shows all queries, blocked requests, and security events
  - Example: `/repo audit repo_url:owner/repo limit:50`

### Indexing Modes

| Mode | What's Indexed | Best For |
|------|----------------|----------|
| **full** | All code, docs, and structure | Open source or your own public-ready projects |
| **docs_only** | README, docs folder, docstrings | Show documentation without revealing implementation |
| **structure_only** | File/folder names, function signatures | API surface without code details |

The indexing mode limits only what the bot's index stores. It does not limit
live reads: anyone who can read a repository (everyone for a public one, a
`full` or `filtered` grant for a private one) can still open any file in it
with the file tool and search all of its code. A `filtered` grant redacts
sensitive patterns from what it returns; it does not hide files.

**Example:**
```bash
# Full access to public project
/repo index repo_url:django/django indexing_mode:full

# Docs only for private library
/repo index repo_url:YourUsername/InternalLib indexing_mode:docs_only
```

### Private Repository Configuration

#### 1. Access rules

There is no repository whitelist: the `allowed_private_repos` and
`private_repo_default_mode` settings are planned, not implemented (see
`Docs/Repository_Whitelist_Guide.md`). Access is controlled with the `/repo`
commands:

```yaml
llm:
  # Repository settings
  enable_repo_tools: true
  repo_cache_dir: ".repo_cache"

  # Trade-secret filtering is set by repo_security.enable_trade_secret_filter
  # below. It applies to `filtered` grants on private repositories. A `full`
  # grant on a `private_full` repository returns content unfiltered.

  # Audit logging for security compliance
  audit_repo_queries: true
```

**Rules:**
- ✅ A moderator indexes any repository the bot's GitHub token can read, with `/repo index`; the indexing mode is chosen there (`indexing_mode:`)
- ✅ A repository GitHub confirms as public is readable by everyone in the server
- 🔒 Any other repository (private, or visibility not confirmed) is readable only by users granted access with `/repo access`
- 🔒 A grant needs the repository's GitHub id on record. If `/repo access` refuses, run `/repo index` for the repository again, then retry the grant. If the bot reports that the indexed commit is not public (it may have been force-pushed away or deleted), run `/repo index repo_url:owner/repo rebuild:True` instead, then retry the grant
- ✅ Format: `owner/repository` or the full `https://github.com/owner/repository` URL

#### 2. GitHub Authentication

The bot uses **fine-grained** GitHub Personal Access Tokens, selected by
repository owner (a fine-grained PAT cannot span two resource owners):

```bash
# Org repos (Chameleon-Labs-LLC/*)
export GITHUB_TOKEN_CL="github_pat_..."
# Personal repos (lelandg/*)
export GITHUB_TOKEN_PE="github_pat_..."
# Legacy fallback, used only if the per-owner token is not set
export GITHUB_TOKEN="..."
```

In production these are set in the systemd unit (`systemctl edit chatmaster`).

**Required fine-grained token permissions** (per token, limited to the repos
registered via `/report_admin add_repo` plus any repos indexed with `/repo index`):
- `Issues: Read and write` — create/comment/close/reopen/search issues
- `Metadata: Read-only` — repo visibility checks
- `Contents: Read-only` — only needed on repos indexed for code search/cloning

Report attachments (screenshots etc.) are **not** committed to GitHub anymore;
they are stored in a private S3 bucket named by `REPORT_ASSETS_BUCKET` (no
default; with it unset, attachments are not stored), using the standard AWS
credential chain, and issues reference the exact `s3://` path.

**Create a token:**
1. GitHub → Settings → Developer settings → Fine-grained tokens → Generate new token
2. Resource owner: `Chameleon-Labs-LLC` (for `GITHUB_TOKEN_CL`) or your user (for `GITHUB_TOKEN_PE`)
3. Repository access: Only select repositories → the registered/indexed repos
4. Permissions as listed above; copy the token into the service environment

**Issue volume limits.** Bot-filed issues can trigger automatic investigation,
so issue creation from reports is capped per rolling 24 hours: 5 per user and
25 per server by default, set with `/report_admin caps`. A report over a cap is
still saved in the bot's database; only the GitHub issue is skipped. In a
server, the bot also tries to DM it to admins who follow report alerts
(`/reports alerts`). Delivery is best-effort. Reports sent in DMs have only the
per-user cap and send no admin DM. To stop
automatic investigation for one repo, use
`/report_admin edit_repo name:<repo> investigate:false`; its issues then carry
`[skip-agent]`. The setting follows the GitHub repo, so every project name that
points at the same repo is affected.

#### 3. User Access Control (Admin Only)

For private repositories, admins can grant per-user access:

```bash
# Grant filtered access (trade secrets redacted)
/repo access user:@Developer repo_url:Company/PrivateRepo access_level:filtered

# Grant full access (admin-approved users only)
/repo access user:@SeniorDev repo_url:Company/PrivateRepo access_level:full

# Revoke access
/repo access user:@Contractor repo_url:Company/PrivateRepo access_level:none
```

**Access Levels:**
- **none** - No access (revokes existing permissions)
- **filtered** - Safe access with automatic trade secret redaction
- **full** - Unrestricted access, no redaction (requires admin approval)

### Security & Trade Secret Protection

#### Automatic Filtering

For private repositories, a user holding an `access_level:filtered` grant gets
sensitive patterns redacted from what the bot reads, in every indexing mode
(`full` included). A `full` grant, and any public repository, returns content
unchanged; live reads are not filtered for them.

**What gets redacted:**
- API keys and tokens (`API_KEY = "sk-..."` → `API_KEY = "[REDACTED]"`)
- Passwords and secrets (`PASSWORD = "..."` → `PASSWORD = "[REDACTED]"`)
- Database connection strings (`postgres://...` → `[REDACTED]`)
- Private SSH keys (PEM private-key blocks → `[REDACTED]`)
- JWT tokens and credentials

**Example:**
```python
# Original code in repository
OPENAI_API_KEY = "<your-openai-key>"
DB_URL = "postgresql://user:pass@localhost/db"

# What the LLM sees (filtered)
OPENAI_API_KEY = "[REDACTED]"
DB_URL = "[REDACTED]"
```

#### Blocked Queries

Queries requesting credentials are automatically blocked:

**Blocked patterns:**
- "show me the password"
- "what is the api key"
- "reveal the secret token"
- "display credentials"
- "get the connection string"

**Response:**
```
❌ Query blocked: This query appears to request sensitive credentials.
Queries for passwords, API keys, and secrets are not permitted for
private repositories. Please contact an administrator if you need
this information.
```

#### Audit Logging

All repository access is logged for security compliance:

```bash
# View all repository queries
/repo audit

# Filter by specific repository
/repo audit repo_url:Company/PrivateRepo limit:100

# Filter by user
/repo audit user:@Developer limit:50

# Combine filters
/repo audit repo_url:Company/Repo user:@Dev limit:25
```

**Audit log shows:**
- User who made the query
- Repository accessed
- Query text and type (search, file_fetch, symbol_lookup)
- Whether query was blocked (with reason)
- Number of results returned
- Timestamp

### Configuration Security

**Security settings in config.yaml:**

```yaml
repo_security:
  # Enable trade secret filtering (highly recommended)
  enable_trade_secret_filter: true

  # Alert admins when queries are blocked
  alert_admins_on_blocked_query: true

  # Redaction placeholder
  redaction_placeholder: "[REDACTED]"

  # Custom sensitive patterns (regex)
  sensitive_patterns:
    - '(password|passwd|pwd|secret|token|api[-_]?key)\s*[:=]\s*[\'"]?([^\'"\\s]{8,})'
    - '-----BEGIN (RSA |DSA |EC )?PRIVATE KEY-----'

  # Blocked query keywords
  blocked_query_keywords:
    - "show me the password"
    - "what is the api key"
    - "reveal the secret"
```

### Usage Examples

**Scenario 1: Index a public repository**
```bash
# No configuration needed - public repos always allowed
/repo index repo_url:django/django indexing_mode:full

# Ask questions
@ChatMaster how does Django's ORM work in django/django?
@ChatMaster search for "class Model" in django/django
```

**Scenario 2: Add your private project (docs only)**
```bash
# 1. Index repository (the bot's GitHub token must be able to read it)
/repo index repo_url:YourUsername/InternalAPI indexing_mode:docs_only

# 2. Grant yourself access (private repositories need a grant)
/repo access user:@You repo_url:YourUsername/InternalAPI access_level:full

# 3. Ask questions (the index holds only README and documentation; a full
#    grant can still read any file and search all code through the tools)
@ChatMaster what does YourUsername/InternalAPI do?
```

**Scenario 3: Full access to your open project**
```bash
# 1. Index with full mode (a public repository needs no grant)
/repo index repo_url:YourUsername/ChatMaster indexing_mode:full

# 2. Full code search (a public repository is not filtered)
@ChatMaster find all async functions in YourUsername/ChatMaster
@ChatMaster how does authentication work in YourUsername/ChatMaster?
```

**Scenario 4: Grant team access to private repo**
```bash
# Admin indexes the repo
/repo index repo_url:Company/BackendAPI indexing_mode:docs_only

# Grant filtered access to developers
/repo access user:@Dev1 repo_url:Company/BackendAPI access_level:filtered
/repo access user:@Dev2 repo_url:Company/BackendAPI access_level:filtered

# Grant full access to senior developer
/repo access user:@SeniorDev repo_url:Company/BackendAPI access_level:full

# Developers can now ask questions
@ChatMaster how does rate limiting work in Company/BackendAPI?
```

**Scenario 5: Audit repository access**
```bash
# View all queries to sensitive repo
/repo audit repo_url:Company/PrivateRepo limit:100

# Check what a specific user has queried
/repo audit user:@Contractor limit:50

# Review blocked queries
/repo audit repo_url:Company/Secrets limit:25
# (Blocked queries show with 🚫 marker and block reason)
```

### Troubleshooting

**"You do not have access" for a private repository**
- An administrator grants access with `/repo access`
- If `/repo access` says the repository has no confirmed GitHub id, run `/repo index` for it again, then retry the grant
- Public repos need no grant

**"Repository not found" when querying**
- Use `/repo list` to see indexed repositories
- Index the repo first with `/repo index`
- Ensure you're in the correct Discord server (repos are per-guild)

**"Permission denied" when indexing private repo**
- Set `GITHUB_TOKEN` environment variable with valid PAT
- Token needs `repo` and `read:org` scopes
- Check token hasn't expired in GitHub settings

**Trade secret filtering too aggressive**
- Review filtered content in audit logs: `/repo audit`
- Customize patterns in `repo_security.sensitive_patterns` (config.yaml)
- Use `access_level:full` for trusted users (admin approval required)

**Audit log is empty**
- Ensure `audit_repo_queries: true` in config.yaml
- Restart bot after config changes
- Check you're filtering correctly (repo_url format: `owner/repo`)

### Best Practices

1. **Default to `docs_only` for private repos** - Keeps implementation details out of the index (it does not stop a granted user from reading files; grant access only to people who may see the code)
2. **Use `filtered` access level** - Safer than `full` for most users
3. **Regular audit reviews** - Use `/repo audit` monthly to review access patterns
4. **Index conservatively** - Only index repos that genuinely need AI assistance
5. **Keep GitHub tokens secure** - Use environment variables, never commit to git
6. **Monitor blocked queries** - Investigate users who trigger credential blocks
7. **Review access grants** - No command lists the users who hold a grant yet. Review who uses a private repo with `/repo audit repo_url:owner/repo`, and revoke a grant with `/repo access user:@someone repo_url:owner/repo access_level:none`

### Related Documentation

- **Whitelist Guide**: `Docs/Repository_Whitelist_Guide.md` - The planned whitelist (not implemented) and today's `/repo` commands

### Requirements

- Git installed on the system running the bot
- GitHub Personal Access Token (for private repos)
- Sufficient disk space in `repo_cache_dir` for cloned repositories
- Python packages: `GitPython`, `aiosqlite`