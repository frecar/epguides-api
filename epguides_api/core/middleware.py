"""
HTTP middleware for request/response logging, timing, security headers, and request ID tracking.

Provides detailed request logging with timing information for monitoring,
adds security headers to all responses, and generates a unique request ID
per request for traceability.
"""

import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger(__name__)


CLIENT_NAME_LIMIT = 60
_NAMED_CLIENT = re.compile(r"[\w.-]*(?:bot|crawl|spider|claude|gpt|perplexity|mcp|agent)[\w.-]*", re.IGNORECASE)


def client_product(user_agent: str) -> str:
    """The product name of the client: no version, address or free text."""
    named = _NAMED_CLIENT.search(user_agent)
    words = named.group(0) if named else re.split(r"[\s/]", user_agent.strip(), maxsplit=1)[0]
    return words[:CLIENT_NAME_LIMIT]


class RequestIDMiddleware(BaseHTTPMiddleware):
    """
    Middleware to generate a unique request ID for each request.

    - Generates a UUID4 hex string (32 chars) per request
    - Stores it in request.state.request_id for use by exception handlers
    - Adds X-Request-ID header to every response
    """

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Generate request ID and add to response headers."""
        request_id = uuid.uuid4().hex
        request.state.request_id = request_id

        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response


def get_request_id(request: Request) -> str:
    """Extract request ID from request state, with fallback."""
    return getattr(request.state, "request_id", "unknown")


SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "X-XSS-Protection": "0",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains; preload",
}

_DOCS_PATHS: tuple[str, ...] = ("/docs", "/redoc", "/docs/oauth2-redirect")
_DOCS_CSP = (
    "default-src 'none'; "
    "script-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
    "style-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; "
    "img-src 'self' https://fastapi.tiangolo.com data:; "
    "font-src 'self' https://cdn.jsdelivr.net data:; "
    "connect-src 'self'; "
    "frame-ancestors 'none'"
)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """
    Middleware to add security headers to all HTTP responses.

    Headers added:
    - X-Content-Type-Options: nosniff
    - X-Frame-Options: DENY
    - X-XSS-Protection: 0 (modern best practice - rely on CSP instead)
    - Referrer-Policy: strict-origin-when-cross-origin
    - Content-Security-Policy: default-src 'none'; frame-ancestors 'none'
    - Permissions-Policy: disallow camera, microphone, geolocation
    - Strict-Transport-Security: 2 years with includeSubDomains and preload
    """

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Add security headers to the response."""
        response = await call_next(request)
        for header, value in SECURITY_HEADERS.items():
            response.headers[header] = value
        if request.url.path in _DOCS_PATHS:
            response.headers["Content-Security-Policy"] = _DOCS_CSP
        return response


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """
    Middleware to log all HTTP requests and responses.

    Logs:
    - Request method, path, query params, client IP
    - Response status code and processing time
    - Adds X-Process-Time header to responses
    """

    async def dispatch(
        self,
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Process request and log details."""
        start_time = time.perf_counter()

        method = request.method
        path = request.url.path
        client_host = request.client.host if request.client else None

        logger.info(
            "Request: %s %s",
            method,
            path,
            extra={
                "method": method,
                "path": path,
                "query_params": dict(request.query_params),
                "client": client_host,
            },
        )

        try:
            response = await call_next(request)
            process_time = time.perf_counter() - start_time

            logger.info(
                "Response: %s %s - %d (%.3fs)",
                method,
                path,
                response.status_code,
                process_time,
                extra={
                    "method": method,
                    "path": path,
                    "status_code": response.status_code,
                    "client_product": client_product(request.headers.get("user-agent", "")),
                    "process_time_seconds": process_time,
                },
            )

            response.headers["X-Process-Time"] = f"{process_time:.3f}"
            return response

        except Exception as e:
            process_time = time.perf_counter() - start_time
            logger.error(
                "Request failed: %s %s (%.3fs) - %s",
                method,
                path,
                process_time,
                e,
                extra={
                    "method": method,
                    "path": path,
                    "error": str(e),
                    "process_time_seconds": process_time,
                },
                exc_info=True,
            )
            raise
