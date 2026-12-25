"""The bot's Discord status text names no server (every server sees it)."""
from app.bot_status import bot_status_text


def test_idle_status():
    assert bot_status_text(0) == "for @mentions"


def test_negative_count_reads_as_idle():
    assert bot_status_text(-1) == "for @mentions"


def test_one_chat():
    assert bot_status_text(1) == "1 active chat"


def test_many_chats():
    assert bot_status_text(3) == "3 active chats"


def test_no_server_name_in_any_status():
    for n in (0, 1, 2, 50):
        assert "Chameleon Labs" not in bot_status_text(n)
