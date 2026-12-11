"""Tests for app/response_actions.py — LLM response action protocol."""
import pytest

from app.response_actions import ResponseAction, parse_response_action


class TestTokenParsing:
    def test_plain_text_is_reply(self):
        a = parse_response_action("Sure — the answer is 42.")
        assert a.kind == "reply"
        assert a.text == "Sure — the answer is 42."

    def test_exact_ignore_token(self):
        a = parse_response_action("[[IGNORE]]")
        assert a.kind == "ignore"

    def test_ignore_token_case_and_whitespace(self):
        a = parse_response_action("  [[ ignore ]]  ")
        assert a.kind == "ignore"

    def test_exact_react_token(self):
        a = parse_response_action("[[REACT:😂]]")
        assert a.kind == "react"
        assert a.emoji == "😂"

    def test_react_token_custom_discord_emoji(self):
        a = parse_response_action("[[REACT:<:kekw:123456789>]]")
        assert a.kind == "react"
        assert a.emoji == "<:kekw:123456789>"

    def test_react_token_with_surrounding_text_keeps_text(self):
        a = parse_response_action("[[REACT:👍]] Sounds good, see you then!")
        assert a.kind == "reply"
        assert a.text == "Sounds good, see you then!"
        assert "[[" not in a.text

    def test_multiple_tokens_first_react_wins(self):
        a = parse_response_action("[[REACT:👍]][[REACT:😂]]")
        assert a.kind == "react"
        assert a.emoji == "👍"

    def test_empty_reply_is_reply_kind(self):
        # Empty replies keep existing pipeline semantics (llm_returned_empty).
        a = parse_response_action("")
        assert a.kind == "reply"
        assert a.text == ""

    def test_oversized_react_payload_falls_back_to_ignore(self):
        a = parse_response_action("[[REACT:" + "x" * 65 + "]]")
        assert a.kind == "ignore"

    def test_long_custom_emoji_within_cap_is_honored(self):
        emoji = "<a:a_really_long_custom_emoji_name:12345678901234567890>"
        a = parse_response_action(f"[[REACT:{emoji}]]")
        assert a.kind == "react"
        assert a.emoji == emoji


class TestEchoGuard:
    def test_verbatim_echo_with_emoji_becomes_react(self):
        a = parse_response_action(
            "You're killing me 😂", user_content="You're killing me"
        )
        assert a.kind == "react"
        assert a.emoji == "😂"

    def test_verbatim_echo_without_emoji_becomes_ignore(self):
        a = parse_response_action("Housecar.", user_content="Housecar.")
        assert a.kind == "ignore"

    def test_echo_detection_ignores_case_punct_whitespace(self):
        a = parse_response_action(
            "  HOUSECAR!!  ", user_content="Housecar."
        )
        assert a.kind == "ignore"

    def test_real_answer_is_not_echo(self):
        a = parse_response_action("pong.", user_content="ping")
        assert a.kind == "reply"

    def test_longer_reply_containing_user_text_is_not_echo(self):
        a = parse_response_action(
            "Housecar is not a word I know — can you clarify?",
            user_content="Housecar.",
        )
        assert a.kind == "reply"

    def test_no_user_content_disables_echo_guard(self):
        a = parse_response_action("Housecar.")
        assert a.kind == "reply"

    def test_echo_with_skin_tone_emoji_reacts_with_full_sequence(self):
        a = parse_response_action(
            "You're killing me 👍🏽", user_content="You're killing me"
        )
        assert a.kind == "react"
        assert a.emoji == "👍🏽"

    def test_echo_with_flag_emoji_reacts_with_flag_pair(self):
        a = parse_response_action("Go team 🇺🇸", user_content="Go team")
        assert a.kind == "react"
        assert a.emoji == "🇺🇸"


class TestConfigFlag:
    def test_llmsettings_has_field_defaulting_true(self):
        import dataclasses
        from app.config import LLMSettings
        fields = {f.name: f for f in dataclasses.fields(LLMSettings)}
        assert "enable_response_actions" in fields
        assert fields["enable_response_actions"].default is True


