"""
Redis caching utilities with connection pooling.

Provides a simple async caching decorator that handles cache hits/misses
and falls back gracefully on errors.
"""

import asyncio
import dataclasses
import datetime
import enum
import json
import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable, Coroutine
from functools import wraps
from threading import Lock
from typing import Any, ParamSpec, TypeVar, cast

from pydantic import ValidationError
from redis.asyncio import ConnectionPool, Redis, SSLConnection
from redis.exceptions import RedisError

from epguides_api.core.config import settings
from epguides_api.core.metrics import (
    mark_restricted_cache_age_unavailable,
    record_cache_hit,
    record_cache_miss,
    set_restricted_cache_age_snapshot,
    update_cache_age_gauge,
)

logger = logging.getLogger(__name__)


class UnserializableCacheValue(TypeError):
    def __init__(self, value: object) -> None:
        super().__init__(f"cache value of type {type(value).__name__} is not JSON serializable")


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime.datetime | datetime.date | datetime.time):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, enum.Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    raise UnserializableCacheValue(value)


def encode_cache_value(value: Any) -> str:
    """Serialize a cache entry as compact UTF-8 JSON; raises TypeError or ValueError when it is not JSON-able."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, default=_json_default)


def decode_cache_value(raw: str | bytes) -> Any:
    """Parse a cache entry written by ``encode_cache_value``; raises ``json.JSONDecodeError`` when corrupted."""
    return json.loads(raw)


TTL_7_DAYS = 86400 * 7
TTL_30_DAYS = 86400 * 30
TTL_1_YEAR = 86400 * 365

_CACHE_AGE_LOCK_KEY = "epguides:cache_age_scan:lock"
_CACHE_AGE_LOCK_TTL = 260

_SCAN_PREFIXES = ("show", "episodes", "seasons", "search", "shows")
_KNOWN_TRACKED_KEYS: dict[str, tuple[str, ...]] = {"shows": ("shows:all:raw",)}
_CACHE_AGE_INDEX_KEY = "epguides:cache_age_index:{cache_type}"
_RESTRICTED_PRUNE_BATCH_SIZE = 128
_RESTRICTED_MAX_PRUNE_BATCHES = 200

_SET_TRACKED_CACHE_KEY = """
local ttl = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
redis.call('SET', KEYS[1], ARGV[1], 'EX', ttl)
redis.call('ZADD', KEYS[2], now, KEYS[1])
local index_ttl = redis.call('TTL', KEYS[2])
if index_ttl < ttl then
    redis.call('EXPIRE', KEYS[2], ttl)
end
return 1
"""

_GET_TRACKED_CACHE_KEY = """
local val = redis.call('GET', KEYS[1])
if not val then
    redis.call('ZREM', KEYS[2], KEYS[1])
    return nil
end
if not redis.call('ZSCORE', KEYS[2], KEYS[1]) then
    local remaining = redis.call('TTL', KEYS[1])
    if remaining > 0 then
        local now = tonumber(ARGV[1])
        local min_ttl = tonumber(ARGV[2])
        local ttl_30d = tonumber(ARGV[3])
        local ttl_1y = tonumber(ARGV[4])
        local class_ttl = min_ttl
        if remaining > ttl_30d then
            class_ttl = ttl_1y
        elseif remaining > class_ttl then
            class_ttl = ttl_30d
        end
        local age = math.max(0, class_ttl - remaining)
        redis.call('ZADD', KEYS[2], 'NX', now - age, KEYS[1])
        local index_ttl = redis.call('TTL', KEYS[2])
        if index_ttl < remaining then
            redis.call('EXPIRE', KEYS[2], remaining)
        end
    end
end
return val
"""

_EXTEND_TRACKED_CACHE_TTL = """
local new_ttl = tonumber(ARGV[1])
local remaining = redis.call('TTL', KEYS[1])
if remaining == -2 then
    redis.call('ZREM', KEYS[2], KEYS[1])
    return 0
end
if not redis.call('ZSCORE', KEYS[2], KEYS[1]) and remaining > 0 then
    local now = tonumber(ARGV[2])
    local min_ttl = tonumber(ARGV[3])
    local ttl_30d = tonumber(ARGV[4])
    local ttl_1y = tonumber(ARGV[5])
    local class_ttl = min_ttl
    if remaining > ttl_30d then
        class_ttl = ttl_1y
    elseif remaining > class_ttl then
        class_ttl = ttl_30d
    end
    local age = math.max(0, class_ttl - remaining)
    redis.call('ZADD', KEYS[2], 'NX', now - age, KEYS[1])
