"""
Optional observability wiring.

Everything in this module is disabled unless the deployment sets the
corresponding environment variables.
"""

from typing import Any

from app.core.config import settings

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


def scrub_event_recursive(event: dict[str, Any], hint: dict[str, Any]) -> dict[str, Any]:
    """Redact every sensitive key at any depth; sentry-sdk 3 has no recursive scrubber."""
    _scrub_in_place(event)
    return event


def _scrub_in_place(node: Any) -> None:
    if isinstance(node, dict):
        for key in list(node):
            if isinstance(key, str) and key.lower() in SENSITIVE_KEYS:
                node[key] = FILTERED
            else:
                _scrub_in_place(node[key])
    elif isinstance(node, list):
        for item in node:
            _scrub_in_place(item)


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
        data_collection={
            "user_info": False,
            "stack_frame_variables": False,
            "http_bodies": [],
            "cookies": {"mode": "off"},
        },
    )
