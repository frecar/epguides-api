"""
Unit tests for cache module.

Tests Redis cache operations, decorators, and helpers.
"""

import asyncio
import dataclasses
import datetime
import enum
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError

from epguides_api.core import cache
from epguides_api.tests.conftest import skip_or_fail_without_redis


@pytest.fixture(autouse=True)
def isolate_upstream_freshness(monkeypatch):
    monkeypatch.setattr(cache, "_upstream_last_success", {})


@pytest.mark.asyncio
async def test_get_redis_returns_client():
    """Test get_redis returns a Redis client."""
    result = await cache.get_redis()
    assert result is not None


@pytest.mark.asyncio
async def test_close_redis_pool():
    """Test close_redis_pool closes connections."""
    mock_client = AsyncMock()
    mock_pool = AsyncMock()

    with patch.object(cache, "_redis_client", mock_client), patch.object(cache, "_redis_pool", mock_pool):
        await cache.close_redis_pool()
        mock_client.aclose.assert_called_once()
        mock_pool.disconnect.assert_called_once()


@pytest.mark.asyncio
async def test_cache_get_returns_value():
    """Test cache_get returns cached value."""
    mock_redis = AsyncMock()
    mock_redis.get.return_value = "cached_value"

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.cache_get("test_key")
        assert result == "cached_value"
        mock_redis.get.assert_called_once_with("test_key")


@pytest.mark.asyncio
async def test_cache_get_returns_none_on_miss():
    """Test cache_get returns None on cache miss."""
    mock_redis = AsyncMock()
    mock_redis.get.return_value = None

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.cache_get("missing_key")
        assert result is None


@pytest.mark.asyncio
async def test_cache_get_handles_error():
    """Test cache_get returns None on Redis error."""
    mock_redis = AsyncMock()
    mock_redis.get.side_effect = RedisConnectionError("Redis error")

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.cache_get("test_key")
        assert result is None


@pytest.mark.asyncio
async def test_cache_set_stores_value():
    """Test cache_set stores value with TTL."""
    mock_redis = AsyncMock()

    with patch.object(cache, "get_redis", return_value=mock_redis):
        await cache.cache_set("test_key", "test_value", 3600)
        mock_redis.set.assert_called_once_with("test_key", "test_value", ex=3600)
        _, args, kwargs = mock_redis.set.mock_calls[0]
        assert args == ("test_key", "test_value")
        assert kwargs == {"ex": 3600}


@pytest.mark.asyncio
async def test_cache_set_handles_error():
    """Test cache_set handles Redis error silently."""
    mock_redis = AsyncMock()
    mock_redis.set.side_effect = RedisConnectionError("Redis error")

    with patch.object(cache, "get_redis", return_value=mock_redis):
        await cache.cache_set("test_key", "test_value", 3600)


@pytest.mark.asyncio
async def test_cache_delete_removes_keys():
    """Test cache_delete removes keys."""
    mock_redis = AsyncMock()

    with patch.object(cache, "get_redis", return_value=mock_redis):
        await cache.cache_delete("key1", "key2")
        mock_redis.delete.assert_called_once_with("key1", "key2")


@pytest.mark.asyncio
async def test_cache_delete_handles_error():
    """Test cache_delete handles Redis error silently."""
    mock_redis = AsyncMock()
    mock_redis.delete.side_effect = RedisConnectionError("Redis error")

    with patch.object(cache, "get_redis", return_value=mock_redis):
        await cache.cache_delete("key1")


@pytest.mark.asyncio
async def test_cache_hget_returns_value():
    """Test cache_hget returns hash field value."""
    mock_redis = AsyncMock()
    mock_redis.hget.return_value = "hash_value"

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.cache_hget("hash_key", "field")
        assert result == "hash_value"


@pytest.mark.asyncio
async def test_cache_hget_handles_error():
    """Test cache_hget returns None on error."""
    mock_redis = AsyncMock()
    mock_redis.hget.side_effect = RedisConnectionError("Redis error")

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.cache_hget("hash_key", "field")
        assert result is None


@pytest.mark.asyncio
async def test_cache_exists_returns_true():
    """Test cache_exists returns True when key exists."""
    mock_redis = AsyncMock()
    mock_redis.exists.return_value = 1

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.cache_exists("test_key")
        assert result is True


@pytest.mark.asyncio
async def test_cache_exists_returns_false():
    """Test cache_exists returns False when key doesn't exist."""
    mock_redis = AsyncMock()
    mock_redis.exists.return_value = 0

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.cache_exists("missing_key")
        assert result is False


@pytest.mark.asyncio
async def test_cache_exists_handles_error():
    """Test cache_exists returns False on error."""
    mock_redis = AsyncMock()
    mock_redis.exists.side_effect = RedisConnectionError("Redis error")

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.cache_exists("test_key")
        assert result is False


@pytest.mark.asyncio
async def test_invalidate_cache_deletes_key():
    """Test invalidate_cache deletes the specified key."""
    mock_redis = AsyncMock()
    mock_redis.delete.return_value = 1

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.invalidate_cache("episodes", "breakingbad")
        assert result is True
        mock_redis.delete.assert_called_once_with("episodes:breakingbad")


@pytest.mark.asyncio
async def test_invalidate_cache_returns_false_when_not_found():
    """Test invalidate_cache returns False when key doesn't exist."""
    mock_redis = AsyncMock()
    mock_redis.delete.return_value = 0

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.invalidate_cache("episodes", "nonexistent")
        assert result is False


@pytest.mark.asyncio
async def test_invalidate_cache_handles_error():
    """Test invalidate_cache returns False on error."""
    mock_redis = AsyncMock()
    mock_redis.delete.side_effect = RedisConnectionError("Redis error")

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.invalidate_cache("episodes", "test")
        assert result is False