end
local extended = redis.call('EXPIRE', KEYS[1], new_ttl)
if extended == 1 and redis.call('ZSCORE', KEYS[2], KEYS[1]) then
    local index_ttl = redis.call('TTL', KEYS[2])
    if index_ttl < new_ttl then
        redis.call('EXPIRE', KEYS[2], new_ttl)
    end
end
return extended
"""

_DELETE_TRACKED_CACHE_KEY = """
local deleted = redis.call('DEL', KEYS[1])
redis.call('ZREM', KEYS[2], KEYS[1])
return deleted
"""

_SYNC_KNOWN_TRACKED_KEY = """
local remaining = redis.call('TTL', KEYS[1])
if remaining == -2 then
    redis.call('ZREM', KEYS[2], KEYS[1])
    return 0
end
if not redis.call('ZSCORE', KEYS[2], KEYS[1]) and remaining > 0 then
    local now = tonumber(ARGV[1])
    local min_ttl = tonumber(ARGV[2])
    local ttl_30d = tonumber(ARGV[3])
    local ttl_1y = tonumber(ARGV[4])
    local class_ttl = min_ttl
    if remaining > ttl_30d then
        class_ttl = ttl_1y
    elseif remaining > class_ttl then
        class_ttl = ttl_30d
    end
    local age = math.max(0, class_ttl - remaining)
    redis.call('ZADD', KEYS[2], 'NX', now - age, KEYS[1])
    local index_ttl = redis.call('TTL', KEYS[2])
    if index_ttl < remaining then
        redis.call('EXPIRE', KEYS[2], remaining)
    end
end
return 1
"""

_PRUNE_EXPIRED_INDEX_MEMBER = """
if redis.call('EXISTS', KEYS[2]) == 0 then
    return redis.call('ZREM', KEYS[1], KEYS[2])
end
return 0
"""

_RELEASE_LOCK_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""

_UPSTREAM_LAST_SUCCESS_KEY = "health:upstream_last_success:{source}"
_WRITE_LATEST_UPSTREAM_SUCCESS = """
local previous = tonumber(redis.call('GET', KEYS[1]))
local ok, clock = pcall(redis.call, 'TIME')
local now = tonumber(ARGV[1]) + 60
if ok then
    now = tonumber(clock[1]) + tonumber(clock[2]) / 1000000
end
if not previous or not (previous > 0 and previous <= now) or tonumber(ARGV[1]) > previous then
    redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
