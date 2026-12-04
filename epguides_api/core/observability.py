"""
Optional observability wiring.

Everything in this module is disabled unless the deployment sets the
corresponding environment variables.
"""

import re
from typing import Any

from sentry_sdk.types import DataCollectionUserOptions

from epguides_api.core.config import settings

FILTERED = "[Filtered]"
SENSITIVE_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "api_key",
        "apikey",
        "auth",
        "credentials",
        "mysql_pwd",
        "privatekey",
        "private_key",
        "token",
        "access_token",
        "refresh_token",
        "ip_address",
        "session",
        "sessionid",
        "csrftoken",
        "x-api-key",
        "authorization",
        "cookie",
        "set-cookie",
    }
)


DATA_COLLECTION: DataCollectionUserOptions = {
    "user_info": False,
    "stack_frame_variables": False,
    "http_bodies": [],
    "cookies": {"mode": "off"},
    "url_query_params": {"mode": "allowlist", "terms": []},
    "graphql": {"document": False, "variables": False},
    "gen_ai": {"inputs": False, "outputs": False},
    "mcp": {"inputs": False, "outputs": False},
    "database_query_data": False,
}


def scrub_event_recursive(event: Any, hint: dict[str, Any]) -> Any:
    """Redact every sensitive key at any depth; sentry-sdk 3 has no recursive scrubber."""
    _scrub_in_place(event)
    return event


def _scrub_in_place(node: Any) -> None:
    if isinstance(node, dict):
        for key in list(node):
            if isinstance(key, str) and key.lower() in SENSITIVE_KEYS:
                node[key] = FILTERED
            elif isinstance(node[key], str):
                node[key] = scrub_url_credentials(node[key])
            else:
                _scrub_in_place(node[key])
    elif isinstance(node, list):
        for index, item in enumerate(node):
            if isinstance(item, str):
                node[index] = scrub_url_credentials(item)
            else:
                _scrub_in_place(item)


_URL_USERINFO = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s@]+@")
_URL_QUERY_SECRET = re.compile(
    r"(?P<key>[?&](?:token|access_token|refresh_token|api_key|apikey|key|secret|password|auth)=)[^&#\s]*",
    re.IGNORECASE,
)


def scrub_url_credentials(value: str) -> str:
    """Redact URL userinfo and secret-bearing query values."""
    redacted = _URL_USERINFO.sub(lambda m: f"{m.group('scheme')}{FILTERED}@", value)
    return _URL_QUERY_SECRET.sub(lambda m: f"{m.group('key')}{FILTERED}", redacted)


def _scrub_breadcrumb_value(node: Any) -> Any:
    if isinstance(node, str):
        return scrub_url_credentials(node)
    if isinstance(node, dict):
        return {key: _scrub_breadcrumb_value(item) for key, item in node.items()}
    if isinstance(node, list):
        return [_scrub_breadcrumb_value(item) for item in node]
    return node


def scrub_breadcrumb(crumb: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any]:
    """Strip URL credentials from breadcrumb messages and data."""
    message = crumb.get("message")
    if isinstance(message, str):
        crumb["message"] = scrub_url_credentials(message)
    if isinstance(crumb.get("data"), dict):
        crumb["data"] = _scrub_breadcrumb_value(crumb["data"])
    return crumb


def init_observability(release: str) -> None:
    """Initialise optional error tracking and tracing."""
    if not settings.SENTRY_DSN:
        return

    import sentry_sdk
    from sentry_sdk.integrations.fastapi import FastApiIntegration
    from sentry_sdk.integrations.httpx import HttpxIntegration
    from sentry_sdk.integrations.starlette import StarletteIntegration

    sentry_sdk.init(
        dsn=settings.SENTRY_DSN,
        traces_sample_rate=settings.SENTRY_TRACES_SAMPLE_RATE,
        profile_session_sample_rate=settings.SENTRY_PROFILES_SAMPLE_RATE,
        profile_lifecycle="trace",
        integrations=[
            FastApiIntegration(),
            StarletteIntegration(),
            HttpxIntegration(),
        ],
        trace_propagation_targets=["epguides.com", "api.tvmaze.com", "localhost"],
        release=release,
        environment=settings.SENTRY_ENVIRONMENT,
        before_send=scrub_event_recursive,
        before_breadcrumb=scrub_breadcrumb,
        data_collection=DATA_COLLECTION,
    )