@pytest.mark.asyncio
async def test_extend_cache_ttl_extends():
    """Test extend_cache_ttl extends TTL."""
    mock_redis = AsyncMock()
    mock_redis.expire.return_value = True

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.extend_cache_ttl("episodes", "breakingbad", 31536000)
        assert result is True
        mock_redis.expire.assert_called_once_with("episodes:breakingbad", 31536000)


@pytest.mark.asyncio
async def test_extend_cache_ttl_handles_error():
    """Test extend_cache_ttl returns False on error."""
    mock_redis = AsyncMock()
    mock_redis.expire.side_effect = RedisConnectionError("Redis error")

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.extend_cache_ttl("episodes", "test", 3600)
        assert result is False


@pytest.mark.asyncio
async def test_cache_decorator_returns_cached():
    """Test @cache decorator returns cached data."""

    @cache.cache(ttl_seconds=3600, key_prefix="test")
    async def get_data(key: str) -> dict:
        return {"result": "fresh"}

    with patch.object(cache, "cache_get", return_value='{"result": "cached"}'):
        with patch.object(cache, "cache_set") as mock_set:
            result = await get_data("mykey")
            assert result == {"result": "cached"}
            mock_set.assert_not_called()


@pytest.mark.asyncio
async def test_cache_decorator_fetches_on_miss():
    """Test @cache decorator fetches fresh data on cache miss."""

    @cache.cache(ttl_seconds=3600, key_prefix="test")
    async def get_data(key: str) -> dict:
        return {"result": "fresh"}

    with patch.object(cache, "cache_get", return_value=None), patch.object(cache, "cache_set") as mock_set:
        result = await get_data("mykey")
        assert result == {"result": "fresh"}
        mock_set.assert_called_once()


@pytest.mark.asyncio
async def test_cache_decorator_handles_corrupted_json():
    """Test @cache decorator handles corrupted cached JSON."""

    @cache.cache(ttl_seconds=3600, key_prefix="test")
    async def get_data(key: str) -> dict:
        return {"result": "fresh"}

    with patch.object(cache, "cache_get", return_value="not valid json"):
        with patch.object(cache, "cache_set") as mock_set:
            result = await get_data("mykey")
            assert result == {"result": "fresh"}
            mock_set.assert_called_once()


@pytest.mark.asyncio
async def test_cached_decorator_returns_cached_model():
    """Test @cached decorator returns cached Pydantic model."""
    from epguides_api.models.schemas import ShowSchema, create_show_schema

    @cache.cached("show:{show_id}", ttl=3600, model=ShowSchema)
    async def get_show(show_id: str) -> ShowSchema:
        return create_show_schema(epguides_key="test", title="Test Show")

    cached_json = '{"epguides_key": "cached", "title": "Cached Show"}'
    with patch.object(cache, "cache_get", return_value=cached_json):
        result = await get_show("test")
        assert result.epguides_key == "cached"
        assert result.title == "Cached Show"


@pytest.mark.asyncio
async def test_cached_decorator_fetches_on_miss():
    """Test @cached decorator fetches fresh data on cache miss."""
    from epguides_api.models.schemas import ShowSchema, create_show_schema

    @cache.cached("show:{show_id}", ttl=3600, model=ShowSchema)
    async def get_show(show_id: str) -> ShowSchema:
        return create_show_schema(epguides_key="fresh", title="Fresh Show")

    with patch.object(cache, "cache_get", return_value=None), patch.object(cache, "cache_set") as mock_set:
        result = await get_show("test")
        assert result.epguides_key == "fresh"
        mock_set.assert_called_once()


@pytest.mark.asyncio
async def test_cached_decorator_handles_list():
    """Test @cached decorator handles list of Pydantic models."""
    from datetime import date

    from epguides_api.models.schemas import EpisodeSchema

    @cache.cached("episodes:{show_id}", ttl=3600, model=EpisodeSchema, is_list=True)
    async def get_episodes(show_id: str) -> list[EpisodeSchema]:
        return [EpisodeSchema(season=1, number=1, title="Pilot", release_date=date(2020, 1, 1), is_released=True)]

    cached_json = '[{"season": 1, "number": 2, "title": "Cached", "release_date": "2020-01-02", "is_released": true}]'
    with patch.object(cache, "cache_get", return_value=cached_json):
        result = await get_episodes("test")
        assert len(result) == 1
        assert result[0].title == "Cached"


@pytest.mark.asyncio
async def test_cached_decorator_handles_corrupted_json():
    """Test @cached decorator handles corrupted JSON gracefully."""
    from epguides_api.models.schemas import ShowSchema, create_show_schema

    @cache.cached("show:{show_id}", ttl=3600, model=ShowSchema)
    async def get_show(show_id: str) -> ShowSchema:
        return create_show_schema(epguides_key="fresh", title="Fresh Show")

    with patch.object(cache, "cache_get", return_value="invalid json {{"), patch.object(cache, "cache_set"):
        result = await get_show("test")
        assert result.epguides_key == "fresh"


@pytest.mark.asyncio
async def test_cached_decorator_handles_validation_error():
    """Test @cached decorator handles Pydantic validation errors."""
    from epguides_api.models.schemas import ShowSchema, create_show_schema

    @cache.cached("show:{show_id}", ttl=3600, model=ShowSchema)
    async def get_show(show_id: str) -> ShowSchema:
        return create_show_schema(epguides_key="fresh", title="Fresh Show")

    with patch.object(cache, "cache_get", return_value='{"wrong_field": "value"}'):
        with patch.object(cache, "cache_set"):
            result = await get_show("test")
            assert result.epguides_key == "fresh"


