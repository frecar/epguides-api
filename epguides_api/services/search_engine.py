"""Fuzzy TV show title search on OpenSearch with alias-swap rebuild and in-memory fallback.

The OpenSearch index is derived data built from the show catalogue source of truth.
``rebuild_shows_index`` populates a fresh versioned index and atomically swaps the
``<tenant>-shows`` alias, removing superseded backing indices after the swap succeeds.
When OpenSearch is unconfigured, cooling down, unreachable, or returns an error,
``search_shows_opensearch`` returns ``None`` so callers seamlessly fall back to the
in-memory substring search.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import ssl
import sys
import time
import uuid
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError
from redis.exceptions import RedisError

from epguides_api.core.cache import get_redis, release_cache_lock
from epguides_api.core.config import settings
from epguides_api.core.metrics import record_search_engine_fallback
from epguides_api.exceptions import EpguidesAPIException
from epguides_api.models.schemas import ShowSchema

logger = logging.getLogger(__name__)

ALIAS_SUFFIX = "shows"
BULK_BATCH_SIZE = 2000
REBUILD_TIMEOUT_SECONDS = 60.0
DEFAULT_SEARCH_LIMIT = 100
_SYNC_LOCK_KEY = "epguides:opensearch_sync:lock"
_SYNC_LOCK_TTL_SECONDS = 120

INDEX_BODY: dict[str, Any] = {
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": 0,
        "analysis": {
            "char_filter": {
                "strip_apostrophe": {
                    "type": "pattern_replace",
                    "pattern": "['\u2019`]",
                    "replacement": "",
                },
                "amp_to_and": {
                    "type": "mapping",
                    "mappings": ["& => and"],
                },
            },
            "filter": {
                "title_edge_ngram": {
                    "type": "edge_ngram",
                    "min_gram": 2,
                    "max_gram": 15,
                }
            },
            "analyzer": {
                "title_index": {
                    "type": "custom",
                    "char_filter": ["strip_apostrophe", "amp_to_and"],
                    "tokenizer": "standard",
                    "filter": ["lowercase", "asciifolding"],
                },
                "title_prefix": {
                    "type": "custom",
                    "char_filter": ["strip_apostrophe", "amp_to_and"],
                    "tokenizer": "standard",
                    "filter": ["lowercase", "asciifolding", "title_edge_ngram"],
                },
            },
        },
    },
    "mappings": {
        "dynamic": "strict",
        "properties": {
            "epguides_key": {"type": "keyword"},
            "title": {
                "type": "text",
                "analyzer": "title_index",
                "fields": {
                    "exact": {"type": "keyword", "normalizer": "lowercase"},
                    "prefix": {
                        "type": "text",
                        "analyzer": "title_prefix",
                        "search_analyzer": "title_index",
                    },
                },
            },
            "network": {"type": "keyword"},
            "country": {"type": "keyword"},
            "start_date": {"type": "keyword"},
            "end_date": {"type": "keyword"},
            "run_time_min": {"type": "integer"},
            "total_episodes": {"type": "integer"},
        },
    },
}


class SearchEngineError(EpguidesAPIException):
    """Base error for OpenSearch index management and queries."""


class SearchEngineNotConfiguredError(SearchEngineError):
    def __init__(self) -> None:
        super().__init__(
            "OpenSearch is not configured: set OPENSEARCH_URL and OPENSEARCH_TENANT "
            "(and OPENSEARCH_PASSWORD when authentication is enabled)."
        )


class SearchEngineRequestError(SearchEngineError):
    def __init__(self, method: str, path: str, detail: str) -> None:
        super().__init__(f"OpenSearch {method} {path} failed: {detail}. Check OPENSEARCH_URL, credentials, and TLS CA.")


class SearchIndexBuildIncompleteError(SearchEngineError):
    def __init__(self, index_name: str, indexed: int, expected: int) -> None:
        super().__init__(
            f"OpenSearch index {index_name!r} holds {indexed} documents, expected {expected}; "
            "alias was not swapped. Re-run epguides-reindex to retry."
        )


@dataclass(frozen=True)
class OpenSearchConfig:
    url: str
    tenant: str
    password: str | None = None
    ca_file: Path | None = None
    timeout_seconds: float = 1.5
    cooldown_seconds: float = 30.0

    @property
    def alias(self) -> str:
        return f"{self.tenant}-{ALIAS_SUFFIX}"


@dataclass(frozen=True)
class RebuildResult:
    alias: str
    index_name: str
    indexed_count: int
    removed_indices: tuple[str, ...]
    elapsed_ms: float


_cooldown_until: float = 0.0


def reset_search_engine_cooldown() -> None:
    """Clear the in-process OpenSearch failure cooldown (primarily for tests)."""
    global _cooldown_until
    _cooldown_until = 0.0


def get_opensearch_config() -> OpenSearchConfig | None:
    """Return validated OpenSearch runtime config, or None when OpenSearch is not configured."""
    url = (settings.OPENSEARCH_URL or "").strip().rstrip("/")
    tenant = (settings.OPENSEARCH_TENANT or "").strip()
    if not url or not tenant:
        return None
    return OpenSearchConfig(
        url=url,
        tenant=tenant,
        password=settings.OPENSEARCH_PASSWORD,
        ca_file=settings.OPENSEARCH_CA_FILE,
        timeout_seconds=settings.OPENSEARCH_TIMEOUT_SECONDS,
        cooldown_seconds=settings.OPENSEARCH_COOLDOWN_SECONDS,
    )


def _ssl_verify(ca_file: Path | None) -> ssl.SSLContext | bool:
    if ca_file is None:
        return True
    return ssl.create_default_context(cafile=str(ca_file))


def _auth(config: OpenSearchConfig) -> tuple[str, str] | None:
    if config.password:
        return (config.tenant, config.password)
    return None


def _build_title_search_body(query: str, limit: int = DEFAULT_SEARCH_LIMIT) -> dict[str, Any]:
    return {
        "size": limit,
        "query": {
            "bool": {
                "should": [
                    {"term": {"title.exact": {"value": query.lower(), "boost": 10.0}}},
                    {"match_phrase": {"title": {"query": query, "boost": 6.0}}},
                    {"match": {"title": {"query": query, "fuzziness": "AUTO", "prefix_length": 1, "boost": 3.0}}},
                    {"match": {"title.prefix": {"query": query, "boost": 1.5}}},
                ],
                "minimum_should_match": 1,
            }
        },
    }


def _deduplicate_shows(shows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for item in shows:
        key = str(item.get("epguides_key") or "").strip()
        title = str(item.get("title") or "").strip()
        if not key or not title or key in seen:
            continue
        seen.add(key)
        unique.append(
            {
                "epguides_key": key,
                "title": title,
                "network": item.get("network"),
                "country": item.get("country"),
                "start_date": item.get("start_date"),
                "end_date": item.get("end_date"),
                "run_time_min": item.get("run_time_min"),
                "total_episodes": item.get("total_episodes"),
            }
        )
    return unique


def _catalogue_fingerprint(unique_shows: list[dict[str, Any]]) -> str:
    """Stable digest of the indexed show keys and titles for change detection."""
    digest = hashlib.sha256()
    for doc in sorted(unique_shows, key=lambda item: item["epguides_key"]):
        digest.update(doc["epguides_key"].encode("utf-8"))
        digest.update(b"\x00")
        digest.update(doc["title"].encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()[:16]


def _index_body_with_fingerprint(fingerprint: str) -> dict[str, Any]:
    body = deepcopy(INDEX_BODY)
    body["mappings"]["_meta"] = {"catalogue_sha256": fingerprint}
    return body


async def search_shows_opensearch(query: str, limit: int = DEFAULT_SEARCH_LIMIT) -> list[ShowSchema] | None:
    """Query OpenSearch for fuzzy/ranked show titles; return None to trigger in-memory fallback."""
    global _cooldown_until

    config = get_opensearch_config()
    if config is None:
        return None

    now = time.monotonic()
    if now < _cooldown_until:
        record_search_engine_fallback("cooldown")
        return None

    path = f"/{config.alias}/_search"
    try:
        async with httpx.AsyncClient(
            base_url=config.url,
            auth=_auth(config),
            verify=_ssl_verify(config.ca_file),
            timeout=config.timeout_seconds,
        ) as client:
            response = await client.post(path, json=_build_title_search_body(query, limit=limit))
    except httpx.HTTPError as exc:
        _cooldown_until = time.monotonic() + config.cooldown_seconds
        record_search_engine_fallback("unreachable")
        logger.warning("OpenSearch query failed (%s); falling back to in-memory title search", exc)
        return None

    if response.status_code == 404:
        record_search_engine_fallback("index_not_built")
        logger.warning("OpenSearch alias %s not built yet; falling back to in-memory title search", config.alias)
        return None

    if response.status_code != 200:
        _cooldown_until = time.monotonic() + config.cooldown_seconds
        record_search_engine_fallback(f"http_{response.status_code}")
        logger.warning(
            "OpenSearch returned HTTP %d for %s; falling back to in-memory title search",
            response.status_code,
            path,
        )
        return None

    try:
        payload = response.json()
        hits = payload["hits"]["hits"]
        return [ShowSchema(**hit["_source"]) for hit in hits]
    except (ValueError, KeyError, TypeError, ValidationError) as exc:
        _cooldown_until = time.monotonic() + config.cooldown_seconds
        record_search_engine_fallback("malformed_response")
        logger.warning("OpenSearch returned malformed search payload (%s); falling back to in-memory search", exc)
        return None


async def _find_existing_alias_indices(client: httpx.AsyncClient, alias: str) -> list[str]:
    response = await client.get(f"/{alias}/_alias")
    if response.status_code == 404:
        return []
    if response.status_code != 200:
        raise SearchEngineRequestError("GET", f"/{alias}/_alias", f"HTTP {response.status_code}: {response.text[:200]}")
    data = response.json()
    return sorted(data.keys()) if isinstance(data, dict) else []


async def rebuild_shows_index(
    shows: list[dict[str, Any]] | None = None,
    *,
    config: OpenSearchConfig | None = None,
) -> RebuildResult:
    """Rebuild the show title index from source of truth and atomically swap the tenant alias."""
    resolved = config or get_opensearch_config()
    if resolved is None:
        raise SearchEngineNotConfiguredError

    if shows is None:
        from epguides_api.services import show_service

        shows = await show_service._get_all_shows_raw()

    unique_shows = _deduplicate_shows(shows)
    fingerprint = _catalogue_fingerprint(unique_shows)
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    new_index = f"{resolved.alias}-{stamp}-{uuid.uuid4().hex[:6]}"
    started = time.perf_counter()

    async with httpx.AsyncClient(
        base_url=resolved.url,
        auth=_auth(resolved),
        verify=_ssl_verify(resolved.ca_file),
        timeout=REBUILD_TIMEOUT_SECONDS,
    ) as client:
        create_resp = await client.put(f"/{new_index}", json=_index_body_with_fingerprint(fingerprint))
        if create_resp.status_code not in (200, 201):
            raise SearchEngineRequestError(
                "PUT", f"/{new_index}", f"HTTP {create_resp.status_code}: {create_resp.text[:200]}"
            )

        try:
            for offset in range(0, len(unique_shows), BULK_BATCH_SIZE):
                batch = unique_shows[offset : offset + BULK_BATCH_SIZE]
                lines: list[str] = []
                for doc in batch:
                    lines.append(json.dumps({"index": {"_index": new_index, "_id": doc["epguides_key"]}}))
                    lines.append(json.dumps(doc))
                bulk_resp = await client.post(
                    "/_bulk",
                    content="\n".join(lines) + "\n",
                    headers={"Content-Type": "application/x-ndjson"},
                )
                if bulk_resp.status_code != 200 or bulk_resp.json().get("errors"):
                    raise SearchEngineRequestError(
                        "POST", "/_bulk", f"HTTP {bulk_resp.status_code}: {bulk_resp.text[:200]}"
                    )

            refresh_resp = await client.post(f"/{new_index}/_refresh")
            if refresh_resp.status_code != 200:
                raise SearchEngineRequestError(
                    "POST", f"/{new_index}/_refresh", f"HTTP {refresh_resp.status_code}: {refresh_resp.text[:200]}"
                )

            count_resp = await client.get(f"/{new_index}/_count")
            if count_resp.status_code != 200:
                raise SearchEngineRequestError(
                    "GET", f"/{new_index}/_count", f"HTTP {count_resp.status_code}: {count_resp.text[:200]}"
                )
            indexed_count = int(count_resp.json().get("count", 0))
            if indexed_count != len(unique_shows):
                raise SearchIndexBuildIncompleteError(new_index, indexed_count, len(unique_shows))

            old_indices = [
                idx for idx in await _find_existing_alias_indices(client, resolved.alias) if idx != new_index
            ]
            actions: list[dict[str, Any]] = [{"remove": {"index": old, "alias": resolved.alias}} for old in old_indices]
            actions.append({"add": {"index": new_index, "alias": resolved.alias}})

            alias_resp = await client.post("/_aliases", json={"actions": actions})
            if alias_resp.status_code != 200:
                raise SearchEngineRequestError(
                    "POST", "/_aliases", f"HTTP {alias_resp.status_code}: {alias_resp.text[:200]}"
                )
        except Exception:
            with suppress(httpx.HTTPError):
                await client.delete(f"/{new_index}")
            raise

        removed: list[str] = []
        for old in old_indices:
            del_resp = await client.delete(f"/{old}")
            if del_resp.status_code in (200, 404):
                removed.append(old)
            else:
                logger.warning("Failed to remove old OpenSearch index %s (HTTP %d)", old, del_resp.status_code)

    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
    logger.info(
        "Rebuilt OpenSearch alias %s -> %s (%d docs, removed %d old indices, %.1f ms)",
        resolved.alias,
        new_index,
        indexed_count,
        len(removed),
        elapsed_ms,
    )
    return RebuildResult(
        alias=resolved.alias,
        index_name=new_index,
        indexed_count=indexed_count,
        removed_indices=tuple(removed),
        elapsed_ms=elapsed_ms,
    )


async def _current_alias_fingerprint(client: httpx.AsyncClient, alias: str) -> str | None:
    response = await client.get(f"/{alias}/_mapping")
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise SearchEngineRequestError(
            "GET", f"/{alias}/_mapping", f"HTTP {response.status_code}: {response.text[:200]}"
        )
    data = response.json()
    if not isinstance(data, dict) or not data:
        return None
    first = next(iter(data.values()))
    if not isinstance(first, dict):
        return None
    meta = first.get("mappings", {}).get("_meta", {})
    value = meta.get("catalogue_sha256") if isinstance(meta, dict) else None
    return value if isinstance(value, str) else None


async def _acquire_sync_lock() -> str | None:
    token = uuid.uuid4().hex
    try:
        redis = await get_redis()
        acquired = bool(await redis.set(_SYNC_LOCK_KEY, token, nx=True, ex=_SYNC_LOCK_TTL_SECONDS))
        return token if acquired else None
    except RedisError as exc:
        logger.warning("OpenSearch sync lock unavailable (%s); skipping rebuild this cycle", exc)
        return None


async def sync_opensearch_index() -> bool:
    """Rebuild the OpenSearch alias when configured and missing or behind the current show catalogue."""
    config = get_opensearch_config()
    if config is None:
        return False

    from epguides_api.services import show_service

    shows = await show_service._get_all_shows_raw()
    if not shows:
        return False
    expected_fingerprint = _catalogue_fingerprint(_deduplicate_shows(shows))

    try:
        async with httpx.AsyncClient(
            base_url=config.url,
            auth=_auth(config),
            verify=_ssl_verify(config.ca_file),
            timeout=config.timeout_seconds,
        ) as client:
            current = await _current_alias_fingerprint(client, config.alias)
        if current == expected_fingerprint:
            return False
        lock_token = await _acquire_sync_lock()
        if lock_token is None:
            return False
        try:
            await rebuild_shows_index(shows=shows, config=config)
        finally:
            await release_cache_lock(_SYNC_LOCK_KEY, lock_token)
        return True
    except (httpx.HTTPError, SearchEngineError) as exc:
        logger.warning("OpenSearch index sync skipped due to error: %s", exc)
        return False


def _build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        prog="epguides-reindex",
        description=(
            "Rebuild the OpenSearch show-title index from the epguides catalogue and atomically swap the alias."
        ),
        epilog=(
            "Example:\n"
            "  OPENSEARCH_URL=https://search.example.com:9200 OPENSEARCH_TENANT=epguides-prod "
            "OPENSEARCH_PASSWORD=... uv run epguides-reindex"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )


def cli(argv: list[str] | None = None) -> int:
    """CLI entry point for one-command OpenSearch show-title index rebuild."""
    _build_parser().parse_args(argv)
    try:
        result = asyncio.run(rebuild_shows_index())
    except SearchEngineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "alias": result.alias,
                "index": result.index_name,
                "indexed_count": result.indexed_count,
                "removed_indices": list(result.removed_indices),
                "elapsed_ms": result.elapsed_ms,
            }
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(cli())
