import json
from unittest.mock import Mock, patch

import sentry_sdk
import sentry_sdk.transport as transport_mod
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sentry_sdk.transport import Transport

from epguides_api.core import observability


def test_observability_is_noop_without_sentry_dsn(monkeypatch):
    sentry_sdk_mock = Mock()
    monkeypatch.setattr(observability.settings, "SENTRY_DSN", None)

    with patch.dict("sys.modules", {"sentry_sdk": sentry_sdk_mock}):
        observability.init_observability(release="test-release")

    sentry_sdk_mock.init.assert_not_called()


def test_observability_initialises_sentry_when_configured(monkeypatch):
    sentry_sdk_mock = Mock()
    fastapi_mod = Mock()
    starlette_mod = Mock()
    httpx_mod = Mock()
    monkeypatch.setattr(observability.settings, "SENTRY_DSN", "https://example.invalid/1")
    monkeypatch.setattr(observability.settings, "SENTRY_TRACES_SAMPLE_RATE", 0.25)
    monkeypatch.setattr(observability.settings, "SENTRY_PROFILES_SAMPLE_RATE", 0.05)
    monkeypatch.setattr(observability.settings, "SENTRY_ENVIRONMENT", "test")

    with patch.dict(
        "sys.modules",
        {
            "sentry_sdk": sentry_sdk_mock,
            "sentry_sdk.integrations.fastapi": fastapi_mod,
            "sentry_sdk.integrations.starlette": starlette_mod,
            "sentry_sdk.integrations.httpx": httpx_mod,
        },
    ):
        observability.init_observability(release="test-release")

    fastapi_mod.FastApiIntegration.assert_called_once_with()
    starlette_mod.StarletteIntegration.assert_called_once_with()
    httpx_mod.HttpxIntegration.assert_called_once_with()
    sentry_sdk_mock.init.assert_called_once_with(
        dsn="https://example.invalid/1",
        traces_sample_rate=0.25,
        profile_session_sample_rate=0.05,
        profile_lifecycle="trace",
        integrations=[
            fastapi_mod.FastApiIntegration.return_value,
            starlette_mod.StarletteIntegration.return_value,
            httpx_mod.HttpxIntegration.return_value,
        ],
        trace_propagation_targets=["epguides.com", "api.tvmaze.com", "localhost"],
        release="test-release",
        environment="test",
        before_send=observability.scrub_event_recursive,
        before_breadcrumb=observability.scrub_breadcrumb,
        data_collection=observability.DATA_COLLECTION,
    )


class _CapturingTransport(Transport):
    """A real (non-mocked) Sentry transport that records envelopes in memory
    instead of sending them over the network, so a test can inspect the
    exact payload the SDK would have shipped to Sentry."""

    def __init__(self, options=None):
        super().__init__(options)
        self.envelopes = []

    def capture_envelope(self, envelope):
        self.envelopes.append(envelope)


def _frames_with_vars(envelopes):
    found = []
    for envelope in envelopes:
        for item in envelope.items:
            payload = item.payload.json
            if not payload or "exception" not in payload:
                continue
            for exc in payload["exception"]["values"]:
                for frame in exc.get("stacktrace", {}).get("frames", []):
                    if "vars" in frame:
                        found.append(frame)
    return found


def test_real_captured_event_has_no_frame_locals(monkeypatch):
    """End-to-end check using the real sentry_sdk (not mocked): run the
    actual init_observability() call, trigger a real exception with a
    sensitive-looking local variable, and inspect the literal event payload
    the SDK builds. This proves the *behavior* -- no `vars` block on any
    stack frame -- rather than just asserting a flag, which a downstream
    override could silently defeat.
    """
    monkeypatch.setattr(transport_mod, "HttpTransport", _CapturingTransport)
    monkeypatch.setattr(observability.settings, "SENTRY_DSN", "https://public@sentry.example.invalid/1")
    monkeypatch.setattr(observability.settings, "SENTRY_TRACES_SAMPLE_RATE", 0.0)
    monkeypatch.setattr(observability.settings, "SENTRY_PROFILES_SAMPLE_RATE", 0.0)
    monkeypatch.setattr(observability.settings, "SENTRY_ENVIRONMENT", "test")

    observability.init_observability(release="test-release")
    client = sentry_sdk.get_client()
    transport = client.transport
    assert isinstance(transport, _CapturingTransport)

    def _raises():
        api_token = "should-never-be-shipped-to-sentry"  # noqa: F841
        raise ValueError("boom")

    try:
        _raises()
    except ValueError:
        sentry_sdk.capture_exception()
    sentry_sdk.flush()

    assert transport.envelopes, "expected at least one captured envelope"
    leaked = _frames_with_vars(transport.envelopes)
    assert not leaked, f"frame locals leaked into the Sentry event: {leaked}"


