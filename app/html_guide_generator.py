"""HTML guide generator for Multi-LLM conversations.

MAINTENANCE NOTE:
    Command names, parameters, and permission levels in this file are HARDCODED.
    When Discord commands change in discord_client.py, this file MUST be updated
    to match. Specifically check:
    - Command names (personality group, multi_llm group, /be, /personalities)
    - Parameter names and descriptions
    - Permission levels (admin vs moderator)
    - New or removed commands

    Key source locations in discord_client.py:
    - personality_group commands: /personality create|show|edit|delete|restore|default|select
    - multi_llm_group commands: /multi_llm add|remove|list|clear|channels|guide|continue|stop
    - Standalone commands: /be, /personalities
"""
from app.time_utils import utcnow, now_iso


def generate_multi_llm_guide_html() -> str:
    """Generate HTML guide for multi-LLM conversations.

    Returns:
        Complete HTML document as string
    """

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Multi-LLM Conversations - User Guide</title>
    <style>
        :root {{
            --bg-gradient-1: #0b0b0b;
            --bg-gradient-2: #1a1a2e;
            --bg-container: rgba(15, 15, 30, 0.9);
            --text-primary: #c7f0f7;
            --text-secondary: #a0d0d7;
            --accent-primary: #00ffff;
            --accent-secondary: #ff00ff;
            --command-bg: rgba(0, 255, 255, 0.15);
            --command-border: #00ffff;
            --code-bg: rgba(0, 0, 0, 0.5);
            --code-text: #00ff88;
            --pre-bg: #1e1e2e;
            --pre-text: #f8f8f2;
            --example-bg: rgba(255, 193, 7, 0.15);
            --example-border: #ffc107;
            --tip-bg: rgba(23, 162, 184, 0.15);
            --tip-border: #17a2b8;
            --warning-bg: rgba(220, 53, 69, 0.15);
            --warning-border: #dc3545;
            --warning-text: #ff6b6b;
            --shadow: rgba(0, 255, 255, 0.1);
        }}
        [data-theme='light'] {{
            --bg-gradient-1: #667eea;
            --bg-gradient-2: #764ba2;
            --bg-container: white;
            --text-primary: #333;
            --text-secondary: #555;
            --accent-primary: #667eea;
            --accent-secondary: #764ba2;
            --command-bg: #f8f9fa;
            --command-border: #667eea;
            --code-bg: #e9ecef;
            --code-text: #2c5282;
            --pre-bg: #2d2d2d;
            --pre-text: #f8f8f2;
            --example-bg: #fff3cd;
            --example-border: #ffc107;
            --tip-bg: #d1ecf1;
            --tip-border: #17a2b8;
            --warning-bg: #f8d7da;
            --warning-border: #dc3545;
            --warning-text: #721c24;
            --shadow: rgba(0, 0, 0, 0.2);
        }}
        * {{
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }}
        body {{
            font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
            line-height: 1.6;
            max-width: 900px;
            margin: 0 auto;
            padding: 20px;
            background: linear-gradient(135deg, var(--bg-gradient-1) 0%, var(--bg-gradient-2) 100%);
            color: var(--text-primary);
            min-height: 100vh;
            transition: background 0.3s ease, color 0.3s ease;
        }}
        .theme-toggle {{
            position: fixed;
            top: 20px;
            right: 20px;
            background: var(--accent-primary);
            color: var(--bg-container);
            border: none;
            padding: 10px 20px;
            border-radius: 25px;
            cursor: pointer;
            font-size: 1.1em;
            box-shadow: 0 4px 12px var(--shadow);
            transition: all 0.3s ease;
            z-index: 1000;
        }}
        .theme-toggle:hover {{
            transform: scale(1.05);
            box-shadow: 0 6px 16px var(--shadow);
        }}
        .container {{
            background: var(--bg-container);
            padding: 30px;
            border-radius: 10px;
            box-shadow: 0 10px 40px var(--shadow);
            transition: background 0.3s ease;
        }}
        h1 {{
            color: var(--accent-primary);
            border-bottom: 3px solid var(--accent-primary);
            padding-bottom: 10px;
            margin-bottom: 20px;
        }}
        h2 {{
            color: var(--accent-secondary);
            margin-top: 30px;
            margin-bottom: 15px;
        }}
        h3 {{
            color: var(--accent-primary);
            margin-top: 25px;
            margin-bottom: 10px;
        }}
        .command-block {{
            background: var(--command-bg);
            border-left: 4px solid var(--command-border);
            padding: 15px;
            margin: 15px 0;
            border-radius: 5px;
            transition: background 0.3s ease;
        }}
        .command-block h4 {{
            color: var(--accent-secondary);
            margin-top: 0;
            margin-bottom: 10px;
        }}
        code {{
            background: var(--code-bg);
            color: var(--code-text);
            padding: 2px 6px;
            border-radius: 3px;
            font-family: 'Cascadia Mono', 'Consolas', 'Courier New', monospace;
        }}
        pre {{
            background: var(--pre-bg);
            color: var(--pre-text);
            padding: 15px;
            border-radius: 5px;
            overflow-x: auto;
            margin: 10px 0;
        }}
        pre code {{
            background: none;
            padding: 0;
            color: var(--pre-text);
        }}
        .example-box {{
            background: var(--example-bg);
            border-left: 4px solid var(--example-border);
            padding: 15px;
            margin: 15px 0;
            border-radius: 5px;
            color: var(--text-primary);
            transition: background 0.3s ease;
        }}
        .tip {{
            background: var(--tip-bg);
            border-left: 4px solid var(--tip-border);
            padding: 15px;
            margin: 15px 0;
            border-radius: 5px;
            color: var(--text-primary);
            transition: background 0.3s ease;
        }}
        .warning {{
            background: var(--warning-bg);
            border-left: 4px solid var(--warning-border);
            padding: 10px;
            margin: 10px 0;
            border-radius: 5px;
            color: var(--warning-text);
            transition: background 0.3s ease;
        }}
        .perm-tag {{
            display: inline-block;
            font-size: 0.75em;
            padding: 2px 8px;
            border-radius: 10px;
            margin-left: 8px;
            vertical-align: middle;
        }}
        .perm-admin {{
            background: rgba(220, 53, 69, 0.25);
            color: #ff6b6b;
            border: 1px solid #dc3545;
        }}
        .perm-mod {{
            background: rgba(255, 193, 7, 0.25);
            color: #ffc107;
            border: 1px solid #ffc107;
        }}
        ul {{
            margin: 10px 0;
        }}
        li {{
            margin: 5px 0;
        }}
        p {{
            margin: 10px 0;
        }}
    </style>