@pytest.mark.asyncio
async def test_cached_decorator_with_ttl_override():
    """Test @cached decorator with dynamic TTL override."""
    from datetime import date

    from epguides_api.models.schemas import ShowSchema, create_show_schema

    def ttl_override(show: ShowSchema) -> int | None:
        if show.end_date:
            return 31536000
        return None

    @cache.cached("show:{show_id}", ttl=3600, model=ShowSchema, ttl_if=ttl_override)
    async def get_show(show_id: str) -> ShowSchema:
        return create_show_schema(epguides_key="finished", title="Finished Show", end_date=date(2020, 1, 1))

    with patch.object(cache, "cache_get", return_value=None), patch.object(cache, "cache_set") as mock_set:
        await get_show("test")
        call_args = mock_set.call_args
        assert call_args[0][2] == 31536000


@pytest.mark.asyncio
async def test_cached_decorator_without_model():
    """Test @cached decorator without Pydantic model (raw dict)."""

    @cache.cached("data:{key}", ttl=3600)
    async def get_data(key: str) -> dict:
        return {"raw": "data"}

    with patch.object(cache, "cache_get", return_value=None), patch.object(cache, "cache_set") as mock_set:
        result = await get_data("test")
        assert result == {"raw": "data"}
        mock_set.assert_called_once()


@pytest.mark.asyncio
async def test_get_cache_stats_returns_stats():
    """Test get_cache_stats returns cache statistics."""
    mock_redis = AsyncMock()
    mock_redis.keys.return_value = [
        "show:test1",
        "show:test2",
        "episodes:test1",
        "seasons:test1",
        "shows:all:raw",
        "show_index",
    ]
    mock_redis.ttl.return_value = 86400
    mock_redis.info.return_value = {"used_memory_human": "10M", "used_memory_peak_human": "15M"}

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.get_cache_stats()

        assert result["status"] == "connected"
        assert result["total_keys"] == 6
        assert result["cached_items"]["shows"] == 2
        assert result["cached_items"]["episodes"] == 1
        assert result["cached_items"]["seasons"] == 1
        assert result["master_caches"]["show_list"] is True
        assert result["master_caches"]["show_index"] is True


@pytest.mark.asyncio
async def test_get_cache_stats_handles_error():
    """Test get_cache_stats returns error status on failure."""
    with patch.object(cache, "get_redis", side_effect=RedisConnectionError("Connection failed")):
        result = await cache.get_cache_stats()
        assert result["status"] == "error"
        assert "error" in result


@pytest.mark.asyncio
async def test_cache_decorator_handles_redis_error():
    """Test @cache decorator handles Redis errors gracefully."""

    @cache.cache(ttl_seconds=3600, key_prefix="test")
    async def get_data(key: str) -> dict:
        return {"result": "fresh"}

    with patch.object(cache, "get_redis", side_effect=RedisConnectionError("Redis connection error")):
        result = await get_data("mykey")
        assert result == {"result": "fresh"}


@pytest.mark.asyncio
async def test_cache_decorator_propagates_source_failure_once():
    failure = RuntimeError("upstream programming error")
    fetch = AsyncMock(side_effect=failure)
    cached_fetch = cache.cache(ttl_seconds=3600, key_prefix="test")(fetch)

    with patch.object(cache, "cache_get", return_value=None), pytest.raises(RuntimeError, match=str(failure)):
        await cached_fetch("mykey")

    fetch.assert_awaited_once_with("mykey")


@pytest.mark.asyncio
async def test_cache_decorator_keeps_result_when_result_cannot_be_encoded():
    result = object()
    fetch = AsyncMock(return_value=result)
    cached_fetch = cache.cache(ttl_seconds=3600, key_prefix="test")(fetch)

    with patch.object(cache, "cache_get", return_value=None), patch.object(cache, "cache_set") as store:
        assert await cached_fetch("mykey") is result

    fetch.assert_awaited_once_with("mykey")
    store.assert_not_called()


def _agen(*items):
    """Build a one-shot async generator that yields each item."""

    async def _gen():
        for item in items:
            yield item

    return _gen()


class TestClassifyTtl:
    """_classify_ttl infers the original TTL class from remaining seconds."""

    def test_above_30_days_returns_1_year(self) -> None:
        assert cache._classify_ttl(cache.TTL_30_DAYS + 1) == cache.TTL_1_YEAR

    def test_exactly_1_year_returns_1_year(self) -> None:
        assert cache._classify_ttl(cache.TTL_1_YEAR) == cache.TTL_1_YEAR

    def test_between_7_and_30_days_returns_30_days(self) -> None:
        assert cache._classify_ttl(cache.TTL_7_DAYS + 1) == cache.TTL_30_DAYS

    def test_at_30_days_returns_30_days(self) -> None:
        assert cache._classify_ttl(cache.TTL_30_DAYS) == cache.TTL_30_DAYS

    def test_7_days_or_less_returns_7_days(self) -> None:
        assert cache._classify_ttl(cache.TTL_7_DAYS) == cache.TTL_7_DAYS
        assert cache._classify_ttl(1) == cache.TTL_7_DAYS


@pytest.mark.asyncio
async def test_refresh_cache_age_gauges_lock_not_acquired():
    """When the NX lock is already held, the function returns without scanning."""
    mock_redis = AsyncMock()
    mock_redis.set.return_value = None
    with patch.object(cache, "get_redis", return_value=mock_redis):
        await cache.refresh_cache_age_gauges()
    mock_redis.scan_iter.assert_not_called()


