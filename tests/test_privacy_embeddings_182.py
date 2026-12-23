"""Semantic-search vectors and /privacy delete (ops #182 item 19).

A message still queued for embedding when its row is deleted is neither sent
to the provider nor stored, and deleting a message removes its vector.
Real Storage and EmbeddingService; the provider call is stubbed."""
from __future__ import annotations

import asyncio

import numpy as np
import pytest

from app.embedding_service import EmbeddingService
from app.storage import Storage, delete_message_embeddings

MEMBER = 4242
OTHER = 5151
GUILD = 77
TEXT = "my private note about hunter2 that is long enough"


@pytest.fixture
async def env(tmp_path, monkeypatch):
    path = str(tmp_path / "emb.sqlite3")
    monkeypatch.setenv("DB_PATH", path)
    st = Storage(path)
    await st.init()
    svc = EmbeddingService(st, dimensions=3)
    await svc.ensure_table()
    sent: list[str] = []

    async def embed_batch(texts):
        sent.extend(texts)
        return [np.array([1.0, 0.0, 0.0], dtype=np.float32) for _ in texts]

    async def embed_text(text):
        sent.append(text)
        return np.array([1.0, 0.0, 0.0], dtype=np.float32)

    svc.embed_batch = embed_batch
    svc.embed_text = embed_text
    try:
        yield st, svc, sent
    finally:
        await svc.stop_worker()
        await st.close_all_connections()


async def _vector_ids(st):
    async with st.get_connection() as db:
        async with db.execute("SELECT message_id FROM message_embeddings") as c:
            return {int(r[0]) for r in await c.fetchall()}


async def _wait_for_vectors(st, expected, timeout=5.0):
    """Wait, within a bound, until the stored vectors are ``expected``: an
    empty queue only means the worker took the batch, not that it stored it."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        if await _vector_ids(st) == expected:
            return
        await asyncio.sleep(0.02)


async def test_a_queued_message_deleted_before_indexing_is_not_embedded(env):
    st, svc, sent = env
    st._embedding_service = svc  # queues on write, the worker is not running yet
    gone = await st.log_llm_message(1, MEMBER, GUILD, 5, "user", TEXT)
    kept = await st.log_llm_message(2, OTHER, GUILD, 5, "user", "someone else's long message here")
    async with st.get_connection() as db:
        await delete_message_embeddings(db, "user_id = ?", (str(MEMBER),))
        await db.execute("DELETE FROM llm_messages WHERE user_id = ?", (str(MEMBER),))
        await db.commit()

    await svc.start_worker()
    await _wait_for_vectors(st, {kept})

    assert TEXT not in sent
    assert await _vector_ids(st) == {kept}
    assert gone not in await _vector_ids(st)


async def test_deleting_a_message_removes_its_vector(env):
    st, svc, _ = env
    mid = await st.log_llm_message(1, MEMBER, GUILD, 5, "assistant", TEXT)
    assert await svc.index_message(mid, GUILD, 5, TEXT, "2026-01-01")
    assert await _vector_ids(st) == {mid}
    await st.delete_llm_message(mid)
    assert await _vector_ids(st) == set()


async def test_a_vector_is_not_stored_for_a_row_deleted_during_the_call(env):
    st, svc, _ = env
    mid = await st.log_llm_message(1, MEMBER, GUILD, 5, "user", TEXT)

    async def embed_text(text):
        await st.delete_llm_message(mid)  # the delete lands mid-call
        return np.array([1.0, 0.0, 0.0], dtype=np.float32)

    svc.embed_text = embed_text
    assert not await svc.index_message(mid, GUILD, 5, TEXT, "2026-01-01")
    assert await _vector_ids(st) == set()


async def test_a_reused_id_does_not_take_the_old_text_vector(env):
    st, svc, sent = env
    mid = await st.log_llm_message(1, MEMBER, GUILD, 5, "user", TEXT)
    await st.delete_llm_message(mid)
    # SQLite may hand the same id to the next row.
    async with st.get_connection() as db:
        await db.execute(
            "INSERT INTO llm_messages(id, scope_id, channel_id, user_id, role, content, created_at) "
            "VALUES (?, ?, 5, ?, 'user', 'a newer message from someone else', 'now')",
            (mid, str(GUILD), str(OTHER)),
        )
        await db.commit()
    assert not await svc.index_message(mid, GUILD, 5, TEXT, "2026-01-01")
    assert TEXT not in sent and await _vector_ids(st) == set()


async def test_without_semantic_search_the_delete_has_nothing_to_remove(tmp_path, monkeypatch):
    path = str(tmp_path / "plain.sqlite3")
    monkeypatch.setenv("DB_PATH", path)
    st = Storage(path)
    await st.init()
    try:
        mid = await st.log_llm_message(1, MEMBER, GUILD, 5, "user", TEXT)
        async with st.get_connection() as db:
            assert await delete_message_embeddings(db, "user_id = ?", (str(MEMBER),)) == 0
        await st.delete_llm_message(mid)
    finally:
        await st.close_all_connections()


async def test_the_purge_sweeps_vectors_whose_message_is_gone(env):
    st, svc, _ = env
    old = await st.log_llm_message(1, MEMBER, GUILD, 5, "user", TEXT)
    assert await svc.index_message(old, GUILD, 5, TEXT, "2026-01-01")
    live = await st.log_llm_message(2, OTHER, GUILD, 5, "user", "someone else's long message here")
    assert await svc.index_message(live, GUILD, 5, "someone else's long message here", "2026-01-01")
    async with st.get_connection() as db:
        await db.execute("UPDATE llm_messages SET created_at = '2000-01-01' WHERE id = ?", (old,))
        await db.commit()
    assert await st.purge_old_messages(retention_days=30) == 1
    assert await _vector_ids(st) == {live}  # a live message keeps its vector


async def test_a_failed_vector_cleanup_still_deletes_the_message(env, monkeypatch):
    import app.storage as storage_mod

    st, svc, _ = env
    mid = await st.log_llm_message(1, MEMBER, GUILD, 5, "assistant", TEXT)

    async def broken(db):
        raise RuntimeError("vector table unavailable")

    monkeypatch.setattr(storage_mod, "_embeddings_table_exists", broken)
    await st.delete_llm_message(mid)
    async with st.get_connection() as db:
        async with db.execute("SELECT 1 FROM llm_messages WHERE id = ?", (mid,)) as c:
            assert await c.fetchone() is None


async def test_a_reindex_skips_a_message_deleted_between_batches(env):
    """The reindex reads its rows once: a message deleted while an earlier
    batch is with the provider is not sent in a later batch (PR 122 council)."""
    st, svc, sent = env
    first = await st.log_llm_message(1, OTHER, GUILD, 5, "user", "someone else's long message here")
    gone = await st.log_llm_message(2, MEMBER, GUILD, 5, "user", TEXT)
    calls = []

    async def embed_batch(texts):
        calls.append(list(texts))
        if len(calls) == 1:
            await st.delete_llm_message(gone)  # lands while batch one is out
        sent.extend(texts)
        return [np.array([1.0, 0.0, 0.0], dtype=np.float32) for _ in texts]

    svc.embed_batch = embed_batch
    assert await svc.reindex_all(GUILD, batch_size=1) == 1
    assert TEXT not in sent
    assert calls == [["someone else's long message here"]]
    assert await _vector_ids(st) == {first}