</head>
<body>
    <button class="theme-toggle" onclick="toggleTheme()">Toggle Theme</button>
    <div class="container">
        <h1>Multi-LLM Conversations - User Guide</h1>

        <p>Chameleon Labs supports <strong>multi-personality AI conversations</strong> where multiple AI personalities respond to your messages in turn, creating a dynamic group chat experience with artificial intelligence.</p>

        <h2>Quick Start</h2>
        <div class="example-box">
            <strong>1.</strong> Mention any personality name in a message<br>
            <strong>2.</strong> Watch as personalities respond one-by-one with natural delays<br>
            <strong>3.</strong> Use <code>/multi_llm continue</code> to extend or <code>/multi_llm stop</code> to end
        </div>

        <h2>How It Works</h2>

        <h3>Starting a Conversation</h3>
        <p>Simply mention any personality name or ChatMaster in your message:</p>
        <pre><code>"Hey Sysop, what do you think?"
"@ChatMaster help me with this"
"Let's hear from GPT, Gemini, and Claude"</code></pre>

        <h3>Real-Time Response Flow</h3>
        <div class="example-box">
            <p><strong>You:</strong> "Hey Sysop, what's the best BBS from the 90s?"</p>
            <p style="margin-left: 20px;">&#8595;</p>
            <p><em>[Bot is typing...]</em></p>
            <p style="margin-left: 20px;">&#8595;</p>
            <p><strong>Sysop:</strong> Major BBS on Galacticomm, hands down. Those door games were legendary...</p>
            <p style="margin-left: 20px;">&#8595; [2-5 second delay]</p>
            <p><strong>TechieHelper:</strong> Well, I'd say Wildcat! BBS had better file management...</p>
            <p style="margin-left: 20px;">&#8595; [2-5 second delay]</p>
            <p><strong>RetroGamer:</strong> Don't sleep on WWIV! The messaging system was ahead of its time...</p>
        </div>

        <div class="tip">
            <strong>Key Features:</strong>
            <ul>
                <li>Each personality responds <strong>one at a time</strong></li>
                <li><strong>Random 2-5 second delays</strong> create natural conversation flow</li>
                <li><strong>Typing indicators</strong> show intermittently during delays (simulates human behavior)</li>
                <li>Responses appear <strong>immediately</strong> as they're generated</li>
            </ul>
        </div>

        <h2>User Commands</h2>

        <div class="command-block">
            <h4>/personalities</h4>
            <p><strong>Description:</strong> Show available AI personalities in a channel</p>
            <p><strong>Usage:</strong></p>
            <pre><code>/personalities