@pytest.mark.asyncio
async def test_refresh_cache_age_gauges_updates_gauge():
    """Lock acquired and one key found → gauge set to correct age."""
    mock_redis = AsyncMock()
    mock_redis.set.return_value = True

    remaining = cache.TTL_7_DAYS - 86400 * 3
    expected_age = cache.TTL_7_DAYS - remaining

    def _scan_iter(pattern):
        if "show:*" == pattern:
            return _agen("show:breaking-bad")
        return _agen()

    mock_redis.scan_iter = MagicMock(side_effect=_scan_iter)
    mock_pipe = MagicMock()
    mock_pipe.execute = AsyncMock(return_value=[remaining])
    mock_redis.pipeline = MagicMock(return_value=mock_pipe)

    with (
        patch.object(cache, "get_redis", return_value=mock_redis),
        patch.object(cache, "update_cache_age_gauge") as mock_update,
    ):
        await cache.refresh_cache_age_gauges()
        mock_update.assert_called_once_with({"show": float(expected_age)})


@pytest.mark.asyncio
async def test_refresh_cache_age_gauges_skips_expired_keys():
    """Keys with remaining TTL <= 0 are skipped (expired mid-scan or no TTL)."""
    mock_redis = AsyncMock()
    mock_redis.set.return_value = True

    def _scan_iter(pattern):
        if "show:*" == pattern:
            return _agen("show:x", "show:y")
        return _agen()

    mock_redis.scan_iter = MagicMock(side_effect=_scan_iter)
    mock_pipe = MagicMock()
    mock_pipe.execute = AsyncMock(return_value=[0, -1])
    mock_redis.pipeline = MagicMock(return_value=mock_pipe)

    with (
        patch.object(cache, "get_redis", return_value=mock_redis),
        patch.object(cache, "update_cache_age_gauge") as mock_update,
    ):
        await cache.refresh_cache_age_gauges()
        mock_update.assert_called_once_with({})


@pytest.mark.asyncio
async def test_refresh_cache_age_gauges_no_keys_for_prefix():
    """Prefixes with no matching keys are silently skipped."""
    mock_redis = AsyncMock()
    mock_redis.set.return_value = True
    mock_redis.scan_iter = MagicMock(side_effect=lambda _pattern: _agen())

    with (
        patch.object(cache, "get_redis", return_value=mock_redis),
        patch.object(cache, "update_cache_age_gauge") as mock_update,
    ):
        await cache.refresh_cache_age_gauges()
        mock_update.assert_called_once_with({})


@pytest.mark.asyncio
async def test_refresh_cache_age_gauges_oldest_entry_selected():
    """When multiple keys exist, the one with the smallest remaining TTL is used."""
    mock_redis = AsyncMock()
    mock_redis.set.return_value = True

    def _scan_iter(pattern):
        if "episodes:*" == pattern:
            return _agen("episodes:a", "episodes:b")
        return _agen()

    mock_redis.scan_iter = MagicMock(side_effect=_scan_iter)
    mock_pipe = MagicMock()
    mock_pipe.execute = AsyncMock(return_value=[86400, 86400 * 5])
    mock_redis.pipeline = MagicMock(return_value=mock_pipe)

    with (
        patch.object(cache, "get_redis", return_value=mock_redis),
        patch.object(cache, "update_cache_age_gauge") as mock_update,
    ):
        await cache.refresh_cache_age_gauges()
        expected = float(cache.TTL_7_DAYS - 86400)
        mock_update.assert_called_once_with({"episodes": expected})


@pytest.mark.asyncio
async def test_refresh_cache_age_gauges_exception_logs_warning(caplog):
    """Redis errors are caught and logged as warnings."""
    import logging

    with patch.object(cache, "get_redis", side_effect=RedisConnectionError("redis down")):
        with caplog.at_level(logging.WARNING, logger="epguides_api.core.cache"):
            await cache.refresh_cache_age_gauges()
    assert "Failed to refresh cache age gauges" in caplog.text


@pytest.mark.asyncio
async def test_mark_upstream_success_writes_timestamp():
    """mark_upstream_success writes the current time to the per-source key."""
    mock_redis = AsyncMock()

    with patch.object(cache, "get_redis", return_value=mock_redis):
        await cache.mark_upstream_success("epguides")

    mock_redis.eval.assert_awaited_once()
    _, key_count, key, value, _ttl = mock_redis.eval.call_args.args
    assert key_count == 1
    assert key == "health:upstream_last_success:epguides"
    assert float(value) > 0


@pytest.mark.asyncio
async def test_mark_upstream_success_swallows_redis_error(caplog):
    """A Redis write failure must not propagate out of mark_upstream_success."""
    import logging

    with patch.object(cache, "get_redis", side_effect=RedisConnectionError("redis down")):
        with caplog.at_level(logging.WARNING, logger="epguides_api.core.cache"):
            await cache.mark_upstream_success("epguides")
            assert await cache.get_upstream_last_success("epguides") is not None
            assert await cache.get_upstream_last_success("tvmaze") is None
    assert "Failed to record upstream success" in caplog.text


@pytest.mark.asyncio
async def test_get_upstream_last_success_returns_float():
    """A stored timestamp is parsed back to a float."""
    mock_redis = AsyncMock()
    mock_redis.get.return_value = "1700000000.5"

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.get_upstream_last_success("epguides")

    assert result == 1700000000.5
    mock_redis.get.assert_called_once_with("health:upstream_last_success:epguides")


@pytest.mark.asyncio
async def test_get_upstream_last_success_absent_returns_none():
    """An absent key (no fetch recorded yet) returns None."""
    mock_redis = AsyncMock()
    mock_redis.get.return_value = None

    with patch.object(cache, "get_redis", return_value=mock_redis):
        result = await cache.get_upstream_last_success("epguides")

    assert result is None


