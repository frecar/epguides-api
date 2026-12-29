"""Every Redis key the app writes has an expiry time, so a memory-bounded server can evict it."""

from __future__ import annotations

import ast
import re
import time
from pathlib import Path

import pytest

from epguides_api.core import cache
from epguides_api.tests.conftest import skip_or_fail_without_redis

PACKAGE = Path(cache.__file__).resolve().parents[1]
DEFAULT_CLIENT_NAMES = {"redis", "pipe", "_redis_client"}
CLIENT_SOURCES = {"get_redis", "pipeline", "Redis"}
NEVER_CREATES_A_KEY = {
    "aclose",
    "delete",
    "execute",
    "exists",
    "expire",
    "get",
    "hget",
    "hgetall",
    "info",
    "keys",
    "ping",
    "pipeline",
    "scan_iter",
    "ttl",
    "zrange",
    "zrem",
}
CONTAINER_WRITES = {"hset", "hincrby", "sadd", "zadd", "lpush", "rpush", "pfadd"}
SCRIPT_CALLS = {"eval"}
WITHOUT_EXPIRY: dict[str, str] = {}


def _called_name(node: ast.expr) -> str:
    if isinstance(node, ast.Await):
        node = node.value
    if not isinstance(node, ast.Call):
        return ""
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else ""


def _client_names(tree: ast.AST) -> set[str]:
    assigned = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and _called_name(node.value) in CLIENT_SOURCES
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    return DEFAULT_CLIENT_NAMES | assigned


def _method_calls(node: ast.AST, clients: set[str]) -> list[tuple[str, ast.Call]]:
    return [
        (call.func.attr, call)
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id in clients
    ]


def _script_writes_expire(script: str) -> bool:
    set_writes = re.findall(r"redis\.call\('SET'[^)]*\)", script)
    if not all("'EX'" in write for write in set_writes):
        return False
    container_targets = {
        match.group(2)
        for match in re.finditer(r"redis\.call\('(HSET|SADD|ZADD|LPUSH|RPUSH)'\s*,\s*(KEYS\[\d+\])", script)
    }
    if not container_targets:
        return not re.search(r"redis\.call\('(HSET|SADD|ZADD|LPUSH|RPUSH)'", script)
    expired_targets = {match.group(1) for match in re.finditer(r"redis\.call\('EXPIRE'\s*,\s*(KEYS\[\d+\])", script)}
    return container_targets.issubset(expired_targets)


def _expires(name: str, call: ast.Call, container_expires: bool, constants: dict[str, str]) -> bool:
    if name in NEVER_CREATES_A_KEY:
        return True
    if name == "set":
        return bool({k.arg for k in call.keywords} & {"ex", "px"})
    if name in CONTAINER_WRITES:
        return container_expires
    if name in SCRIPT_CALLS and isinstance(call.args[0], ast.Name):
        return _script_writes_expire(constants[call.args[0].id])
    return False


def writes_without_expiry(source: str, constants: dict[str, str]) -> list[str]:
    tree = ast.parse(source)
    clients = _client_names(tree)
    found = []
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        calls = _method_calls(function, clients)
        container_expires = any(name == "expire" for name, _ in calls)
        found += [
            f"{function.name}:{name}" for name, call in calls if not _expires(name, call, container_expires, constants)
        ]
    return found


def test_every_write_in_the_package_sets_an_expiry():
    constants = {name: value for name, value in vars(cache).items() if isinstance(value, str)}
    found = [
        f"{path.relative_to(PACKAGE)}:{write}"
        for path in sorted(PACKAGE.rglob("*.py"))
        if "tests" not in path.parts
        for write in writes_without_expiry(path.read_text(), constants)
    ]

    assert [write for write in found if write not in WITHOUT_EXPIRY] == []


@pytest.mark.parametrize(
    "source",
    [
        "async def w(redis):\n    await redis.set('k', 'v')\n",
        "async def w(pipe):\n    pipe.hset('k', 'f', 'v')\n",
        "async def w(redis):\n    await redis.eval(SCRIPT, 1, 'k', 'v')\n",
        "async def w():\n    store = await get_redis()\n    await store.set('k', 'v')\n",
        "async def w(redis):\n    await redis.incr('k')\n",
        "async def w(redis):\n    await redis.setex_unknown('k', 'v')\n",
    ],
)
def test_the_check_reports_a_write_without_expiry(source):
    script = {"SCRIPT": "redis.call('SET', KEYS[1], ARGV[1])"}

    assert writes_without_expiry(source, script)


def test_the_check_reports_a_container_script_without_expiry():
    source = "async def w(redis):\n    await redis.eval(SCRIPT, 1, 'k', 'v')\n"
    assert writes_without_expiry(source, {"SCRIPT": "redis.call('ZADD', KEYS[1], 1, ARGV[1])"})
    assert not writes_without_expiry(
        source,
        {"SCRIPT": "redis.call('ZADD', KEYS[1], 1, ARGV[1])\nredis.call('EXPIRE', KEYS[1], 60)"},
    )


async def test_the_upstream_success_entry_expires_and_readiness_survives_its_loss(monkeypatch):
    redis = await cache.get_redis()
    try:
        await redis.ping()
    except cache.RedisError as exc:
        skip_or_fail_without_redis(str(exc))
    monkeypatch.setattr(cache, "_upstream_last_success", {})
    key = cache._UPSTREAM_LAST_SUCCESS_KEY.format(source="expiry-test")
    await redis.delete(key)

    await cache.mark_upstream_success("expiry-test")
    assert 0 < await redis.ttl(key) <= cache.TTL_30_DAYS

    await redis.delete(key)
    assert await cache.get_upstream_last_success("expiry-test") <= time.time()
    monkeypatch.setattr(cache, "_upstream_last_success", {})
    assert await cache.get_upstream_last_success("expiry-test") is None
