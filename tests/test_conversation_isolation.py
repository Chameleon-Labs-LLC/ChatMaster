"""Tests for ConversationKey-based conversation routing."""
import pytest
from unittest.mock import MagicMock
from app.conversation_router import ConversationRouter, ConversationKey


class MockChannel:
    def __init__(self, id):
        self.id = id

class MockThread:
    """Has parent_id attribute — duck-typed as thread."""
    def __init__(self, id, parent_id):
        self.id = id
        self.parent_id = parent_id

class MockDMChannel:
    def __init__(self, id):
        self.id = id

class MockUser:
    def __init__(self, id):
        self.id = id

class MockMessage:
    def __init__(self, author, channel, guild_id=100, reference=None):
        self.author = author
        self.channel = channel
        self.guild = MagicMock(id=guild_id) if guild_id else None
        self.reference = reference
        self.mentions = []


# --- ConversationKey tests ---

def test_key_is_frozen():
    key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    with pytest.raises(AttributeError):
        key.guild_id = 99

def test_key_to_db_string_no_thread():
    key = ConversationKey(guild_id=1, channel_id=2, thread_id=None, user_id=3)
    assert key.to_db_string() == "1:2:0:3"

def test_key_to_db_string_with_thread():
    key = ConversationKey(guild_id=1, channel_id=2, thread_id=555, user_id=0)
    assert key.to_db_string() == "1:2:555:0"

def test_key_equality_and_hash():
    a = ConversationKey(1, 2, None, 3)
    b = ConversationKey(1, 2, None, 3)
    assert a == b
    assert hash(a) == hash(b)
    assert a != ConversationKey(1, 2, None, 4)


# --- Routing tests ---

def test_route_channel_mention():
    """Standard channel message -> lane key with user_id."""
    router = ConversationRouter()
    user = MockUser(42)
    channel = MockChannel(100)
    msg = MockMessage(author=user, channel=channel, guild_id=1)
    key = router.get_key(msg)
    assert key == ConversationKey(guild_id=1, channel_id=100, thread_id=None, user_id=42)

def test_route_thread_shared():
    """Thread message -> shared key with user_id=0."""
    router = ConversationRouter()
    user = MockUser(42)
    thread = MockThread(id=777, parent_id=100)
    msg = MockMessage(author=user, channel=thread, guild_id=1)
    key = router.get_key(msg)
    assert key.thread_id == 777
    assert key.user_id == 0  # Shared
    assert key.channel_id == 100  # Parent channel

def test_route_dm():
    """DM -> guild_id=0, no thread."""
    router = ConversationRouter()
    user = MockUser(42)
    dm = MockDMChannel(id=999)
    msg = MockMessage(author=user, channel=dm, guild_id=None)
    key = router.get_key(msg)
    assert key == ConversationKey(guild_id=0, channel_id=999, thread_id=None, user_id=42)

def test_reply_falls_through_to_lane():
    """Reply chains no longer get special tracking — falls through to lane."""
    router = ConversationRouter()
    user = MockUser(42)
    channel = MockChannel(100)
    ref = MagicMock()
    ref.message_id = 5001
    msg = MockMessage(author=user, channel=channel, guild_id=1, reference=ref)
    key = router.get_key(msg)
    assert key == ConversationKey(guild_id=1, channel_id=100, thread_id=None, user_id=42)

def test_two_users_same_thread_share_key():
    """Two different users in the same thread get the same key (shared session)."""
    router = ConversationRouter()
    thread = MockThread(id=777, parent_id=100)
    msg_a = MockMessage(author=MockUser(1), channel=thread, guild_id=1)
    msg_b = MockMessage(author=MockUser(2), channel=thread, guild_id=1)
    assert router.get_key(msg_a) == router.get_key(msg_b)

def test_two_users_same_channel_different_keys():
    """Two users in the same channel get different lane keys."""
    router = ConversationRouter()
    channel = MockChannel(100)
    msg_a = MockMessage(author=MockUser(1), channel=channel, guild_id=1)
    msg_b = MockMessage(author=MockUser(2), channel=channel, guild_id=1)
    assert router.get_key(msg_a) != router.get_key(msg_b)
