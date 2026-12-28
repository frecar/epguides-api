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
CLIENT_NAMES = {"redis", "pipe", "client"}
STRING_WRITES = {"set"}
CONTAINER_WRITES = {
    "hset",
    "hincrby",
    "sadd",
    "zadd",
    "lpush",
    "rpush",
    "incr",
    "incrby",
    "pfadd",
    "setnx",
    "mset",
    "append",
}
SCRIPT_CALLS = {"eval", "register_script"}
WITHOUT_EXPIRY: dict[str, str] = {}


def _method_calls(node: ast.AST) -> list[tuple[str, ast.Call]]:
    return [
        (call.func.attr, call)
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and isinstance(call.func.value, ast.Name)
        and call.func.value.id in CLIENT_NAMES
    ]


def _script_writes_expire(script: str) -> bool:
    writes = re.findall(r"redis\.call\('SET'[^)]*\)", script)
    return all("'EX'" in write for write in writes) and not re.search(
        r"redis\.call\('(HSET|SADD|ZADD|LPUSH|RPUSH)'", script
    )


def writes_without_expiry(source: str, constants: dict[str, str]) -> list[str]:
    found = []
    for function in ast.walk(ast.parse(source)):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        calls = _method_calls(function)
        expires = any(name in {"expire", "expireat", "pexpire"} for name, _ in calls)
        for name, call in calls:
            bad = (
                (name in STRING_WRITES and not {k.arg for k in call.keywords} & {"ex", "px"})
                or (name in CONTAINER_WRITES and not expires)
                or (
                    name in SCRIPT_CALLS
                    and not (isinstance(call.args[0], ast.Name) and _script_writes_expire(constants[call.args[0].id]))
                )
            )
            if bad:
                found.append(f"{function.name}:{name}")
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
    ],
)
def test_the_check_reports_a_write_without_expiry(source):
    script = {"SCRIPT": "redis.call('SET', KEYS[1], ARGV[1])"}

    assert writes_without_expiry(source, script)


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
