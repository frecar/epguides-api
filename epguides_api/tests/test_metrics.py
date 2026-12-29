"""Tests for prometheus metrics module."""

import os
import time
from typing import Any
from unittest.mock import patch

from prometheus_client import Histogram

from epguides_api.core.metrics import (
    CACHE_HITS,
    CACHE_MISSES,
    CACHE_OLDEST_ENTRY_AGE,
    INGEST_LAST_SUCCESS,
    INGEST_SOURCES,
    UPSTREAM_REQUESTS,
    UPSTREAM_RESPONSE_AGE,
    cache_type_from_key,
    init_ingest_freshness,
    mark_worker_dead,
    observe_upstream_response_age,
    record_cache_hit,
    record_cache_miss,
    record_ingest_success,
    record_upstream_request,
    render_metrics,
    update_cache_age_gauge,
)


def _histo_count(histogram: Histogram, **labels: Any) -> float:
    """Return the current observation count for a labeled histogram via collect()."""
    target_name = histogram._name + "_count"
    for metric in histogram.collect():
        for sample in metric.samples:
            if sample.name == target_name and all(sample.labels.get(k) == v for k, v in labels.items()):
                return sample.value
    return 0.0


class TestCacheTypeFromKey:
    """Resource-type extraction from cache keys."""

    def test_extracts_show_type(self) -> None:
        assert cache_type_from_key("show:bigbangtheory") == "show"

    def test_extracts_episodes_type(self) -> None:
        assert cache_type_from_key("episodes:dexter") == "episodes"

    def test_extracts_search_type(self) -> None:
        assert cache_type_from_key("search:walking-dead") == "search"

    def test_unknown_for_keys_without_colon(self) -> None:
        assert cache_type_from_key("standalone") == "unknown"

    def test_extracts_first_segment_only(self) -> None:
        assert cache_type_from_key("season:show_id:5") == "season"

    def test_empty_key_returns_unknown(self) -> None:
        assert cache_type_from_key("") == "unknown"


class TestRecordCacheHitMiss:
    """Counter increment helpers."""

    def test_hit_increments_typed_counter(self) -> None:
        before = CACHE_HITS.labels(type="show")._value.get()
        record_cache_hit("show:abc")
        after = CACHE_HITS.labels(type="show")._value.get()
        assert after == before + 1

    def test_miss_increments_typed_counter(self) -> None:
        before = CACHE_MISSES.labels(type="episodes")._value.get()
        record_cache_miss("episodes:xyz")
        after = CACHE_MISSES.labels(type="episodes")._value.get()
        assert after == before + 1

    def test_different_types_are_separate_series(self) -> None:
        before_show = CACHE_HITS.labels(type="show")._value.get()
        record_cache_hit("episodes:abc")
        after_show = CACHE_HITS.labels(type="show")._value.get()
        assert after_show == before_show, "Recording an episodes hit should not bump the show counter"

    def test_unknown_type_records_to_unknown_bucket(self) -> None:
        before = CACHE_HITS.labels(type="unknown")._value.get()
        record_cache_hit("no-colon-here")
        after = CACHE_HITS.labels(type="unknown")._value.get()
        assert after == before + 1


class TestRenderMetrics:
    """Prometheus exposition format rendering."""

    def test_returns_bytes_and_content_type(self) -> None:
        body, content_type = render_metrics()
        assert isinstance(body, bytes)
        assert isinstance(content_type, str)

    def test_includes_cache_hit_metric_name(self) -> None:
        record_cache_hit("show:test-render")
        body, _ = render_metrics()
        text = body.decode("utf-8")
        assert "epguides_cache_hits_total" in text

    def test_includes_cache_miss_metric_name(self) -> None:
        record_cache_miss("episodes:test-render-miss")
        body, _ = render_metrics()
        text = body.decode("utf-8")
        assert "epguides_cache_misses_total" in text

    def test_includes_type_label_in_exposition(self) -> None:
        record_cache_hit("uniqkey:test-label")
        body, _ = render_metrics()
        text = body.decode("utf-8")
        assert 'type="uniqkey"' in text


