"""
Tests for main application module.

Tests lifespan, exception handlers, and health endpoints.
"""

import time
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

from epguides_api.core import cache
from epguides_api.core.config import settings
from epguides_api.exceptions import EpguidesAPIException, ExternalServiceError, UpstreamSource
from epguides_api.main import app
from epguides_api.services import epguides

client = TestClient(app)


def test_health_check():
    """Test basic health check endpoint."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"


def test_health_llm_without_config():
    """Test LLM health check without API key configured."""
    with patch("epguides_api.main.settings") as mock_settings:
        mock_settings.LLM_ENABLED = False
        mock_settings.LLM_API_URL = None
        mock_settings.LLM_MODEL_NAME = "auto"
        mock_settings.LLM_ALLOW_EXTERNAL = False
        response = client.get("/health/llm")
        assert response.status_code == 200


@pytest.mark.asyncio
async def test_cache_health_endpoint():
    """Test cache health endpoint returns stats."""
    mock_stats = {
        "status": "connected",
        "total_keys": 10,
        "cached_items": {"shows": 5, "episodes": 3, "seasons": 2},
    }
    with patch("epguides_api.main.get_cache_stats", return_value=mock_stats):
        response = client.get("/health/cache")
        assert response.status_code == 200


def test_epguides_exception_handler():
    """Test custom exception handler for EpguidesAPIException."""

    @app.get("/test-epguides-error")
    async def raise_epguides_error():
        error = EpguidesAPIException("Test error")
        raise error

    response = client.get("/test-epguides-error")
    assert response.status_code == 500
    data = response.json()
    assert "internal error" in data["detail"].lower()
    assert data["request_id"] in data["detail"]
    assert data["code"] == "internal_error"
    assert "Test error" not in data["detail"]


def test_external_service_exception_handler():
    """Test custom exception handler for ExternalServiceError."""

    @app.get("/test-external-error")
    async def raise_external_error():
        error = ExternalServiceError("TVMaze is unavailable: timed out after 10s", source=UpstreamSource.TVMAZE)
        raise error

    response = client.get("/test-external-error")
    assert response.status_code == 503
    data = response.json()
    assert data["detail"] == "TVMaze is unavailable: timed out after 10s"
    assert data["code"] == "upstream_unavailable"
    assert data["context"] == {"upstream_source": "TVMaze"}
    assert "/health/ready" in data["hint"]
    assert "request_id" in data


def test_validation_error_includes_request_id():
    """Test that validation errors include request_id."""
    response = client.get("/shows/search?query=x")
    assert response.status_code == 422
    data = response.json()
    assert "request_id" in data
    assert "errors" in data


def test_not_found_returns_json_with_request_id():
    """Test that 404 errors return clean JSON with request_id."""
    response = client.get("/nonexistent-path")
    assert response.status_code == 404
    data = response.json()
    assert "detail" in data
    assert "request_id" in data


def test_request_id_header_present():
    """Test that X-Request-ID header is present on all responses."""
    response = client.get("/health")
    assert response.status_code == 200
    assert "X-Request-ID" in response.headers
    assert len(response.headers["X-Request-ID"]) == 32


def test_request_id_unique_per_request():
    """Test that each request gets a unique request ID."""
    response1 = client.get("/health")
    response2 = client.get("/health")
    assert response1.headers["X-Request-ID"] != response2.headers["X-Request-ID"]


def test_request_id_on_error_responses():
    """Test that X-Request-ID header is present on error responses."""
    response = client.get("/nonexistent-path")
    assert "X-Request-ID" in response.headers


def test_get_request_id_fallback():
    """Test get_request_id returns unknown when no request_id in state."""
    from epguides_api.core.middleware import get_request_id

    class FakeRequest:
        class state:
            pass

    assert get_request_id(FakeRequest()) == "unknown"


@pytest.mark.asyncio
async def test_lifespan_startup_shutdown():
    """Test application lifespan context manager."""
    from epguides_api.main import lifespan

    mock_app = AsyncMock()

    with (
        patch("epguides_api.main.close_redis_pool") as mock_close,
        patch("epguides_api.main.refresh_cache_age_gauges", new_callable=AsyncMock),
        patch("epguides_api.main.refresh_search_catalogue", new_callable=AsyncMock),
    ):
        async with lifespan(mock_app):
            pass
        mock_close.assert_called_once()


@pytest.mark.asyncio
async def test_worker_cache_loop_refreshes_catalogue_and_metrics_before_sleeping():
    import asyncio

    from epguides_api.main import _refresh_worker_caches

    with (
        patch("epguides_api.main.refresh_cache_age_gauges", new_callable=AsyncMock) as refresh_metrics,
        patch("epguides_api.main.refresh_search_catalogue", new_callable=AsyncMock) as refresh_catalogue,
        patch("asyncio.sleep", side_effect=asyncio.CancelledError),
    ):
        with pytest.raises(asyncio.CancelledError):
            await _refresh_worker_caches()
    refresh_metrics.assert_awaited_once()
    refresh_catalogue.assert_awaited_once()


def test_middleware_exception_handling():
    """Test middleware logs and re-raises exceptions."""

    @app.get("/test-middleware-error")
    async def raise_error():
        error = RuntimeError("Test middleware error")
        raise error

    with pytest.raises(RuntimeError, match="Test middleware error"):
        client.get("/test-middleware-error")


def test_initialize_logging_fallback():
    """Test logging initialization fallback."""
    from epguides_api.main import _initialize_logging

    _initialize_logging()

    with patch("epguides_api.core.logging_config.setup_logging", side_effect=Exception("Config error")):
        _initialize_logging()


def test_security_headers_present():
    """Test that security headers are added to all responses."""
    response = client.get("/health")
    assert response.status_code == 200

    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-XSS-Protection"] == "0"
    assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert response.headers["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"
    assert response.headers["Permissions-Policy"] == "camera=(), microphone=(), geolocation=()"
    assert response.headers["Strict-Transport-Security"] == "max-age=63072000; includeSubDomains; preload"


def test_docs_paths_get_relaxed_csp():
    """/docs and /redoc need a CSP that allows the jsdelivr CDN + inline init
    scripts to load Swagger UI / ReDoc assets. Anything else stays strict (#223)."""
    for path in ("/docs", "/redoc"):
        response = client.get(path)
        csp = response.headers["Content-Security-Policy"]
        assert "https://cdn.jsdelivr.net" in csp, f"{path}: missing CDN allowance ({csp})"
        assert "'unsafe-inline'" in csp, f"{path}: missing unsafe-inline ({csp})"
        assert "default-src 'none'" in csp, f"{path}: lost default-src 'none' ({csp})"


def test_non_docs_paths_keep_strict_csp():
    """Verify the docs CSP relaxation is path-scoped — non-docs endpoints
    keep the strict default-src 'none' CSP."""
    response = client.get("/health")
    assert response.headers["Content-Security-Policy"] == "default-src 'none'; frame-ancestors 'none'"


@pytest.mark.asyncio
async def test_security_headers_on_error_responses(async_client):
    """Test that security headers are present even on error responses."""
    response = await async_client.get("/shows/nonexistentshow")
    assert response.status_code == 404

    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Strict-Transport-Security"] == "max-age=63072000; includeSubDomains; preload"


def test_cors_allows_all_origins():
    """Test that CORS allows all origins for this public API."""
    response = client.options(
        "/health",
        headers={
            "Origin": "https://example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.headers.get("access-control-allow-origin") == "*"


def test_cors_only_allows_get_options():
    """Test that CORS only allows GET and OPTIONS methods."""
    response = client.options(
        "/health",
        headers={
            "Origin": "https://example.com",
            "Access-Control-Request-Method": "GET",
        },
    )
    allowed = response.headers.get("access-control-allow-methods", "")
    assert "GET" in allowed


def test_openapi_json_accessible():
    """Test that OpenAPI schema is accessible."""
    response = client.get("/openapi.json")
    assert response.status_code == 200
    data = response.json()
    assert "paths" in data
    assert "info" in data
    assert data["info"]["title"] == "Epguides API"


def test_redoc_accessible():
    """Test that ReDoc documentation is accessible."""
    response = client.get("/redoc")
    assert response.status_code == 200


def test_root_index():
    """Test that root URL returns a terminal API index."""
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["service"] == "epguides-api"
    assert data["docs_url"] == "/docs"
    assert data["ready_url"] == "/health/ready"

    head_response = client.head("/", follow_redirects=False)
    assert head_response.status_code == 200


def test_health_check_response_structure():
    """Test health check returns correct structure with version."""
    response = client.get("/health")
    data = response.json()
    assert "status" in data
    assert "service" in data
    assert "version" in data
    assert data["service"] == "epguides-api"
    assert isinstance(data["version"], str)


def test_llm_health_check_response_structure():
    """Test LLM health check returns expected fields."""
    response = client.get("/health/llm")
    data = response.json()
    assert "enabled" in data
    assert "configured" in data
    assert "api_url" in data
    assert "model" in data
    assert "allow_external" in data


def test_404_returns_detail_field():
    """Test that 404 responses always have a detail field."""
    response = client.get("/completely/unknown/path")
    assert response.status_code == 404
    data = response.json()
    assert "detail" in data
    assert isinstance(data["detail"], str)


def test_404_returns_json_content_type():
    """Test that 404 responses return JSON content type."""
    response = client.get("/nonexistent")
    assert response.status_code == 404
    assert "application/json" in response.headers["content-type"]


def test_validation_error_returns_errors_list():
    """Test that validation errors include an errors list."""
    response = client.get("/shows/search?query=x")
    assert response.status_code == 422
    data = response.json()
    assert "errors" in data
    assert isinstance(data["errors"], list)
    assert len(data["errors"]) > 0


@pytest.mark.asyncio
async def test_readiness_tracks_real_cold_episode_fetch_when_redis_is_down(async_client, monkeypatch):
    monkeypatch.setattr(cache, "_upstream_last_success", {})
    monkeypatch.setattr(cache, "get_redis", AsyncMock(side_effect=RedisConnectionError("redis down")))
    monkeypatch.setattr(settings, "UPSTREAM_FRESHNESS_COLD_START_GRACE_SECONDS", 0)
    monkeypatch.setattr("epguides_api.services.show_service._get_show_runtime", AsyncMock(return_value=None))

    def upstream(request):
        if request.url.path == "/fixture-show":
            return httpx.Response(200, stream=httpx.ByteStream(b'<a href="exportToCSV.asp?rage=123">Export</a>'))
        assert request.url.path == "/common/exportToCSV.asp"
        return httpx.Response(200, stream=httpx.ByteStream(b"1,1,1,,2022-02-18,Fixture Pilot\n"))

    await cache.mark_upstream_success("tvmaze")
    missing = await async_client.get("/health/ready")
    assert missing.status_code == 503
    assert missing.json()["checks"]["upstream"]["status"] == "stale"

    client_class = httpx.AsyncClient
    transport = httpx.MockTransport(upstream)
    with patch.object(
        epguides.httpx, "AsyncClient", side_effect=lambda **args: client_class(transport=transport, **args)
    ):
        episodes = await async_client.get("/shows/fixture-show/episodes?season=1")
    assert episodes.status_code == 200
    assert [episode["title"] for episode in episodes.json()] == ["Fixture Pilot"]

    fresh = await async_client.get("/health/ready")
    assert fresh.status_code == 200
    assert fresh.json()["status"] == "degraded"
    assert fresh.json()["checks"]["redis"]["status"] == "unavailable"
    assert fresh.json()["checks"]["upstream"]["status"] == "ok"

    with patch("epguides_api.main.time") as clock:
        clock.time.return_value = time.time() + settings.UPSTREAM_STALENESS_HOURS * 3600 + 1
        stale = await async_client.get("/health/ready")
    assert stale.status_code == 503
    assert stale.json()["checks"]["upstream"]["status"] == "stale"


@pytest.mark.asyncio
async def test_readiness_ok_when_redis_and_upstream_fresh():
    """Both checks healthy → status 'ok', HTTP 200."""
    import time

    from epguides_api.main import _READINESS_UPSTREAM

    with (
        patch("epguides_api.main.probe_redis_round_trip", new=AsyncMock(return_value=(True, 1.5))),
        patch("epguides_api.main.get_upstream_last_success", new=AsyncMock(return_value=time.time() - 60)),
    ):
        response = client.get("/health/ready")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["overall_ok"] is True
    assert data["service"] == "epguides-api"
    assert data["checks"]["redis"]["status"] == "ok"
    assert data["checks"]["redis"]["round_trip_ms"] == 1.5
    assert data["checks"]["upstream"]["status"] == "ok"
    assert data["checks"]["upstream"]["source"] == _READINESS_UPSTREAM
    assert data["checks"]["upstream"]["last_success_age_seconds"] >= 0


@pytest.mark.asyncio
async def test_readiness_degraded_when_redis_down_but_upstream_fresh():
    """Redis down but upstream fresh → 'degraded', HTTP 200 (still serving)."""
    import time

    with (
        patch("epguides_api.main.probe_redis_round_trip", new=AsyncMock(return_value=(False, None))),
        patch("epguides_api.main.get_upstream_last_success", new=AsyncMock(return_value=time.time() - 60)),
    ):
        response = client.get("/health/ready")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "degraded"
    assert data["overall_ok"] is False
    assert data["checks"]["redis"]["status"] == "unavailable"
    assert "round_trip_ms" not in data["checks"]["redis"]
    assert data["checks"]["upstream"]["status"] == "ok"


@pytest.mark.asyncio
async def test_readiness_unready_when_upstream_stale():
    """Upstream older than the threshold → 'unready', HTTP 503 with a reason."""
    import time

    stale_ts = time.time() - (48 * 3600)

    with (
        patch("epguides_api.main.probe_redis_round_trip", new=AsyncMock(return_value=(True, 2.0))),
        patch("epguides_api.main.get_upstream_last_success", new=AsyncMock(return_value=stale_ts)),
    ):
        response = client.get("/health/ready")

    assert response.status_code == 503
    data = response.json()
    assert data["status"] == "unready"
    assert data["overall_ok"] is False
    assert data["checks"]["upstream"]["status"] == "stale"
    assert "reason" in data["checks"]["upstream"]
    assert data["checks"]["redis"]["status"] == "ok"


@pytest.mark.asyncio
async def test_readiness_unready_takes_priority_over_redis_degraded():
    """Stale upstream is fatal even if Redis is also down → 503 'unready'."""
    import time

    stale_ts = time.time() - (48 * 3600)

    with (
        patch("epguides_api.main.probe_redis_round_trip", new=AsyncMock(return_value=(False, None))),
        patch("epguides_api.main.get_upstream_last_success", new=AsyncMock(return_value=stale_ts)),
    ):
        response = client.get("/health/ready")

    assert response.status_code == 503
    data = response.json()
    assert data["status"] == "unready"
    assert data["overall_ok"] is False


@pytest.mark.asyncio
async def test_readiness_bootstrapping_within_cold_start_grace():
    """Absent marker within the cold-start grace window → 200, 'ok' overall."""
    import time

    with (
        patch("epguides_api.main.probe_redis_round_trip", new=AsyncMock(return_value=(True, 1.0))),
        patch("epguides_api.main.get_upstream_last_success", new=AsyncMock(return_value=None)),
        patch("epguides_api.main._PROCESS_START_TIME", time.time()),
    ):
        response = client.get("/health/ready")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["overall_ok"] is True
    assert data["checks"]["upstream"]["status"] == "bootstrapping"
    assert "grace" in data["checks"]["upstream"]["reason"]


@pytest.mark.asyncio
async def test_readiness_stale_when_no_fetch_after_grace_window():
    """Absent marker past the grace window → 503 'unready' (never reached upstream)."""
    import time

    from epguides_api.main import settings as main_settings

    long_ago = time.time() - (main_settings.UPSTREAM_FRESHNESS_COLD_START_GRACE_SECONDS + 60)

    with (
        patch("epguides_api.main.probe_redis_round_trip", new=AsyncMock(return_value=(True, 1.0))),
        patch("epguides_api.main.get_upstream_last_success", new=AsyncMock(return_value=None)),
        patch("epguides_api.main._PROCESS_START_TIME", long_ago),
    ):
        response = client.get("/health/ready")

    assert response.status_code == 503
    data = response.json()
    assert data["status"] == "unready"
    assert data["overall_ok"] is False
    assert data["checks"]["upstream"]["status"] == "stale"
    assert "since startup" in data["checks"]["upstream"]["reason"]


@pytest.mark.asyncio
async def test_readiness_overall_ok_is_collision_proof_on_degraded_body():
    """The exact false-pass `overall_ok` exists to prevent, as a regression test.

    A *degraded* body still contains the raw substring ``"status": "ok"`` (the
    healthy upstream sub-check), so a substring/regex monitor asserting on it
    false-passes. ``overall_ok`` must (a) be False on that same body and (b)
    never appear inside nested check objects — that's what makes a regex on it
    collision-proof.
    """
    import time

    with (
        patch("epguides_api.main.probe_redis_round_trip", new=AsyncMock(return_value=(False, None))),
        patch("epguides_api.main.get_upstream_last_success", new=AsyncMock(return_value=time.time() - 60)),
    ):
        response = client.get("/health/ready")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "degraded"
    assert '"status":"ok"' in response.text.replace(" ", "")
    assert data["overall_ok"] is False
    assert all("overall_ok" not in check for check in data["checks"].values())


def test_readiness_listed_in_openapi():
    """The deep readiness endpoint is part of the documented public surface."""
    response = client.get("/openapi.json")
    assert response.status_code == 200
    assert "/health/ready" in response.json()["paths"]


@pytest.mark.asyncio
async def test_worker_retries_both_refreshes_after_transport_failure(caplog):
    import asyncio

    from epguides_api.main import _refresh_worker_caches

    failure = RuntimeError("transport is closed")
    with (
        patch(
            "epguides_api.main.refresh_search_catalogue", new_callable=AsyncMock, side_effect=[failure, []]
        ) as catalogue,
        patch("epguides_api.main.refresh_cache_age_gauges", new_callable=AsyncMock) as gauges,
        patch(
            "epguides_api.main.asyncio.sleep", new_callable=AsyncMock, side_effect=[None, asyncio.CancelledError]
        ) as sleep,
        pytest.raises(asyncio.CancelledError),
    ):
        await _refresh_worker_caches()
    assert catalogue.await_count == gauges.await_count == 2
    assert [call.args for call in sleep.await_args_list] == [(300,), (300,)]
    assert any(record.exc_info and record.exc_info[1] is failure for record in caplog.records)


@pytest.mark.asyncio
async def test_lifespan_cleans_up_when_serving_raises():
    from epguides_api.main import lifespan

    failure = ValueError("serving failed")
    with (
        patch("epguides_api.main._refresh_worker_caches", new_callable=AsyncMock),
        patch("epguides_api.main.mark_worker_dead") as mark_dead,
        patch("epguides_api.main.close_redis_pool", new_callable=AsyncMock) as close_pool,
        pytest.raises(ValueError, match="serving failed"),
    ):
        async with lifespan(app):
            raise failure
    mark_dead.assert_called_once()
    close_pool.assert_awaited_once()
