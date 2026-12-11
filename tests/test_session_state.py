"""Tests for app.session_state -- ephemeral session state management."""

import pytest

from app.session_state import SessionStateManager, UserSession


# ---------------------------------------------------------------------------
# _get_or_create_session
# ---------------------------------------------------------------------------

class TestGetOrCreateSession:

    def test_creates_new_session(self):
        manager = SessionStateManager(session_timeout_minutes=30)
        session = manager._get_or_create_session(user_id=1)

        assert isinstance(session, UserSession)
        assert session.user_id == 1
        assert session.is_first_message is True
        assert session.message_count == 0

    def test_returns_existing_session_and_updates_activity(self):
        manager = SessionStateManager(session_timeout_minutes=30)

        session1 = manager._get_or_create_session(user_id=1)
        original_activity = session1.last_activity

        # Second call returns the same session with updated activity
        session2 = manager._get_or_create_session(user_id=1)

        assert session2 is session1
        assert session2.last_activity >= original_activity
        # update_activity increments message_count and flips is_first_message
        assert session2.message_count == 1
        assert session2.is_first_message is False


# ---------------------------------------------------------------------------
# get_session_context
# ---------------------------------------------------------------------------

class TestGetSessionContext:

    def test_returns_first_message_true_for_unknown_user(self):
        manager = SessionStateManager()
        ctx = manager.get_session_context(user_id=42)

        assert ctx["is_first_message"] is True
        assert ctx["message_count"] == 0
        assert ctx["is_online"] is False

    def test_returns_first_message_true_for_new_session(self):
        manager = SessionStateManager()
        # Create the session but don't send a message through it
        manager._get_or_create_session(user_id=42)
        ctx = manager.get_session_context(user_id=42)

        assert ctx["is_first_message"] is True
        assert ctx["message_count"] == 0

    def test_returns_first_message_false_after_activity(self):
        manager = SessionStateManager()
        manager._get_or_create_session(user_id=42)
        # Second call triggers update_activity, flipping is_first_message
        manager._get_or_create_session(user_id=42)
        ctx = manager.get_session_context(user_id=42)

        assert ctx["is_first_message"] is False
        assert ctx["message_count"] == 1


# ---------------------------------------------------------------------------
# detect_remember_intent
# ---------------------------------------------------------------------------

class TestDetectRememberIntent:

    def test_returns_true_for_remember_this(self):
        manager = SessionStateManager()
        assert manager.detect_remember_intent("please remember this") is True

    def test_returns_true_for_dont_forget(self):
        manager = SessionStateManager()
        assert manager.detect_remember_intent("don't forget about the bug") is True

    def test_returns_true_for_keep_in_mind(self):
        manager = SessionStateManager()
        assert manager.detect_remember_intent("keep in mind that I use Python") is True

    def test_returns_false_for_ordinary_message(self):
        manager = SessionStateManager()
        assert manager.detect_remember_intent("I had a nice day") is False

    def test_returns_false_for_empty_message(self):
        manager = SessionStateManager()
        assert manager.detect_remember_intent("") is False


# ---------------------------------------------------------------------------
# detect_goodbye
# ---------------------------------------------------------------------------

class TestDetectGoodbye:

    def test_returns_true_for_bye(self):
        manager = SessionStateManager()
        assert manager.detect_goodbye("bye") is True

    def test_returns_true_for_gotta_go(self):
        manager = SessionStateManager()
        assert manager.detect_goodbye("gotta go") is True

    def test_returns_true_for_talk_later(self):
        manager = SessionStateManager()
        assert manager.detect_goodbye("talk later") is True

    def test_returns_false_for_ordinary_message(self):
        manager = SessionStateManager()
        assert manager.detect_goodbye("what is the weather like?") is False


# ---------------------------------------------------------------------------
# should_include_preferences
# ---------------------------------------------------------------------------

class TestShouldIncludePreferences:

    def test_returns_true_for_first_message(self):
        manager = SessionStateManager()
        # No session exists yet -- should return True
        assert manager.should_include_preferences(user_id=42) is True

    def test_returns_true_for_new_session_first_message(self):
        manager = SessionStateManager()
        manager._get_or_create_session(user_id=42)
        # Session exists, is_first_message is True
        assert manager.should_include_preferences(user_id=42) is True

    def test_returns_true_for_goodbye(self):
        manager = SessionStateManager()
        session = manager._get_or_create_session(user_id=42)
        # Simulate a few messages so is_first_message is False
        session.is_first_message = False
        session.message_count = 5

        assert manager.should_include_preferences(user_id=42, is_goodbye=True) is True
