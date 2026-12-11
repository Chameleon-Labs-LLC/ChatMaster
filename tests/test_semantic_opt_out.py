"""Semantic search opt-outs hold once numpy makes the service live (PR #148 review)."""
from __future__ import annotations

import inspect
from types import SimpleNamespace

from app.discord_client import BBSBot


def _bot(index_on_store: bool = True, paused: bool = False):
    bot = object.__new__(BBSBot)
    bot.cfg = SimpleNamespace(semantic_search=SimpleNamespace(index_on_store=index_on_store))
    bot.storage = SimpleNamespace(_embedding_service=None)
    bot._embedding_service = object()
    bot._semantic_paused = paused
    return bot


def test_index_on_store_false_keeps_storage_detached():
    bot = _bot(index_on_store=False)
    bot.storage._embedding_service = object()  # stale attachment must be cleared
    bot._attach_semantic_indexing()
    assert bot.storage._embedding_service is None


def test_index_on_store_true_attaches_storage():
    bot = _bot(index_on_store=True)
    bot._attach_semantic_indexing()
    assert bot.storage._embedding_service is bot._embedding_service


def test_paused_service_is_not_active():
    assert _bot(paused=True)._semantic_active() is False
    assert _bot(paused=False)._semantic_active() is True


def test_no_service_is_not_active():
    bot = _bot()
    bot._embedding_service = None
    assert bot._semantic_active() is False


def test_query_and_reindex_paths_check_the_pause():
    src = inspect.getsource(BBSBot)
    assert 'search_type == "semantic" and self._semantic_active()' in src
    assert "if not self._semantic_active():\n" in src


def test_on_ready_builds_the_service_once():
    src = inspect.getsource(BBSBot)
    assert "and self._embedding_service is None):" in src