/personalities channel:#general</code></pre>
        </div>

        <div class="command-block">
            <h4>/be</h4>
            <p><strong>Description:</strong> List available personalities or set your personal bot personality</p>
            <p><strong>Usage:</strong></p>
            <pre><code>/be                        # List the personalities this server has
/be personality:&lt;name&gt;    # Set one of them as your personality</code></pre>
            <p>The list varies by server; <code>/be</code> shows the real one.</p>
        </div>

        <div class="command-block">
            <h4>/personality select</h4>
            <p><strong>Description:</strong> List or select a personality (same as <code>/be</code>)</p>
            <p><strong>Usage:</strong></p>
            <pre><code>/personality select
/personality select personality:&lt;name&gt;</code></pre>
        </div>

        <div class="command-block">
            <h4>/personality show</h4>
            <p><strong>Description:</strong> Show full details of a personality or all personalities</p>
            <p><strong>Usage:</strong></p>
            <pre><code>/personality show                           # Show all personalities
/personality show personality:Sysop         # Show details of Sysop
/personality show personality:all format:html  # Download as HTML</code></pre>
            <p><strong>Parameters:</strong></p>
            <ul>
                <li><strong>personality:</strong> Personality to view, or 'all' to show all (default: all)</li>
                <li><strong>format:</strong> Output format: messages (default), html, or pdf</li>
            </ul>
        </div>

        <div class="command-block">
            <h4>/multi_llm continue</h4>
            <p><strong>Description:</strong> Continue the conversation for more rounds</p>
            <p><strong>Usage:</strong></p>
            <pre><code>/multi_llm continue              # Continue for 3 more rounds (default)
/multi_llm continue rounds:5     # Continue for 5 more rounds</code></pre>
        </div>

        <div class="command-block">
            <h4>/multi_llm stop</h4>
            <p><strong>Description:</strong> Stop the active conversation (starter or mods only)</p>
            <p><strong>Usage:</strong> <code>/multi_llm stop</code></p>
        </div>

        <div class="command-block">
            <h4>/multi_llm list</h4>
            <p><strong>Description:</strong> List configured multi-LLM models for a channel</p>
            <p><strong>Usage:</strong></p>
            <pre><code>/multi_llm list                   # Check current channel
/multi_llm list channel:#general  # Check specific channel</code></pre>
        </div>

        <div class="command-block">
            <h4>/multi_llm channels</h4>
            <p><strong>Description:</strong> List all channels configured for multi-LLM conversations</p>
            <p><strong>Usage:</strong> <code>/multi_llm channels</code></p>
        </div>

        <h2>Moderator / Admin Commands</h2>

        <div class="command-block">
            <h4>/personality create <span class="perm-tag perm-mod">Moderator/Admin</span></h4>
            <p><strong>Description:</strong> Create a new AI personality profile</p>
            <p><strong>Usage:</strong></p>
            <pre><code>/personality create name:Sysop description:"Grumpy BBS admin"
  system_prompt:"You are a grumpy BBS sysop from the 90s"</code></pre>
            <p><strong>Parameters:</strong></p>
            <ul>
                <li><strong>name:</strong> Unique name for the personality</li>
                <li><strong>description:</strong> Short description (shown in lists)</li>
                <li><strong>system_prompt:</strong> System prompt that defines the personality</li>
                <li><strong>provider:</strong> Optional provider (openai / anthropic / google) - uses config default if not specified</li>
                <li><strong>model:</strong> Optional model or family ref. Family refs like <code>anthropic/opus</code> or <code>gemini/flash</code> always track the latest model; concrete IDs (e.g., gpt-5) pin a specific version. Uses config default if not specified.</li>
                <li><strong>temperature:</strong> Optional temperature 0.0-1.0 (default: 0.7)</li>
                <li><strong>search_method:</strong> Web search method (default: none)</li>
                <li><strong>enable_search:</strong> Enable web search capabilities (default: false)</li>
                <li><strong>enable_tools:</strong> Enable tools such as GitHub and file creation (default: true)</li>
            </ul>
        </div>

        <div class="command-block">
            <h4>/personality edit <span class="perm-tag perm-mod">Moderator/Admin</span></h4>
            <p><strong>Description:</strong> Edit one of this server's personality profiles</p>
            <p><strong>Who can change it:</strong> moderators can change only this server's personalities. Shared personalities, which every server uses, can be changed only by the bot owner. Picking a shared one offers to copy it into this server so you can edit the copy.</p>
            <p><strong>Usage:</strong></p>
            <pre><code>/personality edit personality:Sysop description:"Even grumpier admin"
