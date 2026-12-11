"""Thread pool for concurrent LLM request handling.

Provides a fixed-size pool of worker threads to handle multiple LLM API calls
simultaneously without blocking the async event loop.
"""

import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Optional

log = logging.getLogger("llm_pool")


class LLMRequestPool:
    """Thread pool for handling concurrent LLM API requests.

    Uses a fixed-size ThreadPoolExecutor to execute blocking LLM API calls
    in parallel, with queueing when pool is at capacity.
    """

    def __init__(self, pool_size: int = 10):
        """Initialize the thread pool.

        Args:
            pool_size: Maximum number of concurrent LLM requests (default 10)
        """
        self.pool_size = pool_size
        self.executor = ThreadPoolExecutor(
            max_workers=pool_size,
            thread_name_prefix="llm_worker"
        )
        log.info(f"Initialized LLM thread pool with {pool_size} workers")

    async def submit(
        self,
        func: Callable,
        *args,
        **kwargs
    ) -> Any:
        """Submit a blocking function to the thread pool and await result.

        Args:
            func: Blocking function to execute (e.g., synchronous LLM call)
            *args: Positional arguments for func
            **kwargs: Keyword arguments for func

        Returns:
            Result from func execution

        Raises:
            Any exception raised by func
        """
        loop = asyncio.get_event_loop()
        try:
            # Run blocking function in thread pool
            result = await loop.run_in_executor(
                self.executor,
                lambda: func(*args, **kwargs)
            )
            return result
        except Exception as e:
            log.error(f"Error executing task in thread pool: {e}", exc_info=True)
            raise

    def shutdown(self, wait: bool = True):
        """Shutdown the thread pool.

        Args:
            wait: If True, wait for all pending tasks to complete
        """
        log.info("Shutting down LLM thread pool")
        self.executor.shutdown(wait=wait)


# Global singleton instance
_pool: Optional[LLMRequestPool] = None


def initialize_pool(pool_size: int = 10) -> LLMRequestPool:
    """Initialize the global thread pool singleton.

    Args:
        pool_size: Maximum number of concurrent workers

    Returns:
        Initialized LLMRequestPool instance
    """
    global _pool
    if _pool is not None:
        log.warning("LLM pool already initialized, returning existing instance")
        return _pool

    _pool = LLMRequestPool(pool_size=pool_size)
    return _pool


def get_pool() -> LLMRequestPool:
    """Get the global thread pool instance.

    Returns:
        LLMRequestPool instance

    Raises:
        RuntimeError: If pool not initialized
    """
    if _pool is None:
        raise RuntimeError(
            "LLM thread pool not initialized. Call initialize_pool() first."
        )
    return _pool


def shutdown_pool(wait: bool = True):
    """Shutdown the global thread pool.

    Args:
        wait: If True, wait for all pending tasks to complete
    """
    global _pool
    if _pool is not None:
        _pool.shutdown(wait=wait)
        _pool = None
