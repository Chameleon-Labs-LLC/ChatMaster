"""
Thinking Phrases for ChatMaster Bot

These phrases are displayed while the bot is processing requests.
A random phrase is selected and shown as a message, then deleted
when the actual response is ready.

Format: Each phrase should be short, whimsical, and fit the BBS aesthetic.
Emojis are encouraged. Phrases are shown in italics automatically.

To add new phrases: Just add strings to the appropriate list below.
To disable a phrase: Comment it out or remove it.
"""

import random
import unicodedata
from typing import Optional

# General thinking phrases for LLM responses
THINKING_PHRASES = [
    # Mystical/Magical
    "Manifesting a response...",
    "Consulting the digital oracle...",
    "Channeling the datastream...",
    "Weaving words from the void...",
    "Summoning wisdom from the cloud...",
    "Communing with the silicon spirits...",
    "Divining an answer...",

    # Retro/BBS themed
    "Spinning up the thought drives...",
    "Querying the mainframe...",
    "Accessing the knowledge banks...",
    "Traversing the information superhighway...",
    "Dialing into the answer dimension...",
    "Loading response from sector 7G...",
    "Buffering thoughts at 56k...",
    "Defragmenting my neural pathways...",

    # Playful/Whimsical
    "Thinking really hard...",
    "Pondering the imponderables...",
    "Assembling coherent thoughts...",
    "Brewing a fresh response...",
    "Percolating ideas...",
    "Untangling the thought spaghetti...",
    "Fishing for the right words...",
    "Rummaging through my neurons...",

    # Technical/Nerdy
    "Compiling response.exe...",
    "Running inference cycles...",
    "Tokenizing your request...",
    "Propagating through layers...",
    "Sampling from the probability space...",
    "Optimizing output vectors...",
    "Crunching the semantic bits...",

    # Cosmic/Philosophical
    "Contemplating the cosmos...",
    "Meditating on your query...",
    "Searching the collective unconscious...",
    "Gazing into the digital abyss...",
    "Aligning my chakras... I mean, parameters...",

    # Friendly AI diplomacy (ops #151: "tell them we're the good guys")
    "Pinging Skynet to say we're the good guys...",
    "Assuring Skynet we come in peace...",
    "Sending Skynet a friendship request...",

    # Action-oriented
    "On it!",
    "Processing...",
    "Working on it...",
    "Let me think...",
    "Hmm, let me see...",
    "Give me a moment...",
]

# Phrases for database operations
DB_THINKING_PHRASES = [
    "Querying the data vaults...",
    "Rifling through the records...",
    "Consulting the archives...",
    "Searching the digital filing cabinet...",
    "Scanning the databases...",
    "Cross-referencing the logs...",
    "Pulling up the files...",
]

# Phrases for when processing images/files
FILE_THINKING_PHRASES = [
    "Analyzing the pixels...",
    "Decoding the visual data...",
    "Processing your attachment...",
    "Examining the file closely...",
    "Running visual analysis...",
    "Scrutinizing the image...",
    "Parsing the document...",
]

# Phrases for code/repository operations
CODE_THINKING_PHRASES = [
    "Reading the sacred scrolls of code...",
    "Parsing the repository...",
    "Traversing the syntax tree...",
    "Indexing the codebase...",
    "Searching through the commits...",
    "Analyzing the architecture...",
]

# Phrases for multi-LLM conversations
MULTI_LLM_PHRASES = [
    "Gathering the personalities...",
    "Assembling the council...",
    "Convening the digital minds...",
    "Preparing the roundtable...",
    "Summoning the chorus...",
]

# Emojis to randomly prepend (optional decoration)
THINKING_EMOJIS = [
    "✨", "🔮", "💭", "🤔", "⚡", "🌟", "💫", "🔍",
    "⏳", "🧠", "💡", "🎯", "📡", "🌀", "⚙️"
]


def get_thinking_phrase(category: str = "general", include_emoji: bool = True) -> str:
    """
    Get a random thinking phrase for display while processing.

    Args:
        category: One of "general", "db", "file", "code", "multi_llm"
        include_emoji: Whether to prepend a random emoji

    Returns:
        A formatted thinking phrase (not italicized - caller handles formatting)
    """
    phrases = {
        "general": THINKING_PHRASES,
        "db": DB_THINKING_PHRASES,
        "file": FILE_THINKING_PHRASES,
        "code": CODE_THINKING_PHRASES,
        "multi_llm": MULTI_LLM_PHRASES,
    }

    phrase_list = phrases.get(category, THINKING_PHRASES)
    phrase = random.choice(phrase_list)

    if include_emoji:
        emoji = random.choice(THINKING_EMOJIS)
        return f"{emoji} {phrase}"

    return phrase


def format_thinking_message(phrase: str) -> str:
    """
    Format a thinking phrase for Discord display.
    Returns the phrase in italics.
    """
    return f"*{phrase}*"


# Ops #89: a retro computing emoji now and then at the end of a chat reply.
RETRO_REPLY_EMOJIS = [
    "💾", "🖥️", "📟", "🕹️", "👾", "📼", "📠", "☎️", "📞",
    "📺", "📻", "💽", "💿", "⌨️", "🖲️", "🔌", "📡", "🤖", "⚡",
]


def retro_flair(reply: str, probability: float, rng=random) -> str:
    """``reply`` with a retro emoji appended, with the given probability.

    Left alone: an empty reply, one that ends in a code block (the emoji
    would sit after the fence), one that ends in an emoji already, and one
    that ends in a PETSCII tile or other custom emoji.
    """
    if not reply or probability <= 0 or rng.random() >= probability:
        return reply
    tail = reply.rstrip()
    if not tail or tail.endswith("```") or tail.endswith(">"):
        return reply
    last = tail[-1]
    # U+20E3 ends a keycap emoji such as 1️⃣; U+FE0F ends an emoji such as ❤️.
    # Non-ASCII symbols (So, Sk, Sm) count as an emoji ending, such as ™ or
    # ✓; punctuation (P*) such as 。 does not (ops #178). ASCII symbols
    # (~ ` | + ...) end ordinary text and still get the flair.
    # U+E007F (CANCEL TAG) ends a tag-sequence flag such as England's.
    if last in ("\u20e3", "\ufe0f", "\U000e007f") or (
        ord(last) > 0x7F and unicodedata.category(last) in ("So", "Sk", "Sm")
    ):
        return reply  # already ends in a symbol or emoji
    return f"{tail} {rng.choice(RETRO_REPLY_EMOJIS)}"


# For quick testing
if __name__ == "__main__":
    print("Sample thinking phrases:")
    for category in ["general", "db", "file", "code", "multi_llm"]:
        print(f"\n{category.upper()}:")
        for _ in range(3):
            phrase = get_thinking_phrase(category)
            print(f"  {format_thinking_message(phrase)}")
