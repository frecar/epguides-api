"""Redis behaviour that a mock cannot prove, run against a real server."""

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest_asyncio
from redis.asyncio import Redis

from epguides_api.core import cache
from epguides_api.models.schemas import create_show_schema
from epguides_api.services import show_service
from epguides_api.tests.conftest import skip_or_fail_without_redis

_INDEX_KEYS = ("show_index", "runtime_index")


@pytest_asyncio.fixture
async def redis() -> AsyncIterator[Redis]:
    client = await cache.get_redis()
    try:
        await client.ping()
    except cache.RedisError as exc:
        skip_or_fail_without_redis(str(exc))
    yield client


async def test_lock_release_deletes_only_the_owners_lock(redis):
    key = f"lock:{uuid4().hex}"
    try:
        await redis.set(key, "current-owner", ex=30)

        await cache.release_cache_lock(key, "previous-owner")
        assert await redis.get(key) == "current-owner"

        await cache.release_cache_lock(key, "current-owner")
        assert not await redis.exists(key)
    finally:
        await redis.delete(key)


async def _delete_scanned_keys(redis: Redis) -> None:
    keys = [key for prefix in cache._SCAN_PREFIXES async for key in redis.scan_iter(f"{prefix}:*")]
    await redis.delete(cache._CACHE_AGE_LOCK_KEY, *keys)


async def test_cache_age_scan_reads_server_ttls_once_per_lock_interval(redis):
    await _delete_scanned_keys(redis)
    try:
        await redis.set("show:older", "{}", ex=cache.TTL_7_DAYS - 7200)
        await redis.set("show:newer", "{}", ex=cache.TTL_7_DAYS - 60)
        await redis.set("episodes:persistent", "[]")

        with (
            patch.object(cache.settings, "REDIS_RESTRICTED_DIAGNOSTICS", False),
            patch.object(cache, "update_cache_age_gauge") as update_gauge,
        ):
            await cache.refresh_cache_age_gauges()
            await cache.refresh_cache_age_gauges()

        update_gauge.assert_called_once()
        ages = update_gauge.call_args.args[0]
        assert ages.keys() == {"show"}
        assert 7200 <= ages["show"] <= 7230
        assert 0 < await redis.ttl(cache._CACHE_AGE_LOCK_KEY) <= cache._CACHE_AGE_LOCK_TTL
    finally:
        await _delete_scanned_keys(redis)


async def test_show_index_build_writes_expiring_hashes_that_lookups_read(redis):
    shows = [
        create_show_schema(epguides_key="Timed", title="Timed", run_time_min=42),
        create_show_schema(epguides_key="Untimed", title="Untimed"),
    ]
    await redis.delete(*_INDEX_KEYS)
    try:
        with patch.object(show_service, "get_all_shows", new=AsyncMock(return_value=shows)) as get_all_shows:
            await show_service._build_show_index()
            get_all_shows.reset_mock()
            found = await show_service._get_show_by_key("untimed")

        assert found == shows[1]
        get_all_shows.assert_not_awaited()
        assert set(await redis.hkeys("show_index")) == {"timed", "untimed"}
        assert await redis.hgetall("runtime_index") == {"timed": "42"}
        for key in _INDEX_KEYS:
            assert 0 < await redis.ttl(key) <= cache.TTL_30_DAYS
    finally:
        await redis.delete(*_INDEX_KEYS)
