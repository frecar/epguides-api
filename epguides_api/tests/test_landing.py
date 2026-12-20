"""Content negotiation on / and the generated llms.txt."""

import pytest
from fastapi.testclient import TestClient

from epguides_api.api.endpoints.landing import MCP_TOOLS, prefers_html
from epguides_api.main import app

client = TestClient(app)
BROWSER_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


@pytest.mark.parametrize(
    ("accept", "expected"),
    [
        (BROWSER_ACCEPT, True),
        ("text/html", True),
        ("*/*", False),
        ("", False),
        ("application/json", False),
        ("application/json, text/html", False),
        ("text/html;q=0.5, application/json", False),
        ("text/html;q=0", False),
        ("text/html;q=oops", False),
    ],
)
def test_prefers_html_follows_accept_ranking(accept: str, expected: bool) -> None:
    assert prefers_html(accept) is expected


def test_root_serves_the_landing_page_to_browsers() -> None:
    response = client.get("/", headers={"Accept": BROWSER_ACCEPT})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Accept" in response.headers["vary"]
    assert "<title>Epguides API</title>" in response.text
    assert 'href="/llms.txt"' in response.text
    assert all(tool["name"] in response.text for tool in MCP_TOOLS)


def test_root_keeps_the_json_status_for_other_clients() -> None:
    for headers in ({}, {"Accept": "application/json"}):
        response = client.get("/", headers=headers)

        assert response.status_code == 200
        assert "Accept" in response.headers["vary"]
        assert response.json()["status"] == "ok"
        assert response.json()["docs_url"] == "/docs"


def test_llms_txt_is_plain_text_generated_from_the_app() -> None:
    response = client.get("/llms.txt")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    body = response.text
    assert body.startswith("# Epguides API")
    for path in app.openapi()["paths"]:
        assert path in body, f"{path} is served but missing from llms.txt"
    for tool in MCP_TOOLS:
        assert f"- {tool['name']}: {tool['description']}" in body


def test_llms_txt_names_only_the_public_origin() -> None:
    body = client.get("/llms.txt").text

    assert "https://epguides.frecar.no/mcp" in body
    assert "carlsen" not in body
