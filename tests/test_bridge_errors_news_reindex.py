"""Bridge error replies, server-scoped news items and a reindex that stops
when semantic search is paused."""
from __future__ import annotations

import numpy as np
import pytest
from discord import app_commands

import app.discord_client as dc
from app.embedding_service import EmbeddingService
from app.storage import Storage

SECRET = "SENTINEL_NOT_A_KEY"
GUILD = 77
OTHER_GUILD = 88


# ── error replies ────────────────────────────────────────────────────

def _invoke_error(original: BaseException) -> app_commands.CommandInvokeError:
    """discord.py's wrapper, as _do_call raises it, without a real command."""
    err = app_commands.CommandInvokeError.__new__(app_commands.CommandInvokeError)
    err.original = original
    err.command = None
    Exception.__init__(err, f"Command 'x' raised an exception: {type(original).__name__}: {original}")
    return err


@pytest.mark.parametrize("wrap", [False, True], ids=["direct", "CommandInvokeError"])
def test_error_reply_never_shows_the_exception_text(wrap):
    original = RuntimeError(f"401: invalid key {SECRET} for https://x:{SECRET}@host/repo.git")
    exc = _invoke_error(original) if wrap else original
    assert SECRET in str(exc)  # the case the reply must hide
    reply = dc._error_reply("🤖 Bot command `/toolconfig` failed", exc)
    assert SECRET not in reply
    assert "(RuntimeError)" in reply


def test_bridge_catch_all_uses_the_error_reply():
    import inspect

    source = inspect.getsource(dc)
    assert 'failed: {exc}' not in source
    assert '_error_reply(f"🤖 Bot command `/{command_name}` failed", exc)' in source


def test_only_argument_errors_echo_their_text():
    """The parse-error reply shows the caller's own input; any other
    ValueError reaches the generic reply."""
    import inspect

    source = inspect.getsource(dc)
    assert "except _BridgeArgumentError as exc:" in source
    assert issubclass(dc._BridgeArgumentError, ValueError)


@pytest.mark.parametrize("raw", ["abc", "1.5"])
def test_a_bad_number_is_an_argument_error(raw):
    class P:
        name = "limit"
        choices = []
        type = dc.discord.AppCommandOptionType.integer
        min_value = None
        max_value = None

    with pytest.raises(dc._BridgeArgumentError, match="'limit' must be a whole number"):
        dc.BBSBot._coerce_bridge_parameter_value(object.__new__(dc.BBSBot), P(), raw)


# ── news items stay in their server ──────────────────────────────────

@pytest.fixture
async def st(tmp_path, monkeypatch):
    path = str(tmp_path / "news.sqlite3")
    monkeypatch.setenv("DB_PATH", path)
    s = Storage(path)
    await s.init()
    try:
        yield s
    finally:
        await s.close_all_connections()


async def test_news_get_edit_delete_refuse_another_servers_item(st):
    nid = await st.add_news(GUILD, "Title", "Body", 1)
    assert await st.get_news_item(nid, guild_id=OTHER_GUILD) is None
    assert await st.update_news(nid, "Changed", "Changed", guild_id=OTHER_GUILD) is False
    assert await st.delete_news(nid, guild_id=OTHER_GUILD) is False
    item = await st.get_news_item(nid, guild_id=GUILD)
    assert item is not None and item[1] == "Title" and item[2] == "Body"


async def test_news_get_edit_delete_work_in_their_own_server(st):
    nid = await st.add_news(GUILD, "Title", "Body", 1)
    assert await st.update_news(nid, "New", "Text", guild_id=GUILD) is True
    assert (await st.get_news_item(nid, guild_id=GUILD))[1:3] == ("New", "Text")
    assert await st.delete_news(nid, guild_id=GUILD) is True
    assert await st.get_news_item(nid, guild_id=GUILD) is None


@pytest.mark.parametrize("name", ["get_news_item", "update_news", "delete_news"])
def test_news_lookups_require_the_server(name):
    import inspect

    param = inspect.signature(getattr(Storage, name)).parameters["guild_id"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default is inspect.Parameter.empty


# ── reindex stops when paused ────────────────────────────────────────

async def test_reindex_stops_between_batches_when_paused(st):
    svc = EmbeddingService(st, dimensions=3)
    await svc.ensure_table()
    for n in range(3):
        await st.log_llm_message(n + 1, 10 + n, GUILD, 5, "user", f"a long enough message number {n}")
    calls: list[list[str]] = []
    active = {"on": True}

    async def embed_batch(texts):
        calls.append(list(texts))
        active["on"] = False  # an admin pauses semantic search during batch one
        return [np.array([1.0, 0.0, 0.0], dtype=np.float32) for _ in texts]

    svc.embed_batch = embed_batch
    count = await svc.reindex_all(GUILD, batch_size=1, should_continue=lambda: active["on"])
    assert count == 1
    assert len(calls) == 1


async def test_reindex_without_a_check_indexes_everything(st):
    svc = EmbeddingService(st, dimensions=3)
    await svc.ensure_table()
    for n in range(3):
        await st.log_llm_message(n + 1, 10 + n, GUILD, 5, "user", f"a long enough message number {n}")

    async def embed_batch(texts):
        return [np.array([1.0, 0.0, 0.0], dtype=np.float32) for _ in texts]

    svc.embed_batch = embed_batch
    assert await svc.reindex_all(GUILD, batch_size=1) == 3