/personality edit personality:Helper temperature:0.9</code></pre>
            <p><strong>Parameters:</strong></p>
            <ul>
                <li><strong>personality:</strong> Personality to edit (required)</li>
                <li><strong>name:</strong> New name (optional)</li>
                <li><strong>description:</strong> New description (optional)</li>
                <li><strong>system_prompt:</strong> New system prompt (optional)</li>
                <li><strong>model:</strong> New model or family ref override (optional; e.g., <code>anthropic/opus</code> or <code>gpt-5</code>)</li>
                <li><strong>temperature:</strong> New temperature (optional)</li>
                <li><strong>search_method:</strong> Web search method (optional)</li>
                <li><strong>enable_search:</strong> Enable/disable web search (optional)</li>
                <li><strong>enable_tools:</strong> Enable/disable tools (optional)</li>
            </ul>
        </div>

        <div class="command-block">
            <h4>/personality delete <span class="perm-tag perm-mod">Moderator/Admin</span></h4>
            <p><strong>Description:</strong> Delete one of this server's AI personality profiles</p>
            <p><strong>Who can change it:</strong> moderators can change only this server's personalities. Shared personalities, which every server uses, can be changed only by the bot owner.</p>
            <p><strong>Usage:</strong></p>
            <pre><code>/personality delete personality:OldPersonality</code></pre>
            <p class="warning">Deleted personalities are hidden, not erased: use <code>/personality restore</code> with the ID from the deletion message to bring one back.</p>
        </div>

        <div class="command-block">
            <h4>/personality restore <span class="perm-tag perm-mod">Moderator/Admin</span></h4>
            <p><strong>Description:</strong> Restore one of this server's deleted personalities</p>
            <p><strong>Who can change it:</strong> moderators can change only this server's personalities. Shared personalities, which every server uses, can be changed only by the bot owner.</p>
            <p><strong>Usage:</strong></p>
            <pre><code>/personality restore personality_id:42</code></pre>
            <p><strong>Parameters:</strong></p>
            <ul>
                <li><strong>personality_id:</strong> ID of the deleted personality to restore</li>
            </ul>
        </div>

        <div class="command-block">
            <h4>/personality default <span class="perm-tag perm-mod">Moderator/Admin</span></h4>
            <p><strong>Description:</strong> Set default AI personality for the server</p>
            <p><strong>Usage:</strong></p>
            <pre><code>/personality default personality:Sysop</code></pre>
            <p>Sets the personality used for users who haven't selected one.</p>
        </div>

        <div class="command-block">
            <h4>/multi_llm add <span class="perm-tag perm-admin">Admin</span></h4>
            <p><strong>Description:</strong> Add a personality to a multi-LLM channel</p>
            <p><strong>Usage:</strong></p>
            <pre><code>/multi_llm add channel:#chat personality:Sysop
/multi_llm add channel:#chat personality:All</code></pre>
            <p><strong>Parameters:</strong></p>
            <ul>
                <li><strong>channel:</strong> Channel to configure</li>
                <li><strong>personality:</strong> Personality to add, or 'All' to add all personalities</li>
            </ul>
        </div>

        <div class="command-block">
            <h4>/multi_llm remove <span class="perm-tag perm-admin">Admin</span></h4>
            <p><strong>Description:</strong> Remove a personality from a multi-LLM channel</p>
            <p><strong>Usage:</strong></p>
            <pre><code>/multi_llm remove channel:#chat personality:Sysop</code></pre>
            <p><strong>Parameters:</strong></p>
            <ul>
                <li><strong>channel:</strong> Channel to modify</li>
                <li><strong>personality:</strong> Personality to remove</li>
            </ul>
        </div>

        <div class="command-block">
            <h4>/multi_llm clear <span class="perm-tag perm-admin">Admin</span></h4>
            <p><strong>Description:</strong> Remove all multi-LLM configuration from a channel</p>
            <p><strong>Usage:</strong></p>
            <pre><code>/multi_llm clear channel:#chat</code></pre>
        </div>

        <h2>How Conversations Work</h2>

        <h3>Conversation Rounds</h3>
        <ul>
            <li><strong>Default:</strong> 3 rounds before requiring <code>/multi_llm continue</code></li>
            <li>Each round = all mentioned personalities respond once</li>
            <li>Use <code>/multi_llm continue</code> to add more rounds</li>
            <li>Use <code>/multi_llm stop</code> to end early</li>
        </ul>

        <h3>Context Compression</h3>
        <div class="tip">
            <strong>Smart Memory Management:</strong>
            <ul>
                <li>After <strong>10 messages</strong> (configurable), context is compressed</li>
                <li>Uses AI to create a summary of previous context</li>
                <li><strong>Dynamic retention:</strong> Keeps enough messages for all participants
                    <ul>
                        <li>Formula: <code>min(max_limit, num_personalities + num_active_users + 2)</code></li>
                        <li>Example: 4 personalities + 3 users = keeps 9 messages (4+3+2)</li>
                    </ul>
                </li>
                <li>Tracks active users automatically as they join</li>
                <li>Maximum configurable in config.yaml (default: 20 messages)</li>
            </ul>
        </div>

        <h3>Dynamic vs. Explicit Personalities</h3>
        <p><strong>Explicit (you choose):</strong></p>
        <pre><code>"What do you think, Sysop and TechieHelper?"
