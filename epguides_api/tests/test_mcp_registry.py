"""The MCP Registry manifest, its domain proof and the transport behaviour registry clients rely on."""

import base64
import json
from pathlib import Path
from urllib.parse import urlparse

from fastapi.testclient import TestClient

from epguides_api.api.endpoints.discovery import PUBLIC_DOMAIN
from epguides_api.main import app

client = TestClient(app)
MANIFEST = json.loads((Path(__file__).parents[2] / "server.json").read_text(encoding="utf-8"))


def test_manifest_points_at_this_domain_and_a_served_route():
    namespace = ".".join(reversed(PUBLIC_DOMAIN.split(".")))
    assert MANIFEST["name"].startswith(f"{namespace}/")
    assert len(MANIFEST["description"]) <= 100
    (remote,) = MANIFEST["remotes"]
    assert urlparse(remote["url"]).netloc == PUBLIC_DOMAIN
    assert urlparse(remote["url"]).path in client.get("/openapi.json").json()["paths"]


def test_domain_proof_is_an_ed25519_public_key():
    response = client.get("/.well-known/mcp-registry-auth")
    assert response.status_code == 200
    version, algorithm, key = response.text.split("; ")
    assert (version, algorithm) == ("v=MCPv1", "k=ed25519")
    assert len(base64.b64decode(key.removeprefix("p="))) == 32


def test_notifications_are_accepted_without_a_body():
    response = client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert response.status_code == 202
    assert response.content == b""


def test_ping_answers_with_an_empty_result():
    response = client.post("/mcp", json={"jsonrpc": "2.0", "id": 7, "method": "ping"})
    assert response.json() == {"jsonrpc": "2.0", "id": 7, "result": {}}
