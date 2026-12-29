"""Unit tests for OpenSearch fuzzy title search, alias-swap rebuild, fallback, and CLI."""

from __future__ import annotations

import json
import ssl
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from epguides_api.services import search_engine, show_service


@pytest.fixture(autouse=True)
def _reset_cooldown():
    search_engine.reset_search_engine_cooldown()
    yield
    search_engine.reset_search_engine_cooldown()


def _mock_response(status_code: int, payload: object = None, text: str = "") -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.text = text or (json.dumps(payload) if payload is not None else "")
    if isinstance(payload, Exception):
        resp.json.side_effect = payload
    else:
        resp.json.return_value = payload
    return resp


def _mock_async_client(client_class: MagicMock) -> AsyncMock:
    client = AsyncMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client_class.return_value = client
    return client


def test_get_opensearch_config_requires_url_and_tenant():
    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", None),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
    ):
        assert search_engine.get_opensearch_config() is None

    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200/"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
        patch.object(search_engine.settings, "OPENSEARCH_PASSWORD", "secret"),
    ):
        cfg = search_engine.get_opensearch_config()
        assert cfg is not None
        assert cfg.url == "https://search.example.com:9200"
        assert cfg.alias == "epguides-prod-shows"
        assert search_engine._auth(cfg) == ("epguides-prod", "secret")


def test_ssl_verify_and_auth_defaults(tmp_path: Path):
    assert search_engine._ssl_verify(None) is True
    assert search_engine._auth(search_engine.OpenSearchConfig("https://x", "t", None)) is None

    ca = tmp_path / "ca.crt"
    ca.write_text("dummy", encoding="utf-8")
    with patch.object(ssl, "create_default_context", return_value="ctx") as mock_ctx:
        assert search_engine._ssl_verify(ca) == "ctx"
        mock_ctx.assert_called_once_with(cafile=str(ca))


def test_deduplicate_shows_drops_blanks_and_duplicates():
    rows = [
        {"epguides_key": "BreakingBad", "title": "Breaking Bad", "network": "AMC"},
        {"epguides_key": "BreakingBad", "title": "Breaking Bad Duplicate", "network": "AMC"},
        {"epguides_key": "", "title": "No Key"},
        {"epguides_key": "NoTitle", "title": "   "},
    ]
    result = search_engine._deduplicate_shows(rows)
    assert len(result) == 1
    assert result[0]["epguides_key"] == "BreakingBad"
    assert result[0]["title"] == "Breaking Bad"


@pytest.mark.asyncio
async def test_search_shows_opensearch_returns_none_when_unconfigured():
    with patch.object(search_engine.settings, "OPENSEARCH_URL", None):
        assert await search_engine.search_shows_opensearch("breaking") is None


@pytest.mark.asyncio
@patch("epguides_api.services.search_engine.httpx.AsyncClient")
async def test_search_shows_opensearch_returns_ranked_shows(mock_client_cls):
    client = _mock_async_client(mock_client_cls)
    client.post = AsyncMock(
        return_value=_mock_response(
            200,
            {
                "hits": {
                    "hits": [
                        {
                            "_source": {
                                "epguides_key": "BreakingBad",
                                "title": "Breaking Bad",
                                "network": "AMC",
                                "country": "US",
                            }
                        }
                    ]
                }
            },
        )
    )
    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
    ):
        results = await search_engine.search_shows_opensearch("Breking Bad")

    assert results is not None
    assert [s.epguides_key for s in results] == ["BreakingBad"]
    assert client.post.await_args.args[0] == "/epguides-prod-shows/_search"

    # Healthy zero-hit OpenSearch response returns [] (distinct from None fallback)
    client.post = AsyncMock(return_value=_mock_response(200, {"hits": {"hits": []}}))
    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
    ):
        assert await search_engine.search_shows_opensearch("nonexistentshowxyz") == []


