from fastapi.testclient import TestClient

from epguides_api.main import app


def test_the_temporary_identity_names_itself_and_serves_only_public_keys() -> None:
    client = TestClient(app)

    agent = client.get("/poppy-test/agent.json").json()
    keys = client.get("/poppy-test/jwks.json").json()["keys"]

    assert agent["client_id"] == "https://epguides.frecar.no/poppy-test/agent.json"
    assert agent["jwks_uri"] == "https://epguides.frecar.no/poppy-test/jwks.json"
    assert [key["kid"] for key in keys] == ["SAJW1jOYY4YGd5NS"]
    assert all("d" not in key for key in keys)
