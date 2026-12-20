"""Cache tests must fail, not skip, when CI's Redis service is unreachable."""

import pytest

from epguides_api.tests.conftest import RedisRequiredInCi, skip_or_fail_without_redis


def test_ci_fails_with_actionable_error_when_redis_is_missing(monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("REDIS_HOST", "redis.invalid")
    monkeypatch.setenv("REDIS_PORT", "6380")
    with pytest.raises(RedisRequiredInCi, match=r"redis\.invalid:6380.*REDIS_HOST/REDIS_PORT"):
        skip_or_fail_without_redis("Redis is unavailable")


def test_local_run_still_skips_without_redis(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    with pytest.raises(pytest.skip.Exception, match="Redis is unavailable"):
        skip_or_fail_without_redis("Redis is unavailable")