end
"""
_upstream_last_success: dict[str, float] = {}
_upstream_last_success_lock = Lock()

_READINESS_PROBE_KEY = "health:readiness_probe"
_READINESS_PROBE_TTL = 10


P = ParamSpec("P")
R = TypeVar("R")


_redis_pool: ConnectionPool | None = None
_redis_client: Redis | None = None


def _redis_tls_options() -> dict[str, Any]:
    """TLS with certificate and host name verification, against the system CAs unless a CA file is set."""
    if not settings.REDIS_TLS and settings.REDIS_TLS_CA_FILE is None:
        return {}
    options: dict[str, Any] = {
        "connection_class": SSLConnection,
        "ssl_cert_reqs": "required",
        "ssl_check_hostname": True,
    }
    if settings.REDIS_TLS_CA_FILE is not None:
        options["ssl_ca_certs"] = str(settings.REDIS_TLS_CA_FILE)
    return options


async def get_redis() -> Redis:
    """
    Get or create Redis client with connection pooling.

    Pool is sized for production workloads:
    - 12 uvicorn workers × 10 connections each = 120 max connections
    - Short socket timeouts and no retry, so an unreachable cache costs
      under a second and requests fall through to the source
    - Health check interval ensures dead connections are recycled
    """
    global _redis_client, _redis_pool

    if _redis_client is None:
        _redis_pool = ConnectionPool(
            host=settings.REDIS_HOST,
            port=settings.REDIS_PORT,
            db=settings.REDIS_DB,
            username=settings.REDIS_USERNAME or None,
            password=settings.REDIS_PASSWORD,
            decode_responses=True,
            max_connections=settings.REDIS_MAX_CONNECTIONS,
            socket_timeout=settings.REDIS_SOCKET_TIMEOUT_SECONDS,
            socket_connect_timeout=settings.REDIS_CONNECT_TIMEOUT_SECONDS,
            health_check_interval=30,
            retry_on_timeout=False,
            **_redis_tls_options(),
        )
        _redis_client = Redis(connection_pool=_redis_pool)

    return _redis_client


async def close_redis_pool() -> None:
    """
    Close the global Redis connection pool.

    Should be called during application shutdown.
    """
    global _redis_pool, _redis_client

    if _redis_client:
        await _redis_client.aclose()
        _redis_client = None

    if _redis_pool:
        await _redis_pool.disconnect()
        _redis_pool = None


def _cache_age_index_key(cache_key: str) -> str | None:
    if ":" not in cache_key:
        return None
    cache_type = cache_key.split(":", 1)[0]
    if cache_type not in _SCAN_PREFIXES:
        return None
    return _CACHE_AGE_INDEX_KEY.format(cache_type=cache_type)


def _min_class_ttl_for_key(cache_key: str) -> int:
    if cache_key == "shows:all:raw":
        return TTL_30_DAYS
    return TTL_7_DAYS


async def invalidate_cache(key_prefix: str, key_suffix: str) -> bool:
    """
    Invalidate a specific cache entry.

    Args:
        key_prefix: Cache key prefix (e.g., "episodes")
        key_suffix: Cache key suffix (e.g., "breakingbad")

    Returns:
        True if key was deleted, False otherwise.
    """
    try:
        redis = await get_redis()
        cache_key = f"{key_prefix}:{key_suffix}"
        index_key = _cache_age_index_key(cache_key) if settings.REDIS_RESTRICTED_DIAGNOSTICS else None
        if index_key is not None:
            deleted = int(await redis.eval(_DELETE_TRACKED_CACHE_KEY, 2, cache_key, index_key))
        else:
            deleted = await redis.delete(cache_key)
        if deleted:
            logger.info("Invalidated cache: %s", cache_key)
        return bool(deleted > 0)
    except RedisError as e:
        logger.error("Failed to invalidate cache %s:%s: %s", key_prefix, key_suffix, e)
        return False


async def extend_cache_ttl(key_prefix: str, key_suffix: str, new_ttl: int) -> bool:
    """
    Extend the TTL of a cache key (e.g., for finished shows).

    Args:
        key_prefix: Cache key prefix (e.g., "episodes")
        key_suffix: Cache key suffix (e.g., "breakingbad")
        new_ttl: New TTL in seconds

    Returns:
        True if TTL was extended, False otherwise.
    """
    try:
        redis = await get_redis()
        cache_key = f"{key_prefix}:{key_suffix}"
        index_key = _cache_age_index_key(cache_key) if settings.REDIS_RESTRICTED_DIAGNOSTICS else None
        if index_key is not None:
            result = bool(
                await redis.eval(
                    _EXTEND_TRACKED_CACHE_TTL,
                    2,
                    cache_key,
                    index_key,
                    new_ttl,
                    str(time.time()),
                    _min_class_ttl_for_key(cache_key),
                    TTL_30_DAYS,
                    TTL_1_YEAR,
                )
            )
        else:
            result = await redis.expire(cache_key, new_ttl)
        if result:
            logger.info("Extended cache TTL for %s to %d seconds", cache_key, new_ttl)
        return result
    except RedisError as e:
        logger.error("Failed to extend cache TTL for %s:%s: %s", key_prefix, key_suffix, e)
        return False


async def cache_get(key: str) -> str | None:
    """Get raw value from cache, or None on miss/error."""
    try:
        redis = await get_redis()
        index_key = _cache_age_index_key(key) if settings.REDIS_RESTRICTED_DIAGNOSTICS else None
        if index_key is not None:
            result = cast(
                "str | None",
                await redis.eval(
                    _GET_TRACKED_CACHE_KEY,
                    2,
                    key,
                    index_key,
                    str(time.time()),
                    _min_class_ttl_for_key(key),
                    TTL_30_DAYS,
                    TTL_1_YEAR,
                ),
            )
            return result
        result = cast("str | None", await redis.get(key))
        return result
    except RedisError as e:
        logger.warning("Cache read error for %s: %s", key, e)
        return None


async def cache_set(key: str, value: str, ttl: int) -> None:
    """Set value in cache with TTL. Fails silently."""
    try:
        redis = await get_redis()
        index_key = _cache_age_index_key(key) if settings.REDIS_RESTRICTED_DIAGNOSTICS else None
        if index_key is not None:
            await redis.eval(_SET_TRACKED_CACHE_KEY, 2, key, index_key, value, ttl, str(time.time()))
            return
        await redis.set(key, value, ex=ttl)
    except RedisError as e:
        logger.warning("Cache write error for %s: %s", key, e)


async def cache_delete(*keys: str) -> None:
    """Delete one or more cache keys. Fails silently."""
    if not keys:
        return
    try:
        redis = await get_redis()
        if settings.REDIS_RESTRICTED_DIAGNOSTICS:
            untracked: list[str] = []
            for key in keys:
                index_key = _cache_age_index_key(key)
                if index_key is not None:
                    await redis.eval(_DELETE_TRACKED_CACHE_KEY, 2, key, index_key)
                else:
                    untracked.append(key)
            if untracked:
                await redis.delete(*untracked)
            return
        await redis.delete(*keys)
    except RedisError as e:
        logger.warning("Cache delete error: %s", e)


async def cache_hget(hash_key: str, field: str) -> str | None:
    """Get field from hash, or None on miss/error."""
    try:
        redis = await get_redis()
        result = cast("str | None", await redis.hget(hash_key, field))
        return result
    except RedisError as e:
        logger.warning("Cache hash read error for %s[%s]: %s", hash_key, field, e)
        return None


async def cache_exists(key: str) -> bool:
    """Check if key exists in cache."""
    try:
        redis = await get_redis()
        count = await redis.exists(key)
        return bool(count > 0)
    except RedisError as e:
        logger.warning("Cache existence check failed for %s, treating it as absent: %s", key, e)
        return False


async def release_cache_lock(key: str, token: str) -> None:
    """Atomically release a Redis NX lock only when its stored value matches ``token``."""
    try:
        redis = await get_redis()
        await redis.eval(_RELEASE_LOCK_SCRIPT, 1, key, token)
    except RedisError as e:
        logger.warning("Failed to release cache lock %s: %s", key, e)


def _remember_upstream_success(source: str, timestamp: float) -> float:
    with _upstream_last_success_lock:
        latest = max(timestamp, _upstream_last_success.get(source, timestamp))
        _upstream_last_success[source] = latest
        return latest


async def mark_upstream_success(source: str) -> None:
    """Record success in this worker before publishing it to Redis."""
    timestamp = _remember_upstream_success(source, time.time())
    try:
        redis = await get_redis()
        key = _UPSTREAM_LAST_SUCCESS_KEY.format(source=source)
        await redis.eval(_WRITE_LATEST_UPSTREAM_SUCCESS, 1, key, str(timestamp), TTL_30_DAYS)
    except RedisError as e:
        logger.warning("Failed to record upstream success for %s: %s", source, e)


async def get_upstream_last_success(source: str) -> float | None:
    """Return the latest success this worker observed directly or learned from Redis."""
    try:
        redis = await get_redis()
        key = _UPSTREAM_LAST_SUCCESS_KEY.format(source=source)
        raw = cast("str | None", await redis.get(key))
        if raw is not None:
            timestamp = float(raw)
            if 0 < timestamp <= time.time():
                return _remember_upstream_success(source, timestamp)
            logger.warning("Malformed upstream-success timestamp for %s", source)
    except ValueError, TypeError:
        logger.warning("Malformed upstream-success timestamp for %s", source)
    except RedisError as e:
        logger.warning("Failed to read upstream success for %s: %s", source, e)
    return _upstream_last_success.get(source)


async def probe_redis_round_trip() -> tuple[bool, float | None]:
    """Prove Redis is reachable AND writable via a set/get read-back.

    A write-then-read validates the full path: a plain PING passes against a
    read-only replica or a maxmemory-evicting instance that can no longer
    accept writes — states in which our cache is effectively broken. Bounded
    by READINESS_REDIS_TIMEOUT_SECONDS so a sick Redis can't hang the probe.

    Returns (ok, round_trip_ms). `ok` is True only when the value written is
    read back intact; `round_trip_ms` is the measured latency on success and
    None on any failure or timeout.
    """
    probe_token = str(time.time())

    async def _round_trip() -> bool:
        redis = await get_redis()
        await redis.set(_READINESS_PROBE_KEY, probe_token, ex=_READINESS_PROBE_TTL)
        read_back = cast("str | None", await redis.get(_READINESS_PROBE_KEY))
        return read_back == probe_token

    start = time.monotonic()
    try:
        ok = await asyncio.wait_for(_round_trip(), timeout=settings.READINESS_REDIS_TIMEOUT_SECONDS)
    except (RedisError, TimeoutError) as e:
        logger.warning("Redis readiness round-trip failed: %s", e)
        return False, None

    if not ok:
        return False, None
    return True, (time.monotonic() - start) * 1000.0


def cache(
    ttl_seconds: int = settings.CACHE_TTL_SECONDS,
    key_prefix: str = "",
) -> Callable[[Callable[P, Coroutine[Any, Any, R]]], Callable[P, Awaitable[R]]]:
    """
    Async caching decorator for raw JSON data.

    Uses the first function argument as the cache key suffix.
    Falls back to calling the function on cache errors.

    Args:
        ttl_seconds: Cache time-to-live in seconds.
        key_prefix: Prefix for cache keys (e.g., "episodes", "shows").

    Example:
        @cache(ttl_seconds=3600, key_prefix="raw_data")
        async def fetch_data(key: str) -> dict:
            ...
    """

    def decorator(
        func: Callable[P, Coroutine[Any, Any, R]],
    ) -> Callable[P, Awaitable[R]]:
        @wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            cache_key_suffix = args[0] if args else "global"
            cache_key = f"{key_prefix}:{cache_key_suffix}"

            cached = await cache_get(cache_key)
            if cached:
                try:
                    record_cache_hit(cache_key)
                    return decode_cache_value(cached)  # type: ignore[no-any-return]
                except json.JSONDecodeError as exc:
                    logger.warning("Corrupted JSON in cache %s: %s", cache_key, exc)

            record_cache_miss(cache_key)
            result = await func(*args, **kwargs)
            if result:
                try:
                    encoded = encode_cache_value(result)
                except (TypeError, ValueError) as exc:
                    logger.warning("Could not encode cache value for %s: %s", cache_key, exc)
                else:
                    await cache_set(cache_key, encoded, ttl_seconds)
            return result

        return wrapper

    return decorator


def cached(
    key_template: str,
    ttl: int,
    model: type | None = None,
    is_list: bool = False,
    key_transform: Callable[[str], str] | None = None,
    ttl_if: Callable[[Any], int | None] | None = None,
) -> Callable[[Callable[P, Coroutine[Any, Any, R]]], Callable[P, Awaitable[R]]]:
    """
    Clean caching decorator for Pydantic models.

    Args:
        key_template: Cache key template using named parameter, e.g. "show:{show_id}".
                      The parameter name must match the first function argument.
        ttl: Default TTL in seconds.
        model: Pydantic model class for deserialization (optional).
        is_list: If True, deserialize as list of models.
        key_transform: Transform function for the cache key arg (e.g., normalize_show_id).
        ttl_if: Function to override TTL based on result. Return new TTL or None to use default.

    Example:
        @cached("show:{show_id}", ttl=TTL_7_DAYS, model=ShowSchema, key_transform=normalize_id)
        async def get_show(show_id: str) -> ShowSchema | None:
            # Just business logic, no cache boilerplate
            ...

        @cached("episodes:{show_id}", ttl=TTL_7_DAYS, model=EpisodeSchema, is_list=True)
        async def get_episodes(show_id: str) -> list[EpisodeSchema]:
            ...
    """

    def decorator(
        func: Callable[P, Coroutine[Any, Any, R]],
    ) -> Callable[P, Awaitable[R]]:
        @wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            key_arg = str(args[0]) if args else "global"
            if key_transform:
                key_arg = key_transform(key_arg)

            cache_key = re.sub(r"\{[^}]+\}", key_arg, key_template)

            cached_data = await cache_get(cache_key)
            if cached_data:
                try:
                    data = decode_cache_value(cached_data)
                    record_cache_hit(cache_key)
                    if model:
                        if is_list:
                            return [model(**item) for item in data]  # type: ignore[return-value]
                        return model(**data) if data else None  # type: ignore[return-value]
                    return data  # type: ignore[no-any-return]
                except json.JSONDecodeError as e:
                    logger.warning("Corrupted JSON in cache %s: %s", cache_key, e)
                except (ValidationError, TypeError) as e:
                    logger.warning("Cache validation error for %s: %s", cache_key, e)

            record_cache_miss(cache_key)
            result = await func(*args, **kwargs)

            if result is not None:
                final_ttl = ttl
                if ttl_if:
                    override = ttl_if(result)
                    if override is not None:
                        final_ttl = override

                if model:
                    if is_list:
                        items = list(result)  # type: ignore[call-overload]
                        serialized = encode_cache_value([i.model_dump(mode="json") for i in items])
                    else:
                        serialized = result.model_dump_json()  # type: ignore[attr-defined]
                else:
                    serialized = encode_cache_value(result)

                await cache_set(cache_key, serialized, final_ttl)

            return result

        return wrapper

    return decorator


async def get_cache_stats() -> dict[str, Any]:
    """
    Get cache statistics for monitoring.

    Returns counts of cached items by type and Redis memory usage.
    """
    try:
        redis = await get_redis()

        if settings.REDIS_RESTRICTED_DIAGNOSTICS:
            await redis.ping()
            ttls = {}
            masters = {}
            for name, key in (("show_list", "shows:all:raw"), ("show_index", "show_index")):
                remaining = await redis.ttl(key)
                masters[name] = remaining != -2
                if remaining != -2:
                    ttls["shows_list" if name == "show_list" else name] = remaining if remaining >= 0 else "no expiry"
            return {
                "status": "connected",
                "diagnostics": "restricted",
                "total_keys": None,
                "cached_items": dict.fromkeys(("shows", "episodes", "seasons", "searches")),
                "master_caches": masters,
                "ttl_seconds": ttls,
                "ttl_config": {
                    "ongoing_shows": f"{TTL_7_DAYS} (7 days)",
                    "finished_shows": f"{TTL_1_YEAR} (1 year)",
                    "show_list": f"{TTL_30_DAYS} (30 days)",
                },
                "memory": {"used": None, "peak": None},
            }

        key_strings = cast("list[str]", await redis.keys("*"))

        shows_cached = sum(1 for k in key_strings if k.startswith("show:") and not k.endswith(":raw"))
        episodes_cached = sum(1 for k in key_strings if k.startswith("episodes:"))
        seasons_cached = sum(1 for k in key_strings if k.startswith("seasons:"))
        search_cached = sum(1 for k in key_strings if k.startswith("search:"))

        has_show_list = "shows:all:raw" in key_strings
        has_show_index = "show_index" in key_strings

        ttls = {}
        for key_name, prefix in [
            ("shows_list", "shows:all:raw"),
            ("show_index", "show_index"),
        ]:
            if prefix in key_strings:
                ttl = await redis.ttl(prefix)
                ttls[key_name] = ttl if ttl > 0 else "no expiry"

        info: dict[str, Any] = await redis.info("memory")
        used_memory = info.get("used_memory_human", "unknown")
        peak_memory = info.get("used_memory_peak_human", "unknown")

        return {
            "status": "connected",
            "diagnostics": "full",
            "total_keys": len(key_strings),
            "cached_items": {
                "shows": shows_cached,
                "episodes": episodes_cached,
                "seasons": seasons_cached,
                "searches": search_cached,
            },
            "master_caches": {
                "show_list": has_show_list,
                "show_index": has_show_index,
            },
            "ttl_seconds": ttls,
            "ttl_config": {
                "ongoing_shows": f"{TTL_7_DAYS} (7 days)",
                "finished_shows": f"{TTL_1_YEAR} (1 year)",
                "show_list": f"{TTL_30_DAYS} (30 days)",
            },
            "memory": {
                "used": used_memory,
                "peak": peak_memory,
            },
        }
    except RedisError as e:
        logger.error("Failed to get cache stats: %s", e)
        return {
            "status": "error",
            "error": str(e),
        }


def _classify_ttl(remaining: int) -> int:
    """Infer the original TTL class from a key's remaining seconds.

    Checks highest-first so longer-lived entries aren't misclassified.
    Known limitation: a finished-show entry (TTL_1_YEAR) that has burned
    below the 30-day threshold is misclassified as TTL_30_DAYS, causing
    its age to be underreported. These are >11-month-old finished shows —
    the lowest-concern population — so this is acceptable for v1.
    """
    if remaining > TTL_30_DAYS:
        return TTL_1_YEAR
    if remaining > TTL_7_DAYS:
        return TTL_30_DAYS
    return TTL_7_DAYS


async def _measure_restricted_cache_type_age(redis: Redis, cache_type: str, now: float) -> tuple[bool, float | None]:
    """Find the oldest live tracked entry for ``cache_type`` and atomically prune expired heads.

    Returns ``(complete, age_seconds)``. ``complete=False`` means the prune budget was
    exhausted before reaching a live entry or the end of the index, so the age is unknown.
    """
    index_key = _CACHE_AGE_INDEX_KEY.format(cache_type=cache_type)
    for _ in range(_RESTRICTED_MAX_PRUNE_BATCHES):
        entries = cast(
            "list[tuple[str, float]]",
            await redis.zrange(index_key, 0, _RESTRICTED_PRUNE_BATCH_SIZE - 1, withscores=True),
        )
        if not entries:
            return True, None

        pipe = redis.pipeline(transaction=False)
        for key, _score in entries:
            pipe.exists(key)
        exists_flags = cast("list[int]", await pipe.execute())

        expired_keys: list[str] = []
        oldest_live_score: float | None = None
        for (key, score), is_live in zip(entries, exists_flags, strict=True):
            if is_live:
                oldest_live_score = float(score)
                break
            expired_keys.append(key)

        if expired_keys:
            prune_pipe = redis.pipeline(transaction=False)
            for key in expired_keys:
                prune_pipe.eval(_PRUNE_EXPIRED_INDEX_MEMBER, 2, index_key, key)
            await prune_pipe.execute()

        if oldest_live_score is not None:
            return True, float(max(0.0, now - oldest_live_score))
        if len(entries) < _RESTRICTED_PRUNE_BATCH_SIZE:
            return True, None

    logger.warning("Restricted cache-age prune budget exhausted for %s", cache_type)
    return False, None


async def _measure_restricted_cache_ages(redis: Redis) -> tuple[bool, dict[str, float]]:
    """Measure oldest live entry age per tracked prefix without KEYS or SCAN."""
    now = time.time()
    for cache_type, keys in _KNOWN_TRACKED_KEYS.items():
        index_key = _CACHE_AGE_INDEX_KEY.format(cache_type=cache_type)
        for key in keys:
            await redis.eval(
                _SYNC_KNOWN_TRACKED_KEY,
                2,
                key,
                index_key,
                str(now),
                _min_class_ttl_for_key(key),
                TTL_30_DAYS,
                TTL_1_YEAR,
            )

    ages: dict[str, float] = {}
    all_complete = True
    for cache_type in _SCAN_PREFIXES:
        complete, age = await _measure_restricted_cache_type_age(redis, cache_type, now)
        if not complete:
            all_complete = False
        elif age is not None:
            ages[cache_type] = age
    return all_complete, ages


async def refresh_cache_age_gauges() -> None:
    """Refresh the cache-age Prometheus signal.

    In default mode, scans Redis TTLs behind a Redis NX lock so only one uvicorn
    worker runs the scan per 300-second interval.

    In restricted diagnostics mode, reads the per-type cache-age sorted-set
    indexes and known master keys without KEYS or SCAN, atomically pruning
    expired entries. Any Redis error or incomplete prune marks restricted
    cache-age diagnostics unavailable so stale values are never served.
    """
    if settings.REDIS_RESTRICTED_DIAGNOSTICS:
        try:
            redis = await get_redis()
            complete, ages = await _measure_restricted_cache_ages(redis)
            if complete:
                set_restricted_cache_age_snapshot(ages)
            else:
                mark_restricted_cache_age_unavailable()
        except RedisError as e:
            mark_restricted_cache_age_unavailable()
            logger.warning("Failed to refresh restricted cache age gauges: %s", e)
        return

    try:
        redis = await get_redis()
        locked = await redis.set(_CACHE_AGE_LOCK_KEY, "1", nx=True, ex=_CACHE_AGE_LOCK_TTL)
        if not locked:
            return

        min_remaining: dict[str, int] = {}
        for prefix in _SCAN_PREFIXES:
            keys = [key async for key in redis.scan_iter(f"{prefix}:*")]
            if not keys:
                continue
            pipe = redis.pipeline(transaction=False)
            for key in keys:
                pipe.ttl(key)
            ttls: list[int] = await pipe.execute()
            for remaining in ttls:
                if remaining <= 0:
                    continue
                if prefix not in min_remaining or remaining < min_remaining[prefix]:
                    min_remaining[prefix] = remaining

        ages = {t: float(max(0, _classify_ttl(r) - r)) for t, r in min_remaining.items()}
        update_cache_age_gauge(ages)
    except RedisError as e:
        logger.warning("Failed to refresh cache age gauges: %s", e)
