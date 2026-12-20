"""Human and agent landing surfaces: the HTML root page and a generated llms.txt."""

from collections.abc import Mapping
from html import escape
from typing import Any, Final

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from epguides_api.api.endpoints.discovery import PUBLIC_DOMAIN
from epguides_api.mcp.server import _TOOLS as MCP_TOOLS

DOCS_SITE_URL: Final = "https://epguides-api.readthedocs.io/"
PUBLIC_URL: Final = f"https://{PUBLIC_DOMAIN}"
HTML_MEDIA_TYPE: Final = "text/html"
JSON_MEDIA_TYPE: Final = "application/json"
EXAMPLE_SHOW: Final = "BreakingBad"

router = APIRouter()


def prefers_html(accept_header: str) -> bool:
    """True when text/html is acceptable and listed ahead of every JSON-capable type with an equal or lower q."""
    ranked: list[tuple[float, int, str]] = []
    for position, entry in enumerate(accept_header.split(",")):
        media_type, *parameters = (part.strip() for part in entry.split(";"))
        quality = 1.0
        for parameter in parameters:
            name, _, value = parameter.partition("=")
            if name.strip() == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0.0
        if media_type and quality > 0:
            ranked.append((-quality, position, media_type.lower()))
    for _, _, media_type in sorted(ranked):
        if media_type == HTML_MEDIA_TYPE:
            return True
        if media_type in {JSON_MEDIA_TYPE, "*/*", "application/*"}:
            return False
    return False


def _rest_endpoints(openapi: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    endpoints = []
    for path, operations in sorted(openapi["paths"].items()):
        for method, operation in operations.items():
            endpoints.append((method.upper(), path, str(operation.get("summary", "")).strip()))
    return endpoints


def render_llms_txt(openapi: Mapping[str, Any], tools: list[dict[str, Any]]) -> str:
    lines = [
        "# Epguides API",
        "",
        "> TV show metadata, episodes, air dates and summaries over REST and MCP. Read-only, no API key.",
        "",
        "## Interfaces",
        "",
        f"- [OpenAPI]({PUBLIC_URL}/openapi.json): machine-readable REST description",
        f"- [Interactive docs]({PUBLIC_URL}/docs): try the REST endpoints",
        f"- MCP endpoint: {PUBLIC_URL}/mcp (JSON-RPC 2.0 over HTTP POST, methods initialize, tools/list, tools/call)",
        f"- [Documentation]({DOCS_SITE_URL}): guides and configuration",
        "",
        "## REST endpoints",
        "",
    ]
    lines += [
        f"- {method} {path}: {summary}" if summary else f"- {method} {path}"
        for method, path, summary in _rest_endpoints(openapi)
    ]
    lines += ["", "## MCP tools", ""]
    lines += [f"- {tool['name']}: {tool['description']}" for tool in tools]
    lines += [
        "",
        "## Notes",
        "",
        "- Show data comes from epguides.com; link back to it when you cite episodes.",
        "- Responses are cached; do not poll faster than once a minute for the same show.",
        "",
    ]
    return "\n".join(lines)


def render_landing_html(openapi: Mapping[str, Any], tools: list[dict[str, Any]], version: str) -> str:
    example = f"{PUBLIC_URL}/shows/{EXAMPLE_SHOW}"
    tool_items = "".join(
        f"<li><code>{escape(tool['name'])}</code>: {escape(tool['description'])}</li>" for tool in tools
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Epguides API</title>"
        f'<link rel="canonical" href="{PUBLIC_URL}/">'
        "<style>body{font:16px/1.5 system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem}"
        "code,pre{background:#f2f2f2;padding:.1rem .3rem;border-radius:3px}pre{padding:.75rem;overflow:auto}</style>"
        "</head><body>"
        f"<h1>Epguides API <small>v{escape(version)}</small></h1>"
        "<p>TV show metadata, episodes, air dates and summaries over REST and MCP. Read-only, no API key.</p>"
        f"<h2>Try it</h2><pre>curl {escape(example)}</pre>"
        "<h2>Interfaces</h2><ul>"
        '<li><a href="/docs">Interactive REST docs</a> and <a href="/openapi.json">OpenAPI</a></li>'
        '<li>MCP: <code>POST /mcp</code> (JSON-RPC 2.0), see <a href="/mcp/health">MCP health</a></li>'
        '<li><a href="/llms.txt">llms.txt</a> for agents</li>'
        f'<li><a href="{DOCS_SITE_URL}">Documentation site</a></li></ul>'
        f"<h2>MCP tools</h2><ul>{tool_items}</ul>"
        f"<p>{len(_rest_endpoints(openapi))} REST operations are listed in the OpenAPI document.</p>"
        "</body></html>"
    )


@router.get("/llms.txt", include_in_schema=False, response_class=PlainTextResponse)
def llms_txt(request: Request) -> PlainTextResponse:
    return PlainTextResponse(render_llms_txt(request.app.openapi(), MCP_TOOLS))
