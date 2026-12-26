"""Embedding service for semantic search.

Generates text embeddings via OpenAI API (through litellm) and stores them
in SQLite as BLOB-encoded numpy arrays. Provides cosine similarity search
and hybrid search combining FTS5 + semantic results.
"""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

log = logging.getLogger("embedding_service")


@dataclass
class SemanticResult:
    """A single semantic search result."""
    message_id: int
    content: str
    created_at: str
    role: str
    score: float  # cosine similarity (0-1, higher is better)


class EmbeddingService:
    """Manages text embeddings for semantic search.

    Uses OpenAI's text-embedding-3-small via litellm for embedding generation,
    and numpy for cosine similarity computation. Embeddings are stored as BLOBs
    in a SQLite table alongside the message ID.
    """

    def __init__(
        self,
        storage: Any,
        model: str = "text-embedding-3-small",
        dimensions: int = 1536,
        api_key: str = "",
    ):
        self.storage = storage
        self.model = model
        self.dimensions = dimensions
        self.api_key = api_key
        self._queue: asyncio.Queue[Tuple[int, str]] = asyncio.Queue()
        self._worker_task: Optional[asyncio.Task] = None
        self._embed_count = 0
        self._embed_errors = 0
        log.info(f"EmbeddingService initialized: model={model}, dim={dimensions}")

    async def ensure_table(self) -> None:
        """Create the message_embeddings table if it doesn't exist."""
        async with self.storage.get_connection() as db:
            await db.execute("""
                CREATE TABLE IF NOT EXISTS message_embeddings (
                    message_id INTEGER PRIMARY KEY,
                    scope_id TEXT NOT NULL,
                    channel_id TEXT NOT NULL,
                    embedding BLOB NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            await db.execute("""
                CREATE INDEX IF NOT EXISTS idx_embeddings_scope
                ON message_embeddings(scope_id)
            """)
            await db.execute("""
                CREATE INDEX IF NOT EXISTS idx_embeddings_channel
                ON message_embeddings(scope_id, channel_id)
            """)
            await db.commit()
        log.info("message_embeddings table ensured")

    # ── Embedding Generation ─────────────────────────────────────────

    async def embed_text(self, text: str) -> Optional[np.ndarray]:
        """Generate embedding for a single text string.

        Returns numpy array of shape (dimensions,) or None on error.
        """
        result = await self.embed_batch([text])
        return result[0] if result else None

    async def embed_batch(self, texts: List[str]) -> List[Optional[np.ndarray]]:
        """Generate embeddings for a batch of texts.

        Returns list of numpy arrays (or None for failed items).
        """
        if not texts:
            return []

        try:
            import litellm
            # Set API key if provided
            if self.api_key:
                import os
                os.environ.setdefault("OPENAI_API_KEY", self.api_key)

            response = await litellm.aembedding(
                model=self.model,
                input=texts,
                dimensions=self.dimensions,
            )

            results = []
            for item in response.data:
                vec = np.array(item["embedding"], dtype=np.float32)
                results.append(vec)
            self._embed_count += len(texts)
            return results

        except Exception as e:
            log.error(f"Embedding API error: {e}")
            self._embed_errors += 1
            return [None] * len(texts)

    # ── Storage ──────────────────────────────────────────────────────

    @staticmethod
    def _vec_to_blob(vec: np.ndarray) -> bytes:
        """Pack numpy float32 array to bytes."""
        return vec.astype(np.float32).tobytes()

    @staticmethod
    def _blob_to_vec(blob: bytes) -> np.ndarray:
        """Unpack bytes to numpy float32 array."""
        return np.frombuffer(blob, dtype=np.float32)

    async def store_embedding(
        self,
        message_id: int,
        scope_id: int,
        channel_id: int,
        embedding: np.ndarray,
        created_at: str,
        content: Optional[str] = None,
    ) -> bool:
        """Store a message embedding in the database. With ``content``, it is
        stored only while that message is still saved with that text, in the
        same statement, so a message deleted meanwhile (or an id reused by a
        newer message) gets no vector (ops #182). Returns True if stored."""
        blob = self._vec_to_blob(embedding)
        async with self.storage.get_connection() as db:
            if content is None:
                cur = await db.execute(
                    """INSERT OR REPLACE INTO message_embeddings
                       (message_id, scope_id, channel_id, embedding, created_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (message_id, str(scope_id), str(channel_id), blob, created_at),
                )
            else:
                cur = await db.execute(
                    """INSERT OR REPLACE INTO message_embeddings
                       (message_id, scope_id, channel_id, embedding, created_at)
                       SELECT ?, ?, ?, ?, ?
                       WHERE EXISTS (SELECT 1 FROM llm_messages
                                     WHERE id = ? AND content = ?)""",
                    (message_id, str(scope_id), str(channel_id), blob, created_at,
                     message_id, content),
                )
            await db.commit()
            return bool(cur.rowcount)

    async def _still_saved(self, items: List[Tuple[int, str]]) -> set:
        """The ids among ``(message_id, content)`` pairs whose message is
        still saved with that text: a queued message deleted since it was
        queued is not sent to the embedding provider (ops #182)."""
        if not items:
            return set()
        wanted = dict(items)
        found = set()
        async with self.storage.get_connection() as db:
            ids = list(wanted)
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                marks = ",".join("?" * len(chunk))
                async with db.execute(
                    f"SELECT id, content FROM llm_messages WHERE id IN ({marks})",
                    chunk,
                ) as cur:
                    for mid, text in await cur.fetchall():
                        if wanted.get(int(mid)) == text:
                            found.add(int(mid))
        return found

    # ── Indexing Pipeline ────────────────────────────────────────────

    async def index_message(
        self,
        message_id: int,
        scope_id: int,
        channel_id: int,
        content: str,
        created_at: str,
    ) -> bool:
        """Embed and store a single message. Returns True on success."""
        if not content or len(content.strip()) < 10:
            return False  # Skip very short messages

        if message_id not in await self._still_saved([(message_id, content)]):
            return False
        vec = await self.embed_text(content)
        if vec is None:
            return False

        return await self.store_embedding(
            message_id, scope_id, channel_id, vec, created_at, content=content,
        )

    def queue_message(self, message_id: int, scope_id: int, channel_id: int,
                      content: str, created_at: str) -> None:
        """Queue a message for async background embedding."""
        if content and len(content.strip()) >= 10:
            self._queue.put_nowait((message_id, f"{scope_id}|{channel_id}|{created_at}|{content}"))

    async def start_worker(self, batch_size: int = 50) -> None:
        """Start the background embedding worker."""
        if self._worker_task and not self._worker_task.done():
            return

        async def _worker():
            log.info("Embedding worker started")
            while True:
                batch_ids = []
                batch_data = []
                try:
                    # Collect up to batch_size items (wait for at least one)
                    msg_id, data = await self._queue.get()
                    batch_ids.append(msg_id)
                    batch_data.append(data)

                    # Drain more items if available (non-blocking)
                    while len(batch_ids) < batch_size:
                        try:
                            msg_id, data = self._queue.get_nowait()
                            batch_ids.append(msg_id)
                            batch_data.append(data)
                        except asyncio.QueueEmpty:
                            break

                    # Parse and embed
                    texts = []
                    meta = []
                    for mid, d in zip(batch_ids, batch_data):
                        parts = d.split("|", 3)
                        if len(parts) == 4:
                            scope_id, channel_id, created_at, content = parts
                            texts.append(content)
                            meta.append((mid, int(scope_id), int(channel_id), created_at))

                    # A message deleted while it waited here is neither
                    # sent to the provider nor stored (ops #182).
                    if texts:
                        kept = await self._still_saved(
                            [(m[0], t) for m, t in zip(meta, texts)]
                        )
                        pairs = [(m, t) for m, t in zip(meta, texts) if m[0] in kept]
                        meta = [m for m, _ in pairs]
                        texts = [t for _, t in pairs]

                    if texts:
                        embeddings = await self.embed_batch(texts)
                        for (mid, sid, cid, cat), emb, text in zip(meta, embeddings, texts):
                            if emb is not None:
                                await self.store_embedding(mid, sid, cid, emb, cat, content=text)

                    log.debug(f"Embedding worker processed {len(texts)} messages")

                except asyncio.CancelledError:
                    log.info("Embedding worker cancelled")
                    break
                except Exception as e:
                    log.error(f"Embedding worker error: {e}", exc_info=True)
                    await asyncio.sleep(1)

        async def _unattributed_worker():
            # Shared by every server: never bill its calls to the server
            # whose command or message happened to start it.
            from app import cost_audit
            cost_audit.set_background_scope()
            await _worker()

        self._worker_task = asyncio.create_task(_unattributed_worker())

    async def stop_worker(self) -> None:
        """Stop the background embedding worker."""
        if self._worker_task and not self._worker_task.done():
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        self._worker_task = None

    async def reindex_all(self, scope_id: int, batch_size: int = 50,
                          should_continue: Optional[Callable[[], bool]] = None) -> int:
        """Bulk reindex all messages for a guild. Returns count of indexed messages.

        should_continue is asked before each batch; when it returns False
        (an admin paused semantic search) the job stops and sends nothing
        more to the embedding provider."""
        count = 0
        async with self.storage.get_connection() as db:
            # Get all messages that don't have embeddings yet
            async with db.execute(
                """SELECT m.id, m.scope_id, m.channel_id, m.content, m.created_at
                   FROM llm_messages m
                   LEFT JOIN message_embeddings e ON m.id = e.message_id
                   WHERE m.scope_id = ? AND e.message_id IS NULL
                   AND length(m.content) >= 10
                   AND (m.is_report_context IS NULL OR m.is_report_context = 0)
                   ORDER BY m.id""",
                (str(scope_id),)
            ) as cur:
                rows = await cur.fetchall()

        log.info(f"Reindex: {len(rows)} unindexed messages for scope {scope_id}")

        # Process in batches
        for i in range(0, len(rows), batch_size):
            if should_continue is not None and not should_continue():
                log.info(f"Reindex stopped after {count} messages: semantic search was paused")
                break
            batch = rows[i:i + batch_size]
            # The rows were read before the loop: a message deleted since
            # (a /privacy delete during a long reindex) is not sent to the
            # provider (ops #182).
            kept = await self._still_saved([(int(r[0]), r[3]) for r in batch])
            batch = [r for r in batch if int(r[0]) in kept]
            if not batch:
                continue
            # Asked again right before the provider call: a pause can land
            # while the check above awaits the database.
            if should_continue is not None and not should_continue():
                log.info(f"Reindex stopped after {count} messages: semantic search was paused")
                break
            texts = [r[3] for r in batch]  # content
            embeddings = await self.embed_batch(texts)

            for row, emb in zip(batch, embeddings):
                if emb is not None:
                    msg_id, sid, cid, text, created_at = row
                    if await self.store_embedding(
                        int(msg_id), int(sid), int(cid), emb, created_at, content=text,
                    ):
                        count += 1

            log.info(f"Reindex progress: {min(i + batch_size, len(rows))}/{len(rows)}")

        return count

    # ── Semantic Search ──────────────────────────────────────────────

    async def search_similar(
        self,
        query: str,
        scope_id: int,
        channel_id: Optional[int] = None,
        limit: int = 10,
        threshold: float = 0.7,
        allowed_channel_ids: Optional[List[int]] = None,
        user_id: Optional[int] = None,
    ) -> List[SemanticResult]:
        """Find semantically similar messages using cosine similarity.

        Args:
            query: Search query text
            scope_id: Guild ID filter
            channel_id: Optional channel ID filter
            limit: Maximum results
            threshold: Minimum cosine similarity (0-1)
            allowed_channel_ids: If set, only return results from these channels
            user_id: The member asking. A row built from a restricted
                repository (``restricted_repos``) is returned only from this
                member's own messages (ops #168); with no ``user_id`` no
                marked row is returned. In direct messages (scope ``0``)
                with no channel filter only this member's rows are searched.

        Returns:
            List of SemanticResult sorted by similarity (descending)
        """
        query_vec = await self.embed_text(query)
        if query_vec is None:
            return []

        where = ["e.scope_id = ?"]
        params: list = [str(scope_id)]
        if channel_id is not None:
            where.append("e.channel_id = ?")
            params.append(str(channel_id))
        elif allowed_channel_ids is not None:
            placeholders = ",".join("?" for _ in allowed_channel_ids) or "NULL"
            where.append(f"e.channel_id IN ({placeholders})")
            params.extend(str(cid) for cid in allowed_channel_ids)
        elif int(scope_id or 0) == 0:
            # Every direct message shares scope 0: never search other members'.
            if user_id is None:
                return []
            where.append("m.user_id = ?")
            params.append(str(user_id))
        # A private-repository answer reaches nobody else's prompt (ops #168).
        if user_id is None:
            where.append("m.restricted_repos IS NULL")
        else:
            where.append("(m.restricted_repos IS NULL OR m.user_id = ?)")
            params.append(str(user_id))
        sql = f"""SELECT e.message_id, e.embedding, m.content, m.created_at, m.role,
                         m.restricted_repos
                  FROM message_embeddings e
                  JOIN llm_messages m ON e.message_id = m.id
                  WHERE {" AND ".join(where)}"""

        async with self.storage.get_connection() as db:
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()

        if not rows:
            return []

        # Compute cosine similarity for all stored embeddings
        results = []
        query_norm = query_vec / (np.linalg.norm(query_vec) + 1e-10)

        marks_by_id: dict = {}
        for msg_id, blob, content, created_at, role, marks in rows:
            stored_vec = self._blob_to_vec(blob)
            stored_norm = stored_vec / (np.linalg.norm(stored_vec) + 1e-10)
            similarity = float(np.dot(query_norm, stored_norm))

            if similarity >= threshold:
                marks_by_id[int(msg_id)] = marks
                results.append(SemanticResult(
                    message_id=int(msg_id),
                    content=content or "",
                    created_at=created_at or "",
                    role=role or "",
                    score=similarity,
                ))

        # Sort by similarity descending
        results.sort(key=lambda r: r.score, reverse=True)
        results = results[:limit]
        # Recalled text keeps its restricted-repository marks (#42).
        from app.repo_access import note_restricted_marks
        note_restricted_marks(marks_by_id.get(r.message_id) for r in results)
        return results

    # ── Hybrid Search (FTS5 + Semantic) ──────────────────────────────

    async def hybrid_search(
        self,
        query: str,
        user_id: int,
        scope_id: int,
        channel_id: Optional[int] = None,
        limit: int = 10,
        threshold: float = 0.7,
        allowed_channel_ids: Optional[List[int]] = None,
    ) -> List[SemanticResult]:
        """Run FTS5 and semantic search in parallel, merge with RRF.

        Args:
            query: Search query text
            user_id: User ID for FTS search
            scope_id: Guild ID
            channel_id: Optional channel filter
            limit: Maximum results
            threshold: Semantic similarity threshold
            allowed_channel_ids: If set, only return results from these channels

        Returns:
            Merged and ranked results
        """
        # Run both searches in parallel
        fts_task = asyncio.create_task(
            self.storage.search_messages_fts(
                user_id=user_id,
                query=query,
                scope_id=scope_id,
                channel_id=channel_id,
                limit=limit * 2,
            )
        )
        semantic_task = asyncio.create_task(
            self.search_similar(
                query=query,
                scope_id=scope_id,
                channel_id=channel_id,
                limit=limit * 2,
                threshold=threshold,
                allowed_channel_ids=allowed_channel_ids,
                user_id=user_id,
            )
        )

        fts_results, semantic_results = await asyncio.gather(
            fts_task, semantic_task, return_exceptions=True
        )

        # Handle errors gracefully
        if isinstance(fts_results, Exception):
            log.error(f"FTS search error in hybrid: {fts_results}")
            fts_results = []
        if isinstance(semantic_results, Exception):
            log.error(f"Semantic search error in hybrid: {semantic_results}")
            semantic_results = []

        # Convert FTS results to SemanticResult format for merging
        fts_items = []
        for msg_id, created_at, role, content, score in fts_results:
            fts_items.append(SemanticResult(
                message_id=msg_id,
                content=content,
                created_at=created_at,
                role=role,
                score=abs(score),  # BM25 scores are negative
            ))

        # Reciprocal Rank Fusion (RRF) merging
        merged = self._reciprocal_rank_fusion(
            [fts_items, semantic_results], k=60
        )

        return merged[:limit]

    @staticmethod
    def _reciprocal_rank_fusion(
        result_lists: List[List[SemanticResult]], k: int = 60
    ) -> List[SemanticResult]:
        """Merge multiple ranked result lists using RRF.

        RRF score = sum(1 / (k + rank)) across all lists.
        """
        scores: Dict[int, float] = defaultdict(float)
        items: Dict[int, SemanticResult] = {}

        for result_list in result_lists:
            for rank, result in enumerate(result_list):
                scores[result.message_id] += 1.0 / (k + rank + 1)
                # Keep the item with highest individual score
                if result.message_id not in items or result.score > items[result.message_id].score:
                    items[result.message_id] = result

        # Sort by RRF score descending
        ranked_ids = sorted(scores.keys(), key=lambda mid: scores[mid], reverse=True)

        # Update scores to RRF scores for transparency
        results = []
        for mid in ranked_ids:
            item = items[mid]
            item.score = scores[mid]
            results.append(item)

        return results

    # ── Stats ────────────────────────────────────────────────────────

    async def get_stats(self, scope_id: Optional[int] = None) -> Dict[str, Any]:
        """Get indexing statistics."""
        async with self.storage.get_connection() as db:
            if scope_id is not None:
                async with db.execute(
                    "SELECT COUNT(*) FROM message_embeddings WHERE scope_id = ?",
                    (str(scope_id),)
                ) as cur:
                    row = await cur.fetchone()
                    indexed = row[0] if row else 0

                async with db.execute(
                    """SELECT COUNT(*) FROM llm_messages
                       WHERE scope_id = ? AND length(content) >= 10
                       AND (is_report_context IS NULL OR is_report_context = 0)""",
                    (str(scope_id),)
                ) as cur:
                    row = await cur.fetchone()
                    total = row[0] if row else 0
            else:
                async with db.execute("SELECT COUNT(*) FROM message_embeddings") as cur:
                    row = await cur.fetchone()
                    indexed = row[0] if row else 0
                total = indexed  # Can't easily count all without scope

        return {
            "model": self.model,
            "dimensions": self.dimensions,
            "indexed_messages": indexed,
            "total_messages": total,
            "embed_count": self._embed_count,
            "embed_errors": self._embed_errors,
            "queue_size": self._queue.qsize(),
            "worker_running": self._worker_task is not None and not self._worker_task.done(),
        }
