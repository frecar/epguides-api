"""Contract tests for the Personal Agent Protocol discovery document."""

from urllib.parse import urlparse

from fastapi.testclient import TestClient

from epguides_api.api.endpoints.discovery import PUBLIC_DOMAIN, PoppyDiscovery
from epguides_api.main import app

client = TestClient(app)


def test_poppy_document_matches_the_spec_shape():
    response = client.get("/.well-known/poppy.json")
    assert response.status_code == 200
    document = PoppyDiscovery.model_validate(response.json())
    assert document.protocol_version == "1.0"
    assert document.organization.domain == PUBLIC_DOMAIN
    assert "auth" not in response.json()


def test_every_listed_api_is_served_by_this_app():
    document = PoppyDiscovery.model_validate(client.get("/.well-known/poppy.json").json())
    served_paths = set(client.get("/openapi.json").json()["paths"]) | {"/openapi.json"}
    for api in document.apis:
        parsed = urlparse(api.url)
        assert parsed.netloc == PUBLIC_DOMAIN, api.url
        assert parsed.path in served_paths, f"{api.url} is not served: add the route or remove the entry"


def test_oauth_protected_resource_stays_absent():
    assert client.get("/.well-known/oauth-protected-resource").status_code == 404


def test_poppy_headers_are_accepted_but_not_required():
    headers = {"Poppy-Session": "opaque", "Poppy-Version": "1.0"}
    assert client.get("/.well-known/poppy.json", headers=headers).status_code == 200
    assert client.get("/health", headers=headers).status_code == 200