@pytest.mark.asyncio
@pytest.mark.parametrize("stored", ["not-a-number", "nan", "inf", "-inf", "-1", "0", "9999999999"])
async def test_get_upstream_last_success_malformed_returns_none(stored, caplog):
    """A corrupted (non-numeric) stored value is treated as absent, not raised."""
    import logging

    mock_redis = AsyncMock()
    mock_redis.get.return_value = stored

    with patch.object(cache, "get_redis", return_value=mock_redis):
        with caplog.at_level(logging.WARNING, logger="epguides_api.core.cache"):
            result = await cache.get_upstream_last_success("epguides")

    assert result is None
    assert "Malformed upstream-success timestamp" in caplog.text


@pytest.mark.asyncio
async def test_get_upstream_last_success_redis_error_returns_none(caplog):
    """A Redis read error returns None and logs a warning."""
    import logging

    with patch.object(cache, "get_redis", side_effect=RedisConnectionError("redis down")):
        with caplog.at_level(logging.WARNING, logger="epguides_api.core.cache"):
            result = await cache.get_upstream_last_success("epguides")

    assert result is None
    assert "Failed to read upstream success" in caplog.text


@pytest.mark.asyncio
async def test_out_of_order_shared_read_keeps_newer_local_timestamp(monkeypatch):
    redis = AsyncMock()
    older_read_started = asyncio.Event()
    finish_older_read = asyncio.Event()
    recent = time.time() - 10

    async def older_read(key):
        older_read_started.set()
        await finish_older_read.wait()
        return str(recent - 30)

    redis.get.side_effect = older_read
    monkeypatch.setattr(cache, "get_redis", AsyncMock(return_value=redis))
    delayed = asyncio.create_task(cache.get_upstream_last_success("epguides"))
    async with asyncio.timeout(5):
        await older_read_started.wait()
        redis.get.side_effect = None
        redis.get.return_value = str(recent)
        assert await cache.get_upstream_last_success("epguides") == recent
        finish_older_read.set()
        assert await delayed == recent

    redis.get.return_value = None
    assert await cache.get_upstream_last_success("epguides") == recent
    redis.get.side_effect = RedisConnectionError("redis down")
    assert await cache.get_upstream_last_success("epguides") == recent


@pytest.mark.asyncio
async def test_shared_success_write_does_not_replace_a_newer_redis_timestamp():
    redis = await cache.get_redis()
    try:
        await redis.ping()
    except RedisError:
        skip_or_fail_without_redis("Redis is unavailable")

    source = str(uuid4())
    key = cache._UPSTREAM_LAST_SUCCESS_KEY.format(source=source)
    now = time.time()
    try:
        await redis.set(key, str(now - 15), ex=30)
        with patch.object(cache, "time") as clock:
            clock.time.return_value = now - 30
            await cache.mark_upstream_success(source)
        assert float(await redis.get(key)) == now - 15

        await redis.set(key, str(now + 3600), ex=30)
        await cache.mark_upstream_success(source)
        assert now <= float(await redis.get(key)) <= time.time()
    finally:
        await redis.delete(key)


@pytest.mark.asyncio
async def test_probe_redis_round_trip_ok():
    """A successful set/get read-back returns (True, latency)."""
    mock_redis = AsyncMock()

    written: dict[str, str] = {}

    async def _set(key, value, ex=None):
        written[key] = value

    async def _get(key):
        return written.get(key)

    mock_redis.set.side_effect = _set
    mock_redis.get.side_effect = _get

    with patch.object(cache, "get_redis", return_value=mock_redis):
        ok, round_trip_ms = await cache.probe_redis_round_trip()

    assert ok is True
    assert round_trip_ms is not None
    assert round_trip_ms >= 0


@pytest.mark.asyncio
async def test_probe_redis_round_trip_value_mismatch():
    """If the read-back value does not match what was written, the probe fails."""
    mock_redis = AsyncMock()
    mock_redis.get.return_value = "stale-or-evicted-value"

    with patch.object(cache, "get_redis", return_value=mock_redis):
        ok, round_trip_ms = await cache.probe_redis_round_trip()

    assert ok is False
    assert round_trip_ms is None


@pytest.mark.asyncio
async def test_probe_redis_round_trip_error_returns_false(caplog):
    """A Redis connection error returns (False, None) and logs a warning."""
    import logging

    with patch.object(cache, "get_redis", side_effect=RedisConnectionError("connection refused")):
        with caplog.at_level(logging.WARNING, logger="epguides_api.core.cache"):
            ok, round_trip_ms = await cache.probe_redis_round_trip()

    assert ok is False
    assert round_trip_ms is None
    assert "Redis readiness round-trip failed" in caplog.text


@pytest.mark.asyncio
async def test_probe_redis_round_trip_timeout_returns_false():
    """A round-trip exceeding the configured timeout returns (False, None)."""
    import asyncio

    mock_redis = AsyncMock()

    async def _slow_set(*args, **kwargs):
        await asyncio.sleep(5)

    mock_redis.set.side_effect = _slow_set

    with (
        patch.object(cache, "get_redis", return_value=mock_redis),
        patch.object(cache.settings, "READINESS_REDIS_TIMEOUT_SECONDS", 0.01),
    ):
        ok, round_trip_ms = await cache.probe_redis_round_trip()

    assert ok is False
    assert round_trip_ms is None


@pytest.mark.asyncio
async def test_redis_pool_fails_fast_instead_of_retrying_an_unreachable_cache():
    with (
        patch.object(cache, "_redis_client", None),
        patch.object(cache, "_redis_pool", None),
        patch.object(cache, "ConnectionPool") as pool_class,
        patch.object(cache, "Redis"),
    ):
        await cache.get_redis()
    options = pool_class.call_args.kwargs
    assert options["socket_connect_timeout"] == cache.settings.REDIS_CONNECT_TIMEOUT_SECONDS == 0.5
    assert options["socket_timeout"] == cache.settings.REDIS_SOCKET_TIMEOUT_SECONDS == 1.0
    assert options["retry_on_timeout"] is False