@pytest.mark.asyncio
@patch("epguides_api.services.search_engine.record_search_engine_fallback")
@patch("epguides_api.services.search_engine.httpx.AsyncClient")
async def test_search_shows_opensearch_falls_back_and_cools_down_on_errors(mock_client_cls, mock_fallback):
    client = _mock_async_client(mock_client_cls)
    client.post = AsyncMock(side_effect=httpx.ConnectError("refused"))

    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
        patch.object(search_engine.settings, "OPENSEARCH_COOLDOWN_SECONDS", 60.0),
    ):
        assert await search_engine.search_shows_opensearch("breaking") is None
        # Second call during cooldown skips HTTP
        assert await search_engine.search_shows_opensearch("breaking") is None

    assert client.post.await_count == 1
    assert [c.args[0] for c in mock_fallback.call_args_list] == ["unreachable", "cooldown"]

    # 404 (index not built) logs and falls back WITHOUT activating cooldown
    search_engine.reset_search_engine_cooldown()
    client.post = AsyncMock(
        side_effect=[
            _mock_response(404, text="index_not_found_exception"),
            _mock_response(
                200,
                {"hits": {"hits": [{"_source": {"epguides_key": "BreakingBad", "title": "Breaking Bad"}}]}},
            ),
        ]
    )
    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
    ):
        assert await search_engine.search_shows_opensearch("breaking") is None
        recovered = await search_engine.search_shows_opensearch("breaking")
    assert recovered is not None and [s.epguides_key for s in recovered] == ["BreakingBad"]
    assert mock_fallback.call_args_list[-1].args[0] == "index_not_built"

    # Non-200 HTTP response triggers fallback
    search_engine.reset_search_engine_cooldown()
    client.post = AsyncMock(return_value=_mock_response(503, text="unavailable"))
    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
    ):
        assert await search_engine.search_shows_opensearch("breaking") is None
    assert mock_fallback.call_args_list[-1].args[0] == "http_503"

    # Malformed payload triggers fallback
    search_engine.reset_search_engine_cooldown()
    client.post = AsyncMock(return_value=_mock_response(200, {"unexpected": True}))
    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
    ):
        assert await search_engine.search_shows_opensearch("breaking") is None
    assert mock_fallback.call_args_list[-1].args[0] == "malformed_response"


@pytest.mark.asyncio
async def test_show_service_uses_opensearch_and_falls_back_to_in_memory():
    from epguides_api.models.schemas import create_show_schema

    os_hit = [create_show_schema(epguides_key="BreakingBad", title="Breaking Bad")]
    with patch("epguides_api.services.search_engine.search_shows_opensearch", AsyncMock(return_value=os_hit)):
        results = await show_service.search_shows_fast("Breking Bad")
    assert [s.epguides_key for s in results] == ["BreakingBad"]

    # When OpenSearch returns None (fallback), in-memory search serves matches
    with (
        patch("epguides_api.services.search_engine.search_shows_opensearch", AsyncMock(return_value=None)),
        patch.object(
            show_service,
            "_get_all_shows_raw",
            AsyncMock(return_value=[{"epguides_key": "BreakingBad", "title": "Breaking Bad"}]),
        ),
        patch.object(show_service, "_search_catalogue", None),
    ):
        fallback = await show_service.search_shows_fast("breaking")
    assert [s.epguides_key for s in fallback] == ["BreakingBad"]


@pytest.mark.asyncio
async def test_rebuild_shows_index_requires_config():
    with patch.object(search_engine.settings, "OPENSEARCH_URL", None):
        with pytest.raises(search_engine.SearchEngineNotConfiguredError, match="OPENSEARCH_URL"):
            await search_engine.rebuild_shows_index(shows=[])