def _extra_dicts(envelopes):
    """Return the `extra` sub-object of every captured exception event.

    Scoped to `extra` (not the whole payload) because unrelated fields --
    e.g. in-app stack frame source context -- legitimately echo nearby test
    source lines and would otherwise produce false positives when the
    secret marker also appears as a literal in this file.
    """
    found = []
    for envelope in envelopes:
        for item in envelope.items:
            payload = item.payload.json
            if not payload or "exception" not in payload:
                continue
            found.append(payload.get("extra", {}))
    return found


def test_real_captured_event_scrubs_nested_secrets(monkeypatch):
    """End-to-end check using the real sentry_sdk (not mocked): run the
    actual init_observability() call, capture a real exception with a
    denylisted key (`token`) nested one level down inside scope `extra`,
    and inspect the literal event payload the SDK builds. The SDK default
    scrubber (`recursive=False`) redacts denylisted keys only at the top
    level, so this nested shape ships in cleartext unless init passes a
    recursive scrubber. This proves the *behavior* -- the nested token is
    redacted -- rather than just asserting the init() option value, which
    a downstream override could silently defeat.
    """
    monkeypatch.setattr(transport_mod, "HttpTransport", _CapturingTransport)
    monkeypatch.setattr(observability.settings, "SENTRY_DSN", "https://public@sentry.example.invalid/1")
    monkeypatch.setattr(observability.settings, "SENTRY_TRACES_SAMPLE_RATE", 0.0)
    monkeypatch.setattr(observability.settings, "SENTRY_PROFILES_SAMPLE_RATE", 0.0)
    monkeypatch.setattr(observability.settings, "SENTRY_ENVIRONMENT", "test")

    observability.init_observability(release="test-release")
    client = sentry_sdk.get_client()
    transport = client.transport
    assert isinstance(transport, _CapturingTransport)

    secret_marker = "nested-token-should-be-scrubbed"
    with sentry_sdk.new_scope() as scope:
        scope.set_extra("payload", {"token": secret_marker})
        try:
            raise ValueError("boom")
        except ValueError:
            sentry_sdk.capture_exception()
    sentry_sdk.flush()

    assert transport.envelopes, "expected at least one captured envelope"
    extras = _extra_dicts(transport.envelopes)
    assert extras, "expected at least one captured event with an extra context"
    for extra in extras:
        assert secret_marker not in json.dumps(extra), (
            f"nested secret leaked into the Sentry event's extra context: {extra}"
        )
    assert any(e.get("payload", {}).get("token") == "[Filtered]" for e in extras), (
        f"expected the nested token to be scrubbed to '[Filtered]': {extras}"
    )


def _request_dicts(envelopes):
    """Return the `request` sub-object of every captured exception event.

    With max_request_body_size="never", the SDK still emits a request.data
    key, but as an empty string with a `_meta` annotation recording that it
    was stripped by config -- so "no leaked body" means the value is falsy,
    not that the key is absent. Scoped to `request` (not the whole payload)
    because unrelated fields -- e.g. in-app stack frame source context --
    legitimately echo nearby test source lines and would otherwise produce
    false positives unrelated to request-body capture.
    """
    found = []
    for envelope in envelopes:
        for item in envelope.items:
            payload = item.payload.json
            if not payload or "exception" not in payload:
                continue
            found.append(payload.get("request", {}))
    return found


