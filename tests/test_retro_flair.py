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