&#8594; Sysop and TechieHelper respond in that order</code></pre>

        <p><strong>Dynamic (Bot chooses):</strong></p>
        <pre><code>"@ChatMaster what should I do?"
&#8594; Bot selects 2-4 random personalities to respond</code></pre>

        <h2>Tips &amp; Best Practices</h2>

        <ol>
            <li><strong>Start specific:</strong> Mention personalities by name to control who responds</li>
            <li><strong>Use /multi_llm continue wisely:</strong> Don't let conversations run too long without compression</li>
            <li><strong>Create diverse personalities:</strong> Mix different styles, tones, and expertise</li>
            <li><strong>Set good prompts:</strong> The <code>system_prompt</code> defines the personality's behavior</li>
            <li><strong>Experiment with temperature:</strong>
                <ul>
                    <li>Lower (0.3-0.5) = more focused and consistent</li>
                    <li>Higher (0.8-1.0) = more creative and varied</li>
                </ul>
            </li>
        </ol>

        <h2>Troubleshooting</h2>

        <div class="command-block">
            <h4>Personalities aren't responding</h4>
            <ul>
                <li>Make sure you spelled the personality name correctly</li>
                <li>Check <code>/personalities</code> to see available personalities</li>
                <li>Try mentioning @ChatMaster to trigger dynamic mode</li>
            </ul>
        </div>

        <div class="command-block">
            <h4>Conversation stopped after 3 rounds</h4>
            <ul>
                <li>This is normal! Use <code>/multi_llm continue</code> to keep going</li>
                <li>The <code>max_rounds</code> value is set in <code>config.yaml</code></li>
            </ul>
        </div>

        <div class="command-block">
            <h4>Responses are getting slow</h4>
            <ul>
                <li>Context might be too long - compression happens automatically at the threshold</li>
                <li>Use <code>/multi_llm stop</code> to end and start fresh</li>
                <li>The <code>compression_threshold</code> is set in <code>config.yaml</code></li>
            </ul>
        </div>

        <div class="command-block">
            <h4>Can't stop a conversation</h4>
            <ul>
                <li>Only the person who started it or moderators can use <code>/multi_llm stop</code></li>
                <li>Let it finish its rounds naturally</li>
            </ul>
        </div>

        <footer style="margin-top: 40px; padding-top: 20px; border-top: 2px solid var(--accent-primary); text-align: center; color: var(--text-secondary);">
            <p><strong>Chameleon Labs Multi-LLM Conversations</strong></p>
            <p>Generated on {utcnow().strftime('%Y-%m-%d %H:%M:%S UTC')}</p>
        </footer>
    </div>
    <script>
        // Theme toggle functionality
        function toggleTheme() {{
            const html = document.documentElement;
            const currentTheme = html.getAttribute('data-theme');
            const newTheme = currentTheme === 'light' ? 'dark' : 'light';
            html.setAttribute('data-theme', newTheme);
            localStorage.setItem('theme', newTheme);
        }}

        // Load saved theme or default to dark
        const savedTheme = localStorage.getItem('theme') || 'dark';
        document.documentElement.setAttribute('data-theme', savedTheme);
    </script>
</body>
</html>
"""

    return html


def generate_basic_summary() -> str:
    """Generate basic inline summary for the command response."""
    return """**Multi-LLM Conversations**

**What is it?**
Chat with multiple AI personalities at once! Each personality responds in turn with natural delays, creating a dynamic group conversation.

**Quick Start:**
1. Mention any personality: `"Hey Sysop, help!"`
2. Watch personalities respond one-by-one
3. Use `/multi_llm continue` to extend or `/multi_llm stop` to end

**Key Commands:**
- `/personalities` - Show available personalities in a channel
- `/be` - List or set your personal bot personality
- `/multi_llm continue` - Extend conversations
- `/multi_llm stop` - End conversations

"""