def test_real_captured_event_has_no_request_body(monkeypatch):
    """End-to-end check using the real sentry_sdk (not mocked) and a real
    FastAPI request/response cycle: POST a JSON-RPC-shaped body to an
    endpoint that raises, and inspect the literal event payload the SDK
    builds. This proves the *behavior* -- no request body content in the
    captured event's request context, and the secret-looking marker in the
    posted body never appears there -- rather than just asserting the
    init() option value, which a downstream override could silently defeat.
    """
    monkeypatch.setattr(transport_mod, "HttpTransport", _CapturingTransport)
    monkeypatch.setattr(observability.settings, "SENTRY_DSN", "https://public@sentry.example.invalid/1")
    monkeypatch.setattr(observability.settings, "SENTRY_TRACES_SAMPLE_RATE", 0.0)
    monkeypatch.setattr(observability.settings, "SENTRY_PROFILES_SAMPLE_RATE", 0.0)
    monkeypatch.setattr(observability.settings, "SENTRY_ENVIRONMENT", "test")

    observability.init_observability(release="test-release")
    client = sentry_sdk.get_client()
    transport = client.transport
    assert isinstance(transport, _CapturingTransport)

    app = FastAPI()

    @app.post("/mcp")
    async def _mcp_stub(payload: dict):
        raise ValueError("boom")

    secret_marker = "should-never-be-shipped-to-sentry"
    http_client = TestClient(app, raise_server_exceptions=False)
    response = http_client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "search_shows", "params": {"query": secret_marker}},
    )
    assert response.status_code == 500
    sentry_sdk.flush()

    assert transport.envelopes, "expected at least one captured envelope"
    requests = _request_dicts(transport.envelopes)
    assert requests, "expected at least one captured event with a request context"
    for request in requests:
        assert not request.get("data"), f"request body data leaked into the Sentry event: {request}"
        assert secret_marker not in json.dumps(request), (
            f"request body marker leaked into the Sentry event's request context: {request}"
        )


def test_data_collection_has_every_category_off():
    config = observability.DATA_COLLECTION
    assert config["user_info"] is False
    assert config["stack_frame_variables"] is False
    assert config["http_bodies"] == []
    assert config["cookies"] == {"mode": "off"}
    assert config["url_query_params"] == {"mode": "allowlist", "terms": []}
    assert config["graphql"] == {"document": False, "variables": False}
    assert config["gen_ai"] == {"inputs": False, "outputs": False}
    assert config["mcp"] == {"inputs": False, "outputs": False}
    assert config["database_query_data"] is False


def test_breadcrumb_scrub_redacts_url_credentials():
    crumb = {
        "message": "GET https://user:pw@example.org/x?token=abc123&q=1",  # pragma: allowlist secret
        "data": {"url": "https://example.org/y?api_key=zzz", "nested": ["https://a:b@h/"]},
    }
    result = observability.scrub_breadcrumb(crumb, {})
    assert "pw" not in result["message"] and "abc123" not in result["message"]
    assert "q=1" in result["message"]
    assert "zzz" not in result["data"]["url"]
    assert "a:b" not in result["data"]["nested"][0]


def test_effective_resolved_config_is_off():
    from sentry_sdk.data_collection import _resolve

    resolved = _resolve(observability.DATA_COLLECTION)
    assert resolved["gen_ai"] == {"inputs": False, "outputs": False}
    assert resolved["mcp"] == {"inputs": False, "outputs": False}
    assert resolved["database_query_data"] is False
    assert resolved["user_info"] is False
    assert resolved["http_bodies"] == []


def test_event_scrub_redacts_url_credentials_in_strings():
    event = {
        "message": "failed https://user:pw@example.org/x?token=abc123",  # pragma: allowlist secret
        "request": {"url": "https://example.org/y?api_key=zzz"},
        "extra": {"urls": ["https://a:b@h/"]},
    }
    scrubbed = observability.scrub_event_recursive(event, {})
    dumped = json.dumps(scrubbed)
    for secret in ("user:pw", "abc123", "zzz", "a:b"):
        assert secret not in dumped