@pytest.mark.parametrize("name", ["REDIS_CONNECT_TIMEOUT_SECONDS", "REDIS_SOCKET_TIMEOUT_SECONDS"])
def test_redis_timeouts_must_be_positive(name: str, monkeypatch: pytest.MonkeyPatch):
    from pydantic import ValidationError

    from epguides_api.core.config import Settings

    monkeypatch.setenv(name, "0")
    with pytest.raises(ValidationError, match=name):
        Settings()


class _Season(enum.Enum):
    FIRST = 1


@dataclasses.dataclass
class _Entry:
    title: str
    number: int


def test_cache_values_round_trip_through_json():
    value = [{"title": "Ünïcode — title", "number": 7, "air_date": None, "tags": ["a", "b"], "ratio": 0.5}]

    encoded = cache.encode_cache_value(value)

    assert cache.decode_cache_value(encoded) == value
    assert cache.decode_cache_value(encoded.encode()) == value
    assert "Ünïcode" in encoded
    assert " " not in encoded.replace("Ünïcode — title", "")


def test_cache_values_encode_the_types_orjson_used_to_handle():
    identifier = uuid4()
    moment = datetime.datetime(2026, 12, 11, 20, 30, tzinfo=datetime.UTC)

    decoded = cache.decode_cache_value(
        cache.encode_cache_value(
            {"id": identifier, "at": moment, "on": moment.date(), "season": _Season.FIRST, "entry": _Entry("x", 2)}
        )
    )

    assert decoded == {
        "id": str(identifier),
        "at": moment.isoformat(),
        "on": moment.date().isoformat(),
        "season": 1,
        "entry": {"title": "x", "number": 2},
    }


def test_unserializable_cache_value_names_the_offending_type():
    with pytest.raises(cache.UnserializableCacheValue, match="cache value of type object is not JSON serializable"):
        cache.encode_cache_value({"handle": object()})


def test_corrupted_cache_value_raises_json_decode_error():
    with pytest.raises(json.JSONDecodeError):
        cache.decode_cache_value("{not json")


@pytest.mark.asyncio
async def test_cache_decorator_serves_the_value_it_stored():
    stored: dict[str, str] = {}

    async def fake_get(key):
        return stored.get(key)

    async def fake_set(key, value, ttl):
        stored[key] = value

    calls = []

    @cache.cache(ttl_seconds=60, key_prefix="roundtrip")
    async def fetch(key):
        calls.append(key)
        return {"key": key, "episodes": [1, 2, 3]}

    with patch.object(cache, "cache_get", fake_get), patch.object(cache, "cache_set", fake_set):
        first = await fetch("abc")
        second = await fetch("abc")

    assert first == second == {"key": "abc", "episodes": [1, 2, 3]}
    assert calls == ["abc"]
    assert list(stored) == ["roundtrip:abc"]


@pytest.mark.asyncio
async def test_restricted_diagnostics_use_only_known_keys():
    redis = AsyncMock()
    redis.ttl.side_effect = [42, -2]
    redis.zrange.return_value = []
    with (
        patch.object(cache.settings, "REDIS_RESTRICTED_DIAGNOSTICS", True),
        patch.object(cache, "get_redis", return_value=redis),
    ):
        result = await cache.get_cache_stats()
        await cache.refresh_cache_age_gauges()
    assert result["status"] == "connected"
    assert result["diagnostics"] == "restricted"
    assert result["total_keys"] is None
    assert all(value is None for value in result["cached_items"].values())
    assert result["memory"] == {"used": None, "peak": None}
    assert result["master_caches"] == {"show_list": True, "show_index": False}
    assert result["ttl_seconds"] == {"shows_list": 42}
    redis.ping.assert_awaited_once()
    redis.keys.assert_not_called()
    redis.info.assert_not_called()
    redis.scan_iter.assert_not_called()
    redis.set.assert_not_called()


@pytest.mark.asyncio
async def test_restricted_cache_operations_maintain_age_index():
    redis = AsyncMock()
    redis.eval.side_effect = [1, "cached-val", 1, 1, 1]
    with (
        patch.object(cache.settings, "REDIS_RESTRICTED_DIAGNOSTICS", True),
        patch.object(cache, "get_redis", return_value=redis),
    ):
        await cache.cache_set("show:dexter", "payload", cache.TTL_7_DAYS)
        assert await cache.cache_get("show:dexter") == "cached-val"
        assert await cache.extend_cache_ttl("show", "dexter", cache.TTL_1_YEAR) is True
        assert await cache.invalidate_cache("show", "dexter") is True
        await cache.cache_delete("episodes:dexter", "episodes_raw:dexter")
        await cache.cache_delete()

    assert redis.eval.await_count == 5
    assert redis.eval.await_args_list[0].args[:4] == (
        cache._SET_TRACKED_CACHE_KEY,
        2,
        "show:dexter",
        "epguides:cache_age_index:show",
    )
    assert redis.eval.await_args_list[1].args[:4] == (
        cache._GET_TRACKED_CACHE_KEY,
        2,
        "show:dexter",
        "epguides:cache_age_index:show",
    )
    assert redis.eval.await_args_list[2].args[:5] == (
        cache._EXTEND_TRACKED_CACHE_TTL,
        2,
        "show:dexter",
        "epguides:cache_age_index:show",
        cache.TTL_1_YEAR,
    )
    assert redis.eval.await_args_list[3].args[:4] == (
        cache._DELETE_TRACKED_CACHE_KEY,
        2,
        "show:dexter",
        "epguides:cache_age_index:show",
    )
    assert redis.eval.await_args_list[4].args[:4] == (
        cache._DELETE_TRACKED_CACHE_KEY,
        2,
        "episodes:dexter",
        "epguides:cache_age_index:episodes",
    )
    redis.delete.assert_awaited_once_with("episodes_raw:dexter")