class TestGuidanceConstant:
    def test_guidance_mentions_both_tokens(self):
        from app.response_actions import RESPONSE_ACTION_GUIDANCE
        assert "[[REACT:" in RESPONSE_ACTION_GUIDANCE
        assert "[[IGNORE]]" in RESPONSE_ACTION_GUIDANCE


class TestApplyResponseActionWiring:
    """Wiring tests for BBSBot._apply_response_action with mocked session/message."""

    @staticmethod
    def _make_bot():
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from app.discord_client import BBSBot

        bot = object.__new__(BBSBot)
        bot._connection = SimpleNamespace(
            user=SimpleNamespace(id=999, display_name="ChatMaster")
        )
        bot.cfg = SimpleNamespace(llm=SimpleNamespace(enable_response_actions=True))
        bot._log_assistant_reply = AsyncMock()
        return bot

    @staticmethod
    def _make_message():
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        return SimpleNamespace(
            add_reaction=AsyncMock(),
            author=SimpleNamespace(id=1, name="rick", display_name="RickJ"),
            channel=SimpleNamespace(id=42),
        )

    @staticmethod
    def _make_session():
        from app.discord_client import _Session

        return _Session(channel_id=42)

    async def _apply(self, bot, message, s, reply, *, user_content,
                     thinking_msg=None, is_excluded_channel=False):
        return await bot._apply_response_action(
            message,
            reply,
            user_content=user_content,
            s=s,
            thinking_msg=thinking_msg,
            scope_id=7,
            is_report_context=False,
            conversation_id="conv#1",
            is_excluded_channel=is_excluded_channel,
        )

    @pytest.mark.asyncio
    async def test_react_action_adds_reaction_and_blanks_reply(self):
        bot, message, s = self._make_bot(), self._make_message(), self._make_session()
        out = await self._apply(bot, message, s, "[[REACT:😂]]", user_content="lol")
        assert out == ""
        message.add_reaction.assert_awaited_once_with("😂")
        assert s.history[-1] == {"role": "assistant", "content": "[[REACT:😂]]"}
        bot._log_assistant_reply.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_hushed_session_suppresses_reaction_but_still_silences(self):
        bot, message, s = self._make_bot(), self._make_message(), self._make_session()
        s.hush = True
        out = await self._apply(bot, message, s, "[[REACT:😂]]", user_content="lol")
        assert out == ""
        message.add_reaction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_reaction_failure_degrades_to_silence(self):
        bot, message, s = self._make_bot(), self._make_message(), self._make_session()
        message.add_reaction.side_effect = RuntimeError("bad emoji")
        out = await self._apply(bot, message, s, "[[REACT:💥]]", user_content="hm")
        assert out == ""  # no raise, silence

    @pytest.mark.asyncio
    async def test_ignore_deletes_thinking_message(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        bot, message, s = self._make_bot(), self._make_message(), self._make_session()
        thinking = SimpleNamespace(delete=AsyncMock())
        out = await self._apply(
            bot, message, s, "[[IGNORE]]", user_content="Housecar.",
            thinking_msg=thinking,
        )
        assert out == ""
        thinking.delete.assert_awaited_once()
        message.add_reaction.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_normal_reply_passes_through_untouched(self):
        bot, message, s = self._make_bot(), self._make_message(), self._make_session()
        out = await self._apply(bot, message, s, "pong.", user_content="ping")
        assert out == "pong."
        message.add_reaction.assert_not_awaited()
        assert s.history == []
        bot._log_assistant_reply.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_excluded_channel_skips_db_logging(self):
        bot, message, s = self._make_bot(), self._make_message(), self._make_session()
        out = await self._apply(
            bot, message, s, "[[IGNORE]]", user_content="hm",
            is_excluded_channel=True,
        )
        assert out == ""
        bot._log_assistant_reply.assert_not_awaited()