class TestMultiprocessMode:
    """Multi-worker mode is gated on PROMETHEUS_MULTIPROC_DIR being set.

    These tests verify the fallback behavior (env var unset → use default
    REGISTRY) and the gating logic. The actual multiprocess collection
    happens across real worker processes in production — covering that
    via unit tests would require spawning subprocesses, which is out of
    scope. The gating logic is what matters for correctness here.
    """

    def test_render_falls_back_to_default_registry_when_env_var_unset(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PROMETHEUS_MULTIPROC_DIR", None)
            body, content_type = render_metrics()
            assert isinstance(body, bytes)
            assert isinstance(content_type, str)
            assert "epguides_cache_hits_total" in body.decode("utf-8")

    def test_render_uses_multiprocess_collector_when_env_var_set(self, tmp_path) -> None:
        with patch.dict(os.environ, {"PROMETHEUS_MULTIPROC_DIR": str(tmp_path)}):
            body, content_type = render_metrics()
            assert isinstance(body, bytes)
            assert isinstance(content_type, str)

    def test_mark_worker_dead_noop_when_env_var_unset(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PROMETHEUS_MULTIPROC_DIR", None)
            mark_worker_dead(99999)

    def test_mark_worker_dead_invokes_multiprocess_cleanup(self, tmp_path) -> None:
        with patch.dict(os.environ, {"PROMETHEUS_MULTIPROC_DIR": str(tmp_path)}):
            with patch("epguides_api.core.metrics.multiprocess.mark_process_dead") as mock_mark:
                mark_worker_dead(12345)
                mock_mark.assert_called_once_with(12345)

    def test_ensure_multiproc_dir_creates_missing_path(self, tmp_path) -> None:
        """The directory used by prometheus_client's multiprocess collector
        must be created before any Counter mutation writes its .db file.
        `_ensure_multiproc_dir` is called on module import; this exercises
        the create-when-missing branch directly without re-importing
        (re-import would re-register Counters and fail with a duplicate-
        timeseries error)."""
        from epguides_api.core.metrics import _ensure_multiproc_dir

        target = tmp_path / "metrics_initdir"
        assert not target.exists()
        with patch.dict(os.environ, {"PROMETHEUS_MULTIPROC_DIR": str(target)}):
            _ensure_multiproc_dir()
            assert target.is_dir()

    def test_ensure_multiproc_dir_noop_when_env_unset(self) -> None:
        """No-op (no exception, no directory created) when the env var
        is unset. Called on every import even in single-worker mode."""
        from epguides_api.core.metrics import _ensure_multiproc_dir

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PROMETHEUS_MULTIPROC_DIR", None)
            _ensure_multiproc_dir()


class TestRecordUpstreamRequest:
    """Upstream request counter increments."""

    def test_success_increments_epguides_counter(self) -> None:
        before = UPSTREAM_REQUESTS.labels(source="epguides", outcome="success")._value.get()
        record_upstream_request("epguides", "success")
        after = UPSTREAM_REQUESTS.labels(source="epguides", outcome="success")._value.get()
        assert after == before + 1

    def test_timeout_increments_epguides_counter(self) -> None:
        before = UPSTREAM_REQUESTS.labels(source="epguides", outcome="timeout")._value.get()
        record_upstream_request("epguides", "timeout")
        after = UPSTREAM_REQUESTS.labels(source="epguides", outcome="timeout")._value.get()
        assert after == before + 1

    def test_http_error_increments_tvmaze_counter(self) -> None:
        before = UPSTREAM_REQUESTS.labels(source="tvmaze", outcome="http_error")._value.get()
        record_upstream_request("tvmaze", "http_error")
        after = UPSTREAM_REQUESTS.labels(source="tvmaze", outcome="http_error")._value.get()
        assert after == before + 1

    def test_parse_error_increments_epguides_counter(self) -> None:
        before = UPSTREAM_REQUESTS.labels(source="epguides", outcome="parse_error")._value.get()
        record_upstream_request("epguides", "parse_error")
        after = UPSTREAM_REQUESTS.labels(source="epguides", outcome="parse_error")._value.get()
        assert after == before + 1

    def test_different_sources_are_separate_series(self) -> None:
        before_epguides = UPSTREAM_REQUESTS.labels(source="epguides", outcome="success")._value.get()
        record_upstream_request("tvmaze", "success")
        after_epguides = UPSTREAM_REQUESTS.labels(source="epguides", outcome="success")._value.get()
        assert after_epguides == before_epguides, "tvmaze counter must not bump the epguides counter"


class TestObserveUpstreamResponseAge:
    """Upstream response age histogram observations."""

    def test_observe_increments_epguides_sample_count(self) -> None:
        before = _histo_count(UPSTREAM_RESPONSE_AGE, source="epguides")
        observe_upstream_response_age("epguides", 0.5)
        after = _histo_count(UPSTREAM_RESPONSE_AGE, source="epguides")
        assert after == before + 1

    def test_observe_increments_tvmaze_sample_count(self) -> None:
        before = _histo_count(UPSTREAM_RESPONSE_AGE, source="tvmaze")
        observe_upstream_response_age("tvmaze", 1.2)
        after = _histo_count(UPSTREAM_RESPONSE_AGE, source="tvmaze")
        assert after == before + 1

    def test_observe_adds_to_sum(self) -> None:
        before_sum = UPSTREAM_RESPONSE_AGE.labels(source="epguides")._sum.get()
        observe_upstream_response_age("epguides", 0.75)
        after_sum = UPSTREAM_RESPONSE_AGE.labels(source="epguides")._sum.get()
        assert abs(after_sum - before_sum - 0.75) < 1e-6

    def test_different_sources_are_separate_histograms(self) -> None:
        before_epguides = _histo_count(UPSTREAM_RESPONSE_AGE, source="epguides")
        observe_upstream_response_age("tvmaze", 0.3)
        after_epguides = _histo_count(UPSTREAM_RESPONSE_AGE, source="epguides")
        assert after_epguides == before_epguides


class TestUpstreamMetricsInExposition:
    """Upstream metric names appear in the /metrics exposition output."""

    def test_upstream_request_total_in_output(self) -> None:
        record_upstream_request("epguides", "success")
        body, _ = render_metrics()
        assert b"epguides_upstream_request_total" in body

    def test_upstream_response_age_in_output(self) -> None:
        observe_upstream_response_age("epguides", 0.1)
        body, _ = render_metrics()
        assert b"epguides_upstream_response_age_seconds" in body

    def test_source_label_in_output(self) -> None:
        record_upstream_request("tvmaze", "success")
        body, _ = render_metrics()
        assert b'source="tvmaze"' in body


class TestIngestFreshness:
    """Per-source ingest freshness heartbeat gauge."""

    def test_record_success_stamps_a_recent_timestamp(self) -> None:
        before = time.time()
        record_ingest_success("epguides")
        value = INGEST_LAST_SUCCESS.labels(source="epguides")._value.get()
        after = time.time()
        assert before <= value <= after

    def test_record_success_is_per_source(self) -> None:
        record_ingest_success("tvmaze")
        INGEST_LAST_SUCCESS.labels(source="epguides").set(1.0)
        record_ingest_success("tvmaze")
        assert INGEST_LAST_SUCCESS.labels(source="epguides")._value.get() == 1.0

    def test_success_outcome_updates_freshness_via_record_upstream_request(self) -> None:
        INGEST_LAST_SUCCESS.labels(source="epguides").set(1.0)
        before = time.time()
        record_upstream_request("epguides", "success")
        value = INGEST_LAST_SUCCESS.labels(source="epguides")._value.get()
        assert value >= before

    def test_non_success_outcome_does_not_update_freshness(self) -> None:
        INGEST_LAST_SUCCESS.labels(source="tvmaze").set(1.0)
        record_upstream_request("tvmaze", "timeout")
        assert INGEST_LAST_SUCCESS.labels(source="tvmaze")._value.get() == 1.0

    def test_init_seeds_all_sources(self) -> None:
        for source in INGEST_SOURCES:
            INGEST_LAST_SUCCESS.labels(source=source).set(12345.0)
        init_ingest_freshness()
        for source in INGEST_SOURCES:
            assert INGEST_LAST_SUCCESS.labels(source=source)._value.get() == 0.0

    def test_gauge_name_appears_in_exposition(self) -> None:
        record_ingest_success("epguides")
        body, _ = render_metrics()
        assert b"epguides_ingest_last_success_timestamp" in body

    def test_source_label_appears_in_exposition(self) -> None:
        record_ingest_success("tvmaze")
        body, _ = render_metrics()
        assert b'source="tvmaze"' in body


class TestCacheOldestEntryAge:
    """Tests for the cache-age gauge and its update helper."""

    def test_gauge_object_exists(self) -> None:
        assert CACHE_OLDEST_ENTRY_AGE is not None

    def test_update_sets_value_for_type(self) -> None:
        update_cache_age_gauge({"show": 3600.0})
        assert CACHE_OLDEST_ENTRY_AGE.labels(type="show")._value.get() == 3600.0

    def test_update_sets_multiple_types(self) -> None:
        update_cache_age_gauge({"episodes": 100.0, "seasons": 200.0})
        assert CACHE_OLDEST_ENTRY_AGE.labels(type="episodes")._value.get() == 100.0
        assert CACHE_OLDEST_ENTRY_AGE.labels(type="seasons")._value.get() == 200.0

    def test_update_empty_dict_is_noop(self) -> None:
        before = CACHE_OLDEST_ENTRY_AGE.labels(type="search")._value.get()
        update_cache_age_gauge({})
        assert CACHE_OLDEST_ENTRY_AGE.labels(type="search")._value.get() == before

    def test_gauge_name_appears_in_exposition(self) -> None:
        update_cache_age_gauge({"show": 7200.0})
        body, _ = render_metrics()
        assert b"epguides_cache_oldest_entry_age_seconds" in body

    def test_type_label_appears_in_exposition(self) -> None:
        update_cache_age_gauge({"episodes": 999.0})
        body, _ = render_metrics()
        assert b'type="episodes"' in body


def test_restricted_diagnostics_hide_stale_age_samples():
    from epguides_api.core.config import settings
    from epguides_api.core.metrics import mark_restricted_cache_age_unavailable, render_metrics

    mark_restricted_cache_age_unavailable()
    update_cache_age_gauge({"show": 7200.0})
    with patch.object(settings, "REDIS_RESTRICTED_DIAGNOSTICS", True):
        body, _ = render_metrics()
    assert b'epguides_cache_oldest_entry_age_seconds{type="show"}' not in body
    assert b"epguides_cache_age_diagnostics_enabled 0" in body


def test_restricted_diagnostics_filter_multiprocess_samples(tmp_path):
    from epguides_api.core.config import settings
    from epguides_api.core.metrics import mark_restricted_cache_age_unavailable, render_metrics

    mark_restricted_cache_age_unavailable()
    stale = b'epguides_cache_oldest_entry_age_seconds{type="show"} 600\nother_metric 1\n'
    with (
        patch.object(settings, "REDIS_RESTRICTED_DIAGNOSTICS", True),
        patch.dict(os.environ, {"PROMETHEUS_MULTIPROC_DIR": str(tmp_path)}),
        patch("epguides_api.core.metrics.multiprocess.MultiProcessCollector"),
        patch("epguides_api.core.metrics.generate_latest", return_value=stale),
    ):
        body, _ = render_metrics()
    assert b"epguides_cache_oldest_entry_age_seconds{" not in body
    assert b"other_metric 1" in body
    assert b"epguides_cache_age_diagnostics_enabled 0" in body


def test_restricted_diagnostics_render_live_snapshot_over_stale_multiprocess(tmp_path):
    from epguides_api.core.config import settings
    from epguides_api.core.metrics import (
        mark_restricted_cache_age_unavailable,
        render_metrics,
        set_restricted_cache_age_snapshot,
    )

    stale = (
        b"# HELP epguides_cache_oldest_entry_age_seconds old\n"
        b"# TYPE epguides_cache_oldest_entry_age_seconds gauge\n"
        b'epguides_cache_oldest_entry_age_seconds{type="show"} 99999\n'
        b"other_metric 1\n"
    )
    set_restricted_cache_age_snapshot({"show": 45.0, "shows": 1200.0})
    try:
        with (
            patch.object(settings, "REDIS_RESTRICTED_DIAGNOSTICS", True),
            patch.dict(os.environ, {"PROMETHEUS_MULTIPROC_DIR": str(tmp_path)}),
            patch("epguides_api.core.metrics.multiprocess.MultiProcessCollector"),
            patch("epguides_api.core.metrics.generate_latest", return_value=stale),
        ):
            body, _ = render_metrics()
        assert b'epguides_cache_oldest_entry_age_seconds{type="show"} 45.0' in body
        assert b'epguides_cache_oldest_entry_age_seconds{type="shows"} 1200.0' in body
        assert b"99999" not in body
        assert body.count(b"# TYPE epguides_cache_oldest_entry_age_seconds gauge") == 1
        assert b"epguides_cache_age_diagnostics_enabled 1" in body
        assert b'epguides_cache_age_diagnostics_mode{mode="restricted_index"} 1' in body

        set_restricted_cache_age_snapshot({})
        with patch.object(settings, "REDIS_RESTRICTED_DIAGNOSTICS", True):
            empty_body, _ = render_metrics()
        assert b"epguides_cache_oldest_entry_age_seconds{" not in empty_body
        assert b"epguides_cache_age_diagnostics_enabled 1" in empty_body
        assert b'epguides_cache_age_diagnostics_mode{mode="restricted_index"} 1' in empty_body
    finally:
        mark_restricted_cache_age_unavailable()

    default_body, _ = render_metrics()
    assert b'epguides_cache_age_diagnostics_mode{mode="scan"} 1' in default_body