@pytest.mark.asyncio
async def test_restricted_cache_age_prunes_expired_head_and_reports_oldest_live():
    from epguides_api.core.metrics import get_restricted_cache_age_snapshot

    now = 1_700_000_000.0
    redis = AsyncMock()
    redis.eval.return_value = 1

    async def _zrange(index_key, start, end, withscores=False):
        if index_key == "epguides:cache_age_index:show":
            return [("show:expired", now - 9000.0), ("show:stale", now - 3600.0), ("show:fresh", now - 10.0)]
        return []

    redis.zrange.side_effect = _zrange

    exists_pipe = MagicMock()
    exists_pipe.execute = AsyncMock(return_value=[0, 1, 1])
    prune_pipe = MagicMock()
    prune_pipe.execute = AsyncMock(return_value=[1])
    redis.pipeline = MagicMock(side_effect=[exists_pipe, prune_pipe])

    with (
        patch.object(cache.settings, "REDIS_RESTRICTED_DIAGNOSTICS", True),
        patch.object(cache, "get_redis", return_value=redis),
        patch.object(cache.time, "time", return_value=now),
    ):
        await cache.refresh_cache_age_gauges()

    available, ages = get_restricted_cache_age_snapshot()
    assert available is True
    assert ages == {"show": 3600.0}
    prune_pipe.eval.assert_called_once_with(
        cache._PRUNE_EXPIRED_INDEX_MEMBER,
        2,
        "epguides:cache_age_index:show",
        "show:expired",
    )


@pytest.mark.asyncio
async def test_restricted_cache_age_handles_all_expired_and_budget_exhaustion():
    from epguides_api.core.metrics import get_restricted_cache_age_snapshot

    now = 1_700_000_000.0
    redis = AsyncMock()
    redis.eval.return_value = 1
    redis.zrange.side_effect = [
        [("show:gone", now - 5000.0)],
        [],
        [],
        [],
        [],
    ]
    exists_pipe = MagicMock()
    exists_pipe.execute = AsyncMock(return_value=[0])
    prune_pipe = MagicMock()
    prune_pipe.execute = AsyncMock(return_value=[1])
    redis.pipeline = MagicMock(side_effect=[exists_pipe, prune_pipe])

    with (
        patch.object(cache.settings, "REDIS_RESTRICTED_DIAGNOSTICS", True),
        patch.object(cache, "get_redis", return_value=redis),
        patch.object(cache.time, "time", return_value=now),
    ):
        await cache.refresh_cache_age_gauges()

    available, ages = get_restricted_cache_age_snapshot()
    assert available is True
    assert ages == {}

    redis_full = AsyncMock()
    redis_full.eval.return_value = 1
    redis_full.zrange.return_value = [("show:e1", now - 10.0), ("show:e2", now - 5.0)]
    exists_pipe_full = MagicMock()
    exists_pipe_full.execute = AsyncMock(return_value=[0, 0])
    prune_pipe_full = MagicMock()
    prune_pipe_full.execute = AsyncMock(return_value=[1, 1])
    redis_full.pipeline = MagicMock(side_effect=[exists_pipe_full, prune_pipe_full] * 5)

    with (
        patch.object(cache.settings, "REDIS_RESTRICTED_DIAGNOSTICS", True),
        patch.object(cache, "get_redis", return_value=redis_full),
        patch.object(cache, "_RESTRICTED_PRUNE_BATCH_SIZE", 2),
        patch.object(cache, "_RESTRICTED_MAX_PRUNE_BATCHES", 1),
    ):
        await cache.refresh_cache_age_gauges()

    available_after, ages_after = get_restricted_cache_age_snapshot()
    assert available_after is False
    assert ages_after == {}


@pytest.mark.asyncio
async def test_restricted_cache_age_marks_unavailable_on_redis_error(caplog):
    import logging

    from epguides_api.core.metrics import get_restricted_cache_age_snapshot, set_restricted_cache_age_snapshot

    set_restricted_cache_age_snapshot({"show": 120.0})
    with (
        patch.object(cache.settings, "REDIS_RESTRICTED_DIAGNOSTICS", True),
        patch.object(cache, "get_redis", side_effect=RedisConnectionError("redis down")),
        caplog.at_level(logging.WARNING, logger="epguides_api.core.cache"),
    ):
        await cache.refresh_cache_age_gauges()

    available, ages = get_restricted_cache_age_snapshot()
    assert available is False
    assert ages == {}
    assert "Failed to refresh restricted cache age gauges" in caplog.text


def test_min_class_ttl_for_key_distinguishes_master_show_list():
    assert cache._min_class_ttl_for_key("shows:all:raw") == cache.TTL_30_DAYS
    assert cache._min_class_ttl_for_key("show:dexter") == cache.TTL_7_DAYS
    assert cache._cache_age_index_key("show_index") is None
    assert cache._cache_age_index_key("tvmaze_show:1") is None
    assert cache._cache_age_index_key("show:dexter") == "epguides:cache_age_index:show"


