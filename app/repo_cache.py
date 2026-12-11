"""Repository cache management for GitHub API responses.

This module provides caching utilities to reduce GitHub API rate limit impact
and improve response times for repository queries.
"""

import asyncio
import hashlib
import json
import logging
import os
import re
import weakref
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

log = logging.getLogger(__name__)


def search_cache_prefix(owner: str, repo: str) -> str:
    """File-name prefix of a repo's cached search results (case-folded, as
    GitHub names are case-insensitive)."""
    return f"{owner.lower()}__{repo.lower()}__"


# Field of an overview or file-content entry naming the repository generation
# it was read for (RepoCacheManager.set_overview, #132 review).
CACHE_BINDING_KEY = "cache_binding"


def _binding_suffix(binding: Optional[str]) -> str:
    """Cache-key suffix for a bound entry: each repository generation gets its
    own file, so a late write for an older generation never replaces the
    current generation's entry (#132 review). Empty when unbound."""
    if binding is None:
        return ""
    digest = hashlib.sha256(binding.encode("utf-8", errors="surrogatepass")).hexdigest()
    return "/" + digest[:16]


class RepoCacheManager:
    """Manages local caching for GitHub API responses."""

    def __init__(self, cache_dir: str = ".repo_cache", default_ttl_seconds: int = 3600):
        """Initialize the cache manager.

        Args:
            cache_dir: Directory to store cached data
            default_ttl_seconds: Default time-to-live for cache entries (default: 1 hour)
        """
        self.cache_dir = Path(cache_dir)
        self.default_ttl = default_ttl_seconds
        # Weak values: a lock stays registered only while a caller holds or
        # awaits it, so a long-running bot does not keep one per path of
        # every old repository generation. Deleting a file never evicts a
        # lock that an operation is still waiting on (#132 review).
        self._locks: "weakref.WeakValueDictionary[str, asyncio.Lock]" = (
            weakref.WeakValueDictionary()
        )
        self._ensure_cache_structure()

    def _get_lock(self, cache_file: Path) -> asyncio.Lock:
        """Get the shared lock for a cache file, creating it if needed. The
        registry holds it weakly: the caller's reference (``async with``)
        keeps it alive for as long as it is held or awaited."""
        key = str(cache_file)
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def _ensure_cache_structure(self):
        """Create cache directory structure if it doesn't exist."""
        directories = [
            self.cache_dir / "metadata",  # Repo metadata, README, file tree
            self.cache_dir / "files",     # Individual file contents
            self.cache_dir / "search",    # Search query results
            self.cache_dir / "repos",     # Cloned repositories
        ]
        for directory in directories:
            directory.mkdir(parents=True, exist_ok=True)

    def _get_cache_key(self, owner: str, repo: str, cache_type: str) -> str:
        """Generate cache key for a repository item.

        Args:
            owner: Repository owner
            repo: Repository name
            cache_type: Type of cached data (metadata, file, search, etc.)

        Returns:
            Cache key string
        """
        return f"{owner}/{repo}/{cache_type}"

    def _get_cache_path(self, cache_key: str, extension: str = ".json") -> Path:
        """Get file path for a cache entry.

        Args:
            cache_key: Cache key (e.g., "owner/repo/metadata")
            extension: File extension (default: .json)

        Returns:
            Path object for cache file
        """
        # Replace slashes with underscores for filesystem
        safe_key = cache_key.replace("/", "_")
        # Keys are "owner/repo/<type>[/...]"; the third segment names the
        # cache namespace directory (metadata, files, search, ...)
        parts = cache_key.split("/")
        cache_type = parts[2] if len(parts) > 2 else parts[-1]
        return self.cache_dir / cache_type / f"{safe_key}{extension}"

    def _is_expired(self, cache_file: Path, ttl_seconds: Optional[int] = None) -> bool:
        """Check if a cache file is expired.

        Args:
            cache_file: Path to cache file
            ttl_seconds: Time-to-live in seconds (uses default if None)

        Returns:
            True if expired or doesn't exist, False otherwise
        """
        # Readers treat an entry whose age is unknown (missing, or a stat
        # that failed) as a miss: they fetch from GitHub instead of failing.
        return self._expiry_state(cache_file, ttl_seconds) is not False

    def _expiry_state(
        self, cache_file: Path, ttl_seconds: Optional[int] = None
    ) -> Optional[bool]:
        """Return True when the entry is confirmed expired, False when it is
        confirmed fresh, and None when its age cannot be read.

        ``cleanup_expired`` deletes only on True, so a transient stat error
        never removes a fresh entry.
        """
        try:
            # One stat: an entry removed meanwhile (by another process or an
            # invalidation) is a cache miss, not an error.
            mtime = cache_file.stat().st_mtime
        except FileNotFoundError:
            return None
        except OSError as e:
            # An unreadable cache (permissions, a broken mount): the age is
            # unknown, so readers miss and cleanup leaves the entry alone.
            log.warning(f"Cache entry {cache_file.name} unreadable, expiry unknown: {e}")
            return None

        ttl = ttl_seconds if ttl_seconds is not None else self.default_ttl
        file_age = datetime.now().timestamp() - mtime
        return file_age > ttl

    async def get_metadata(self, owner: str, repo: str) -> Optional[Dict[str, Any]]:
        """Retrieve cached repository metadata.

        Args:
            owner: Repository owner
            repo: Repository name

        Returns:
            Cached metadata dict or None if not cached/expired
        """
        cache_key = self._get_cache_key(owner, repo, "metadata")
        cache_file = self._get_cache_path(cache_key)

        if self._is_expired(cache_file):
            log.debug(f"Cache miss (expired): {cache_key}")
            return None

        try:
            async with self._get_lock(cache_file):
                with open(cache_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                log.debug(f"Cache hit: {cache_key}")
                return data
        except Exception as e:
            log.warning(f"Failed to read cache {cache_key}: {e}")
            return None

    async def set_metadata(self, owner: str, repo: str, data: Dict[str, Any]):
        """Store repository metadata in cache.

        Args:
            owner: Repository owner
            repo: Repository name
            data: Metadata to cache
        """
        cache_key = self._get_cache_key(owner, repo, "metadata")
        cache_file = self._get_cache_path(cache_key)

        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            async with self._get_lock(cache_file):
                with open(cache_file, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
            log.debug(f"Cached metadata: {cache_key}")
        except Exception as e:
            log.error(f"Failed to cache metadata {cache_key}: {e}")

    async def get_overview(
        self, owner: str, repo: str, binding: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Retrieve the cached repo overview (README, tree, formatted output).

        Kept apart from ``get_metadata``, which holds the indexer's visibility
        metadata in a different shape (#128).

        ``binding`` (see set_overview): when given, only an entry written
        with the same binding is returned.
        """
        cache_key = self._get_cache_key(owner, repo, "overview" + _binding_suffix(binding))
        cache_file = self._get_cache_path(cache_key)
        if self._is_expired(cache_file):
            return None
        try:
            async with self._get_lock(cache_file):
                with open(cache_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
        except Exception as e:
            log.warning(f"Failed to read cache {cache_key}: {e}")
            return None
        if binding is not None and (
            not isinstance(data, dict) or data.get(CACHE_BINDING_KEY) != binding
        ):
            log.debug(f"Cache miss (other repository generation): {cache_key}")
            return None
        return data

    async def set_overview(
        self, owner: str, repo: str, data: Dict[str, Any], binding: Optional[str] = None
    ):
        """Store the repo overview produced by fetch_github_info.

        ``binding`` names the repository generation the content was read
        for (its GitHub id and visibility version): a request that started
        before a rebuild can still write, but its entry never satisfies a
        read for the newer generation (#132 review). A bound entry is stored
        under its own generation's key as well, so such a late write cannot
        replace the newer generation's entry either."""
        cache_key = self._get_cache_key(owner, repo, "overview" + _binding_suffix(binding))
        cache_file = self._get_cache_path(cache_key)
        if binding is not None:
            data = {**data, CACHE_BINDING_KEY: binding}
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            async with self._get_lock(cache_file):
                with open(cache_file, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
        except Exception as e:
            log.error(f"Failed to cache overview {cache_key}: {e}")

    async def get_file_content(
        self, owner: str, repo: str, file_path: str, content_hash: Optional[str] = None,
        binding: Optional[str] = None,
    ) -> Optional[str]:
        """Retrieve cached file content.

        Args:
            owner: Repository owner
            repo: Repository name
            file_path: Path to file in repository
            content_hash: Optional SHA hash to verify cache validity
            binding: Repository generation (see set_overview); when given,
                only an entry written with the same binding is returned

        Returns:
            Cached file content or None if not cached/expired/hash mismatch
        """
        # Generate cache key from file path hash
        path_hash = hashlib.sha256(file_path.encode()).hexdigest()[:16]
        cache_key = self._get_cache_key(
            owner, repo, f"files/{path_hash}" + _binding_suffix(binding)
        )
        cache_file = self._get_cache_path(cache_key, extension=".txt")

        if self._is_expired(cache_file):
            log.debug(f"Cache miss (expired): {cache_key}")
            return None

        try:
            async with self._get_lock(cache_file):
                with open(cache_file, "r", encoding="utf-8") as f:
                    cached_data = json.load(f)

            # Verify content hash if provided
            if content_hash and cached_data.get("hash") != content_hash:
                log.debug(f"Cache miss (hash mismatch): {cache_key}")
                return None
            if binding is not None and cached_data.get(CACHE_BINDING_KEY) != binding:
                log.debug(f"Cache miss (other repository generation): {cache_key}")
                return None

            log.debug(f"Cache hit: {cache_key}")
            return cached_data.get("content")
        except Exception as e:
            log.warning(f"Failed to read cache {cache_key}: {e}")
            return None

    async def set_file_content(
        self, owner: str, repo: str, file_path: str, content: str, content_hash: Optional[str] = None,
        binding: Optional[str] = None,
    ):
        """Store file content in cache.

        Args:
            owner: Repository owner
            repo: Repository name
            file_path: Path to file in repository
            content: File content to cache
            content_hash: Optional SHA hash for cache validation
            binding: Repository generation the content was read for (see
                set_overview)
        """
        # Generate cache key from file path hash
        path_hash = hashlib.sha256(file_path.encode()).hexdigest()[:16]
        cache_key = self._get_cache_key(
            owner, repo, f"files/{path_hash}" + _binding_suffix(binding)
        )
        cache_file = self._get_cache_path(cache_key, extension=".txt")

        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cached_data = {
                "path": file_path,
                "content": content,
                "hash": content_hash,
                "cached_at": datetime.now().isoformat(),
            }
            if binding is not None:
                cached_data[CACHE_BINDING_KEY] = binding
            async with self._get_lock(cache_file):
                with open(cache_file, "w", encoding="utf-8") as f:
                    json.dump(cached_data, f, indent=2)
            log.debug(f"Cached file content: {cache_key}")
        except Exception as e:
            log.error(f"Failed to cache file {cache_key}: {e}")

    async def invalidate_repo(self, owner: str, repo: str, strict: bool = False):
        """Invalidate all cache entries for a repository.

        Args:
            owner: Repository owner
            repo: Repository name
            strict: Raise OSError when any entry could not be deleted (used
                before a repository is made public, #128); otherwise log it.

        The scan and deletions run in a worker thread, so a slow cache volume
        does not stall the event loop. A cancelled caller waits for the
        worker before the cancellation propagates (as _rmtree_strict does),
        so a cleanup lock it holds is not released mid-sweep (#132 review).
        """
        worker = asyncio.ensure_future(
            asyncio.to_thread(self._sweep_repo_entries, owner, repo)
        )
        try:
            failures = await asyncio.shield(worker)
        except asyncio.CancelledError:
            while not worker.done():
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    continue
                except BaseException:
                    break
            raise
        if strict and failures:
            raise OSError(f"Could not invalidate {len(failures)} cache entries for {owner}/{repo}")

    def _sweep_repo_entries(self, owner: str, repo: str) -> list:
        """Delete owner/repo's cache entries (blocking; see invalidate_repo).
        Returns the paths that could not be scanned or deleted."""
        failures: list = []
        # Names keep the owner/repo casing they were written with, and GitHub
        # names are case-insensitive, so match case-folded. os.scandir (not
        # glob, which hides a failed directory read) makes an unreadable
        # directory count as a failure (#128).
        stem = f"{owner}_{repo}_".lower()
        # Whole names only: a prefix would also match another repository
        # whose name starts with this one's (org/widget vs org/widget_files_x)
        # (#128 review).
        # A bound entry carries its generation's suffix (_binding_suffix):
        # every generation of the repository is matched.
        files_name = re.compile(
            re.escape(f"{stem}files_") + r"[0-9a-f]{16}(?:_[0-9a-f]{16})?\.txt"
        )
        overview_name = re.compile(re.escape(f"{stem}overview") + r"(?:_[0-9a-f]{16})?\.json")
        search_name = re.compile(re.escape(search_cache_prefix(owner, repo)) + r"[0-9a-f]{64}\.json")
        targets = (
            ("metadata", lambda n: n == f"{stem}metadata.json"),
            ("overview", lambda n: overview_name.fullmatch(n) is not None),
            ("files", lambda n: files_name.fullmatch(n) is not None),
            ("search", lambda n: search_name.fullmatch(n) is not None),
        )
        for kind, matches in targets:
            directory = self.cache_dir / kind
            try:
                with os.scandir(directory) as entries:
                    names = [e.name for e in entries if matches(e.name.lower())]
            except FileNotFoundError:
                continue
            except OSError as e:
                failures.append(directory)
                log.error(f"Failed to scan cache directory {directory}: {e}")
                continue
            for name in names:
                cache_file = directory / name
                try:
                    cache_file.unlink()
                    log.debug(f"Deleted {kind} cache: {name}")
                except FileNotFoundError:
                    pass
                except Exception as e:
                    failures.append(cache_file)
                    log.error(f"Failed to delete cache {cache_file}: {e}")
        return failures

    def get_cache_stats(self) -> Dict[str, Any]:
        """Get cache statistics.

        Returns:
            Dict with cache size, file count, etc.
        """
        stats = {
            "metadata_count": 0,
            "overview_count": 0,
            "files_count": 0,
            "search_count": 0,
            "total_size_kb": 0,
        }

        for cache_type in ["metadata", "overview", "files", "search"]:
            cache_dir = self.cache_dir / cache_type
            if cache_dir.exists():
                files = list(cache_dir.glob("*"))
                count_key = f"{cache_type}_count"
                stats[count_key] = len(files)

                # Calculate total size
                for file in files:
                    try:
                        stats["total_size_kb"] += file.stat().st_size / 1024
                    except Exception:
                        pass

        return stats

    async def cleanup_expired(self, ttl_seconds: Optional[int] = None):
        """Remove expired cache entries.

        Args:
            ttl_seconds: Time-to-live in seconds (uses default if None)
        """
        ttl = ttl_seconds if ttl_seconds is not None else self.default_ttl
        # Directory scans, stats and deletions run in a worker thread, so a
        # slow cache volume never stalls the event loop (#132 review).
        candidates = await asyncio.to_thread(self._expired_candidates, ttl)
        removed_count = 0
        for cache_file in candidates:
            # The final check and the unlink hold the entry's lock, as its
            # writers do: an entry rewritten since the scan is no longer
            # expired and is kept (#132 review).
            async with self._get_lock(cache_file):
                work = asyncio.ensure_future(
                    asyncio.to_thread(self._unlink_if_expired, cache_file, ttl)
                )
                try:
                    removed = await asyncio.shield(work)
                except asyncio.CancelledError:
                    # Hold the lock until the worker is done with the file.
                    while not work.done():
                        try:
                            await asyncio.shield(work)
                        except asyncio.CancelledError:
                            continue
                        except BaseException:
                            break
                    raise
            if removed:
                removed_count += 1
        if removed_count > 0:
            log.info(f"Cleaned up {removed_count} expired cache entries")

    def _expired_candidates(self, ttl: int) -> list:
        """The entries confirmed expired at scan time (blocking; run in a
        worker thread). An unknown age (stat error) is not a candidate."""
        candidates: list = []
        for cache_type in ["metadata", "overview", "files", "search"]:
            cache_dir = self.cache_dir / cache_type
            if not cache_dir.exists():
                continue
            for cache_file in cache_dir.glob("*"):
                if self._expiry_state(cache_file, ttl) is True:
                    candidates.append(cache_file)
        return candidates

    def _unlink_if_expired(self, cache_file: Path, ttl: int) -> bool:
        """Delete ``cache_file`` if it is still confirmed expired (blocking;
        run in a worker thread with the entry's lock held). True if deleted."""
        if self._expiry_state(cache_file, ttl) is not True:
            return False
        try:
            cache_file.unlink()
            log.debug(f"Removed expired cache: {cache_file.name}")
            return True
        except FileNotFoundError:
            return False
        except Exception as e:
            log.error(f"Failed to remove cache {cache_file}: {e}")
            return False

    async def get_search_results(self, cache_key: str) -> Optional[Any]:
        """Retrieve cached search results.

        Args:
            cache_key: Unique cache key for the search

        Returns:
            Cached search response object or None if not found/expired
        """
        cache_file = self.cache_dir / "search" / f"{cache_key}.json"
        try:
            if not cache_file.exists():
                return None
        except OSError as e:
            # An unreadable cache is a miss, not a failed search (#132 review).
            log.warning(f"Search cache {cache_key} unreadable, treating as a miss: {e}")
            return None

        # Check if expired (search results have shorter TTL - 30 minutes)
        if self._is_expired(cache_file, ttl_seconds=1800):
            log.debug(f"Search cache expired: {cache_key}")
            return None

        try:
            async with self._get_lock(cache_file):
                with open(cache_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                log.debug(f"Retrieved search results from cache: {cache_key}")
                return self._deserialize_search_response(data)
        except Exception as e:
            log.error(f"Failed to read search cache {cache_key}: {e}")
            return None

    async def set_search_results(self, cache_key: str, response: Any):
        """Cache search results.

        Args:
            cache_key: Unique cache key for the search
            response: SearchResponse object to cache
        """
        cache_file = self.cache_dir / "search" / f"{cache_key}.json"
        try:
            data = self._serialize_search_response(response)
            async with self._get_lock(cache_file):
                with open(cache_file, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
            log.debug(f"Cached search results: {cache_key}")
        except Exception as e:
            log.error(f"Failed to cache search results {cache_key}: {e}")

    def _serialize_search_response(self, response: Any) -> Dict[str, Any]:
        """Convert SearchResponse to JSON-serializable dict."""
        return {
            "query": response.query,
            "repo_owner": response.repo_owner,
            "repo_name": response.repo_name,
            "results": [
                {
                    "file_path": r.file_path,
                    "line_number": r.line_number,
                    "line_content": r.line_content,
                    "context_before": r.context_before,
                    "context_after": r.context_after,
                    "match_score": r.match_score,
                }
                for r in response.results
            ],
            "total_count": response.total_count,
            "search_method": response.search_method,
            "truncated": response.truncated,
            "capped": response.capped,
            "notes": list(getattr(response, "notes", None) or []),
        }

    def _deserialize_search_response(self, data: Dict[str, Any]) -> Any:
        """Convert JSON dict back to SearchResponse object."""
        from app.repo_search import SearchResponse, SearchResult

        results = [
            SearchResult(
                file_path=r["file_path"],
                line_number=r["line_number"],
                line_content=r["line_content"],
                context_before=r["context_before"],
                context_after=r["context_after"],
                match_score=r.get("match_score", 1.0),
            )
            for r in data["results"]
        ]

        return SearchResponse(
            query=data["query"],
            repo_owner=data["repo_owner"],
            repo_name=data["repo_name"],
            results=results,
            total_count=data["total_count"],
            search_method=data["search_method"],
            truncated=data.get("truncated", False),
            capped=bool(data.get("capped", False)),
            notes=[n for n in data.get("notes") or [] if isinstance(n, str)],
        )
