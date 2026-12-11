import asyncio

import pytest

from app.repo_cache import RepoCacheManager


@pytest.fixture
def cache(tmp_path) -> RepoCacheManager:
    return RepoCacheManager(cache_dir=str(tmp_path / "cache"))


@pytest.mark.asyncio
async def test_metadata_roundtrip(cache):
    await cache.set_metadata("owner", "repo", {"stars": 5})
    assert await cache.get_metadata("owner", "repo") == {"stars": 5}


@pytest.mark.asyncio
async def test_file_content_stored_in_files_namespace(cache):
    await cache.set_file_content("owner", "repo", "src/main.py", "print('hi')")

    files_dir = cache.cache_dir / "files"
    entries = list(files_dir.glob("owner_repo_files_*.txt"))
    assert len(entries) == 1

    # No stray hash-named directories outside the known namespaces
    known = {"metadata", "files", "search", "repos"}
    subdirs = {p.name for p in cache.cache_dir.iterdir() if p.is_dir()}
    assert subdirs <= known

    assert await cache.get_file_content("owner", "repo", "src/main.py") == "print('hi')"


@pytest.mark.asyncio
async def test_invalidate_repo_removes_file_entries(cache):
    await cache.set_metadata("owner", "repo", {"stars": 5})
    await cache.set_file_content("owner", "repo", "src/main.py", "print('hi')")

    await cache.invalidate_repo("owner", "repo")

    assert await cache.get_metadata("owner", "repo") is None
    assert await cache.get_file_content("owner", "repo", "src/main.py") is None
    assert list((cache.cache_dir / "files").glob("owner_repo_files_*.txt")) == []


@pytest.mark.asyncio
async def test_cleanup_expired_removes_file_entries(cache):
    await cache.set_file_content("owner", "repo", "src/main.py", "print('hi')")

    await cache.cleanup_expired(ttl_seconds=-1)

    assert list((cache.cache_dir / "files").glob("*")) == []


@pytest.mark.asyncio
async def test_locks_are_shared_per_resource(cache):
    path_a = cache._get_cache_path(cache._get_cache_key("owner", "repo", "metadata"))
    path_b = cache._get_cache_path(cache._get_cache_key("other", "repo", "metadata"))

    assert cache._get_lock(path_a) is cache._get_lock(path_a)
    assert cache._get_lock(path_a) is not cache._get_lock(path_b)


@pytest.mark.asyncio
async def test_concurrent_writes_are_serialized(cache):
    lock = cache._get_lock(
        cache._get_cache_path(cache._get_cache_key("owner", "repo", "metadata"))
    )

    async with lock:
        write_task = asyncio.create_task(
            cache.set_metadata("owner", "repo", {"stars": 1})
        )
        await asyncio.sleep(0.05)
        assert not write_task.done()

    await write_task
    assert await cache.get_metadata("owner", "repo") == {"stars": 1}