@pytest.mark.asyncio
async def test_restricted_cache_age_lifecycle_against_real_redis():
    """Exercises existing entries, empty cache, expiry, TTL extension, stale entry + fresh upstream, and concurrency."""
    from epguides_api.core.metrics import (
        get_restricted_cache_age_snapshot,
        mark_restricted_cache_age_unavailable,
        record_upstream_request,
    )

    redis = await cache.get_redis()
    try:
        await redis.ping()
    except RedisError:
        skip_or_fail_without_redis("Redis is unavailable")

    token = uuid4().hex[:8]
    legacy_show = f"show:legacy-{token}"
    fresh_show = f"show:fresh-{token}"
    legacy_ep = f"episodes:legacy-{token}"
    expiring_season = f"seasons:short-{token}"
    concurrent_prefix = f"search:conc-{token}-"
    index_keys = [cache._CACHE_AGE_INDEX_KEY.format(cache_type=t) for t in cache._SCAN_PREFIXES]
    cleanup_keys = [
        "shows:all:raw",
        legacy_show,
        fresh_show,
        legacy_ep,
        expiring_season,
        *(f"{concurrent_prefix}{i}" for i in range(5)),
        *index_keys,
    ]
    await redis.delete(*cleanup_keys)
    mark_restricted_cache_age_unavailable()

    try:
        with patch.object(cache.settings, "REDIS_RESTRICTED_DIAGNOSTICS", True):
            # Empty cache: available=True, no zero values
            await cache.refresh_cache_age_gauges()
            available, ages = get_restricted_cache_age_snapshot()
            assert available is True
            assert ages == {}

            # Seed pre-existing entries bypassing restricted index
            await redis.set("shows:all:raw", "[]", ex=cache.TTL_30_DAYS - 86400 * 5)
            await redis.set(legacy_show, "{}", ex=cache.TTL_7_DAYS - 86400 * 4)
            await redis.set(legacy_ep, "[]", ex=cache.TTL_7_DAYS - 86400 * 3)

            # Known master key is detected proactively without read
            await cache.refresh_cache_age_gauges()
            _, ages = get_restricted_cache_age_snapshot()
            assert 86400 * 5 - 30 <= ages["shows"] <= 86400 * 5 + 30
            assert "show" not in ages

            # Existing show backfilled on cache_get; existing episodes backfilled before TTL extension
            assert await cache.cache_get(legacy_show) == "{}"
            assert await cache.extend_cache_ttl("episodes", f"legacy-{token}", cache.TTL_1_YEAR) is True
            assert await redis.ttl(cache._CACHE_AGE_INDEX_KEY.format(cache_type="episodes")) > cache.TTL_30_DAYS

            # Fresh upstream activity + brand-new entry must not hide stale existing show
            await cache.mark_upstream_success("epguides")
            record_upstream_request("epguides", "success")
            await cache.cache_set(fresh_show, "{}", cache.TTL_7_DAYS)
            assert await cache.extend_cache_ttl("show", f"legacy-{token}", cache.TTL_1_YEAR) is True

            await cache.refresh_cache_age_gauges()
            _, ages = get_restricted_cache_age_snapshot()
            assert 86400 * 4 - 30 <= ages["show"] <= 86400 * 4 + 30
            assert 86400 * 3 - 30 <= ages["episodes"] <= 86400 * 3 + 30

            # Natural expiry prunes expired member and omits empty type
            await cache.cache_set(expiring_season, "[]", 1)
            await cache.refresh_cache_age_gauges()
            assert "seasons" in get_restricted_cache_age_snapshot()[1]
            await asyncio.sleep(1.3)
            await cache.refresh_cache_age_gauges()
            assert "seasons" not in get_restricted_cache_age_snapshot()[1]

            # Explicit delete advances oldest live entry
            assert await cache.invalidate_cache("show", f"legacy-{token}") is True
            await cache.refresh_cache_age_gauges()
            assert get_restricted_cache_age_snapshot()[1]["show"] < 30

            # Concurrency: overlapping writes, reads, deletes, extends, refreshes
            async def _step(i: int) -> None:
                key = f"{concurrent_prefix}{i % 5}"
                await cache.cache_set(key, f'["{i}"]', 60)
                await cache.cache_get(key)
                if i % 2 == 0:
                    await cache.cache_delete(key)
                await cache.refresh_cache_age_gauges()

            await asyncio.gather(*(_step(i) for i in range(15)))
    finally:
        await redis.delete(*cleanup_keys)
        mark_restricted_cache_age_unavailable()


@pytest.mark.asyncio
async def test_restricted_diagnostics_distinguish_outage_from_empty_cache():
    redis = AsyncMock()
    redis.ping.side_effect = RedisConnectionError("offline")
    with (
        patch.object(cache.settings, "REDIS_RESTRICTED_DIAGNOSTICS", True),
        patch.object(cache, "get_redis", return_value=redis),
    ):
        result = await cache.get_cache_stats()
    assert result["status"] == "error"
    assert "offline" in result["error"]


@pytest.mark.asyncio
async def test_restricted_diagnostics_empty_and_persistent_master_keys():
    redis = AsyncMock()
    redis.ttl.side_effect = [-2, -1]
    with (
        patch.object(cache.settings, "REDIS_RESTRICTED_DIAGNOSTICS", True),
        patch.object(cache, "get_redis", return_value=redis),
    ):
        result = await cache.get_cache_stats()
    assert result["status"] == "connected"
    assert result["total_keys"] is None
    assert result["master_caches"] == {"show_list": False, "show_index": True}
    assert result["ttl_seconds"] == {"show_index": "no expiry"}


@pytest.mark.asyncio
async def test_restricted_diagnostics_reports_zero_ttl_as_expiring():
    redis = AsyncMock()
    redis.ttl.side_effect = [0, -2]
    with (
        patch.object(cache.settings, "REDIS_RESTRICTED_DIAGNOSTICS", True),
        patch.object(cache, "get_redis", return_value=redis),
    ):
        result = await cache.get_cache_stats()
    assert result["ttl_seconds"] == {"shows_list": 0}