@pytest.mark.asyncio
@patch("epguides_api.services.search_engine.httpx.AsyncClient")
async def test_rebuild_shows_index_swaps_alias_and_removes_old_indices(mock_client_cls):
    client = _mock_async_client(mock_client_cls)
    client.put = AsyncMock(return_value=_mock_response(200, {"acknowledged": True}))
    client.post = AsyncMock(
        side_effect=[
            _mock_response(200, {"errors": False}),  # _bulk
            _mock_response(200, {"_shards": {"successful": 1}}),  # _refresh
            _mock_response(200, {"acknowledged": True}),  # _aliases
        ]
    )
    client.get = AsyncMock(
        side_effect=[
            _mock_response(200, {"count": 2}),  # _count
            _mock_response(200, {"epguides-prod-shows-old1": {}, "epguides-prod-shows-old2": {}}),  # _alias
        ]
    )
    client.delete = AsyncMock(
        side_effect=[
            _mock_response(200, {"acknowledged": True}),
            _mock_response(500, text="busy"),
        ]
    )

    cfg = search_engine.OpenSearchConfig("https://search.example.com:9200", "epguides-prod", "pw")
    shows = [
        {"epguides_key": "BreakingBad", "title": "Breaking Bad"},
        {"epguides_key": "Severance", "title": "Severance"},
    ]
    result = await search_engine.rebuild_shows_index(shows=shows, config=cfg)

    assert result.alias == "epguides-prod-shows"
    assert result.index_name.startswith("epguides-prod-shows-")
    assert result.indexed_count == 2
    assert result.removed_indices == ("epguides-prod-shows-old1",)
    assert client.get.await_args_list[1].args == ("/epguides-prod-shows/_alias",)
    alias_payload = client.post.await_args_list[2].kwargs["json"]
    assert alias_payload["actions"] == [
        {"remove": {"index": "epguides-prod-shows-old1", "alias": "epguides-prod-shows"}},
        {"remove": {"index": "epguides-prod-shows-old2", "alias": "epguides-prod-shows"}},
        {"add": {"index": result.index_name, "alias": "epguides-prod-shows"}},
    ]


@pytest.mark.asyncio
@patch("epguides_api.services.search_engine.httpx.AsyncClient")
async def test_rebuild_shows_index_fetches_source_and_handles_missing_alias(mock_client_cls):
    client = _mock_async_client(mock_client_cls)
    client.put = AsyncMock(return_value=_mock_response(201, {"acknowledged": True}))
    client.post = AsyncMock(
        side_effect=[
            _mock_response(200, {"errors": False}),
            _mock_response(200, {}),
            _mock_response(200, {"acknowledged": True}),
        ]
    )
    client.get = AsyncMock(
        side_effect=[
            _mock_response(200, {"count": 1}),
            _mock_response(404, {"error": "alias missing"}),
        ]
    )
    cfg = search_engine.OpenSearchConfig("https://search.example.com:9200", "epguides-prod")
    with patch(
        "epguides_api.services.show_service._get_all_shows_raw",
        AsyncMock(return_value=[{"epguides_key": "Wire", "title": "The Wire"}]),
    ):
        result = await search_engine.rebuild_shows_index(config=cfg)

    assert result.indexed_count == 1
    assert result.removed_indices == ()


@pytest.mark.asyncio
@patch("epguides_api.services.search_engine.httpx.AsyncClient")
async def test_rebuild_shows_index_aborts_before_alias_swap_on_errors(mock_client_cls):
    cfg = search_engine.OpenSearchConfig("https://search.example.com:9200", "epguides-prod")
    shows = [{"epguides_key": "Wire", "title": "The Wire"}]

    # Create index failure
    client = _mock_async_client(mock_client_cls)
    client.put = AsyncMock(return_value=_mock_response(403, text="forbidden"))
    with pytest.raises(search_engine.SearchEngineRequestError, match="PUT"):
        await search_engine.rebuild_shows_index(shows=shows, config=cfg)

    # Bulk failure
    client.put = AsyncMock(return_value=_mock_response(200, {}))
    client.post = AsyncMock(return_value=_mock_response(200, {"errors": True}))
    with pytest.raises(search_engine.SearchEngineRequestError, match="_bulk"):
        await search_engine.rebuild_shows_index(shows=shows, config=cfg)

    # Refresh failure
    client.post = AsyncMock(side_effect=[_mock_response(200, {"errors": False}), _mock_response(500, text="err")])
    with pytest.raises(search_engine.SearchEngineRequestError, match="_refresh"):
        await search_engine.rebuild_shows_index(shows=shows, config=cfg)

    # Count HTTP failure
    client.post = AsyncMock(side_effect=[_mock_response(200, {"errors": False}), _mock_response(200, {})])
    client.get = AsyncMock(return_value=_mock_response(500, text="err"))
    with pytest.raises(search_engine.SearchEngineRequestError, match="_count"):
        await search_engine.rebuild_shows_index(shows=shows, config=cfg)

    # Count mismatch -> SearchIndexBuildIncompleteError, alias NEVER swapped, partial index deleted
    client.post = AsyncMock(side_effect=[_mock_response(200, {"errors": False}), _mock_response(200, {})])
    client.get = AsyncMock(return_value=_mock_response(200, {"count": 0}))
    client.delete = AsyncMock(return_value=_mock_response(200, {"acknowledged": True}))
    with pytest.raises(search_engine.SearchIndexBuildIncompleteError, match="alias was not swapped"):
        await search_engine.rebuild_shows_index(shows=shows, config=cfg)
    client.delete.assert_awaited_once()

    # Alias lookup failure
    client.post = AsyncMock(side_effect=[_mock_response(200, {"errors": False}), _mock_response(200, {})])
    client.get = AsyncMock(side_effect=[_mock_response(200, {"count": 1}), _mock_response(500, text="err")])
    with pytest.raises(search_engine.SearchEngineRequestError, match="_alias"):
        await search_engine.rebuild_shows_index(shows=shows, config=cfg)

    # Alias swap failure
    client.post = AsyncMock(
        side_effect=[
            _mock_response(200, {"errors": False}),
            _mock_response(200, {}),
            _mock_response(500, text="swap failed"),
        ]
    )
    client.get = AsyncMock(side_effect=[_mock_response(200, {"count": 1}), _mock_response(404, {})])
    with pytest.raises(search_engine.SearchEngineRequestError, match="_aliases"):
        await search_engine.rebuild_shows_index(shows=shows, config=cfg)


