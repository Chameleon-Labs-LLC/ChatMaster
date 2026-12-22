"""Ops #89: a retro computing emoji now and then at the end of a reply."""
import random

from app.thinking_phrases import RETRO_REPLY_EMOJIS, retro_flair


class _Always:
    def random(self):
        return 0.0

    def choice(self, seq):
        return seq[0]


def test_probability_zero_never_and_one_always():
    assert retro_flair("Hello there.", 0.0) == "Hello there."
    out = retro_flair("Hello there.", 1.0, rng=random.Random(1))
    assert out.startswith("Hello there. ") and out.split(" ")[-1] in RETRO_REPLY_EMOJIS


def test_left_alone_after_code_emoji_or_tiles():
    for reply in ("```py\nx = 1\n```", "Done 🎉", "Tiles <:petscii_a0:1234>", "", "   "):
        assert retro_flair(reply, 1.0, rng=_Always()) == reply


def test_rate_is_roughly_the_probability():
    rng = random.Random(7)
    hits = sum(retro_flair("Hi.", 0.15, rng=rng) != "Hi." for _ in range(2000))
    assert 200 < hits < 400


def test_config_default_and_bad_values(monkeypatch):
    from app.config import _probability

    assert _probability(None, 0.15) == 0.15
    assert _probability(0, 0.15) == 0.0
    assert _probability("0.5", 0.15) == 0.5
    assert _probability(2, 0.15) == 0.15
    assert _probability(True, 0.15) == 0.15
    assert _probability("x", 0.15) == 0.15


def test_no_flair_in_reports_pictures_or_crisis_replies():
    """PR 101 review: a reply to someone the crisis check flagged never
    gets a playful emoji."""
    from types import SimpleNamespace

    from app.discord_client import _retro_flair_allowed

    assert _retro_flair_allowed(report=False, petscii=False, crisis=None)
    assert not _retro_flair_allowed(report=True, petscii=False, crisis=None)
    assert not _retro_flair_allowed(report=False, petscii=True, crisis=None)
    flagged = SimpleNamespace(risk_level="high")
    assert not _retro_flair_allowed(report=False, petscii=False, crisis=flagged)


def test_a_keycap_emoji_ending_is_left_alone():
    from app.thinking_phrases import retro_flair

    assert retro_flair("Pick option 1\ufe0f\u20e3", 1.0) == "Pick option 1\ufe0f\u20e3"
    assert retro_flair("Done.", 1.0) != "Done."


def test_an_oversized_probability_uses_the_default():
    from app.config import _probability

    assert _probability(10 ** 400, 0.15) == 0.15


def test_symbols_end_a_reply_but_punctuation_does_not():
    """Ops #178: symbols count as an emoji ending by Unicode category, not by
    code point; CJK punctuation does not."""
    england = "\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f"
    for reply in ("Brand™", "Done ✓", "Love it ❤️", "Wave 👋🏽", "Arrow →", f"Go {england}"):
        assert retro_flair(reply, 1.0, rng=_Always()) == reply, reply
    for reply in ("おわり。", "Fine!", "Really?", "Try `x`", "~", "a | b"):
        assert retro_flair(reply, 1.0, rng=_Always()) != reply, reply


def test_flair_is_left_off_past_discords_limit():
    """Ops #178: the flair is dropped when the whole message (personality
    line and timing footer) would pass 2,000 characters."""
    from app.discord_client import _flair_within_limit

    def compose(body):
        return "🎭 _(Bot)_\n" + body + "\n\n-# footer"

    short = "Hi."
    assert _flair_within_limit(short, compose, 1.0, rng=_Always()) != short
    room = 2000 - len(compose(""))
    full = "x" * (room - 1) + "."
    assert len(compose(full)) == 2000
    assert _flair_within_limit(full, compose, 1.0, rng=_Always()) == full
    fits = "x" * (room - 3) + "."
    assert _flair_within_limit(fits, compose, 1.0, rng=_Always()) != fits


def test_the_chunk_fallback_sends_generated_files_once():
    """Ops #178: when the single send fails, the chunked fallback still sends
    the generated files, and never files already sent."""
    import inspect

    from app.discord_client import BBSBot

    src = inspect.getsource(BBSBot.on_message)
    fallback = src.index("Fallback: split long messages")
    after = src[fallback:]
    assert "if pending_files:" in after
    assert "_files, pending_files = pending_files, []" in after
    normal = src[:fallback]
    assert normal.count("_files, pending_files = pending_files, []") == 1
    assert "await self._send_generated_files(message, file_requests)" not in src