@pytest.mark.asyncio
@patch("epguides_api.services.search_engine.httpx.AsyncClient")
async def test_sync_opensearch_index_rebuilds_when_missing_or_stale(mock_client_cls):
    from redis.exceptions import ConnectionError as RedisConnectionError

    with patch.object(search_engine.settings, "OPENSEARCH_URL", None):
        assert await search_engine.sync_opensearch_index() is False

    shows = [{"epguides_key": "BreakingBad", "title": "Breaking Bad"}]
    expected_fp = search_engine._catalogue_fingerprint(search_engine._deduplicate_shows(shows))

    # Empty catalogue skips sync
    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
        patch.object(show_service, "_get_all_shows_raw", AsyncMock(return_value=[])),
    ):
        assert await search_engine.sync_opensearch_index() is False

    # Matching fingerprint skips rebuild
    client = _mock_async_client(mock_client_cls)
    client.get = AsyncMock(
        return_value=_mock_response(
            200,
            {"epguides-prod-shows-1": {"mappings": {"_meta": {"catalogue_sha256": expected_fp}}}},
        )
    )
    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
        patch.object(show_service, "_get_all_shows_raw", AsyncMock(return_value=shows)),
        patch.object(search_engine, "rebuild_shows_index", AsyncMock()) as mock_rebuild,
    ):
        assert await search_engine.sync_opensearch_index() is False
        mock_rebuild.assert_not_awaited()

    # Stale fingerprint triggers rebuild when lock is acquired (and skips when lock held)
    client.get = AsyncMock(
        return_value=_mock_response(
            200,
            {"epguides-prod-shows-1": {"mappings": {"_meta": {"catalogue_sha256": "outdated"}}}},
        )
    )
    mock_redis = AsyncMock()
    mock_redis.set.return_value = False
    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
        patch.object(show_service, "_get_all_shows_raw", AsyncMock(return_value=shows)),
        patch.object(search_engine, "get_redis", AsyncMock(return_value=mock_redis)),
        patch.object(search_engine, "rebuild_shows_index", AsyncMock()) as mock_rebuild,
    ):
        assert await search_engine.sync_opensearch_index() is False
        mock_rebuild.assert_not_awaited()

    # Redis unavailable skips rebuild rather than risking concurrent alias swaps
    client.get = AsyncMock(return_value=_mock_response(404, {"error": "missing"}))
    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
        patch.object(show_service, "_get_all_shows_raw", AsyncMock(return_value=shows)),
        patch.object(search_engine, "get_redis", AsyncMock(side_effect=RedisConnectionError("down"))),
        patch.object(search_engine, "rebuild_shows_index", AsyncMock()) as mock_rebuild,
    ):
        assert await search_engine.sync_opensearch_index() is False
        mock_rebuild.assert_not_awaited()

    # Missing alias (404) acquires token lock, rebuilds, and releases lock on both success and failure
    from epguides_api.core import cache

    mock_redis_ok = AsyncMock()
    mock_redis_ok.set.return_value = True
    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
        patch.object(show_service, "_get_all_shows_raw", AsyncMock(return_value=shows)),
        patch.object(search_engine, "get_redis", AsyncMock(return_value=mock_redis_ok)),
        patch.object(cache, "get_redis", AsyncMock(return_value=mock_redis_ok)),
        patch.object(search_engine, "rebuild_shows_index", AsyncMock()) as mock_rebuild,
    ):
        assert await search_engine.sync_opensearch_index() is True
        mock_rebuild.assert_awaited_once()
        mock_redis_ok.eval.assert_awaited_once()
        assert mock_redis_ok.eval.await_args.args[:3] == (
            cache._RELEASE_LOCK_SCRIPT,
            1,
            search_engine._SYNC_LOCK_KEY,
        )

    mock_redis_err = AsyncMock()
    mock_redis_err.set.return_value = True
    mock_redis_err.eval.side_effect = RedisConnectionError("release failed")
    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
        patch.object(show_service, "_get_all_shows_raw", AsyncMock(return_value=shows)),
        patch.object(search_engine, "get_redis", AsyncMock(return_value=mock_redis_err)),
        patch.object(cache, "get_redis", AsyncMock(return_value=mock_redis_err)),
        patch.object(
            search_engine,
            "rebuild_shows_index",
            AsyncMock(side_effect=search_engine.SearchEngineRequestError("POST", "/_bulk", "boom")),
        ),
    ):
        assert await search_engine.sync_opensearch_index() is False
        mock_redis_err.eval.assert_awaited_once()

    # Non-200 mapping error or connection error skips gracefully
    client.get = AsyncMock(return_value=_mock_response(500, text="err"))
    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
        patch.object(show_service, "_get_all_shows_raw", AsyncMock(return_value=shows)),
    ):
        assert await search_engine.sync_opensearch_index() is False

    # Empty or non-dict mapping payload returns None fingerprint
    client.get = AsyncMock(return_value=_mock_response(200, {}))
    assert await search_engine._current_alias_fingerprint(client, "alias") is None
    client.get = AsyncMock(return_value=_mock_response(200, {"idx": "not-a-dict"}))
    assert await search_engine._current_alias_fingerprint(client, "alias") is None

    client.get = AsyncMock(side_effect=httpx.ConnectError("down"))
    with (
        patch.object(search_engine.settings, "OPENSEARCH_URL", "https://search.example.com:9200"),
        patch.object(search_engine.settings, "OPENSEARCH_TENANT", "epguides-prod"),
        patch.object(show_service, "_get_all_shows_raw", AsyncMock(return_value=shows)),
    ):
        assert await search_engine.sync_opensearch_index() is False


def test_record_search_engine_fallback_increments_metric():
    from epguides_api.core.metrics import SEARCH_ENGINE_FALLBACKS, record_search_engine_fallback

    before = SEARCH_ENGINE_FALLBACKS.labels(reason="unreachable")._value.get()
    record_search_engine_fallback("unreachable")
    assert SEARCH_ENGINE_FALLBACKS.labels(reason="unreachable")._value.get() == before + 1


def test_cli_help_and_exit_codes(capsys):
    with pytest.raises(SystemExit) as excinfo:
        search_engine.cli(["--help"])
    assert excinfo.value.code == 0
    assert "Example:" in capsys.readouterr().out

    with patch.object(search_engine.settings, "OPENSEARCH_URL", None):
        assert search_engine.cli([]) == 1
    assert "OPENSEARCH_URL" in capsys.readouterr().err

    fake = search_engine.RebuildResult("epguides-shows", "epguides-shows-1", 10, (), 12.3)
    with patch.object(search_engine, "rebuild_shows_index", AsyncMock(return_value=fake)):
        assert search_engine.cli([]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["alias"] == "epguides-shows"
    assert out["indexed_count"] == 10
