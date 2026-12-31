"""A temporary, synthetic Personal Agent identity for one live check of Poppy Session verification.

Only public keys are served. Remove once the check has run.
"""

from typing import Final

from fastapi import APIRouter

ORIGIN: Final = "https://epguides.frecar.no"
CLIENT_ID: Final = f"{ORIGIN}/poppy-test/agent.json"
JWKS_URI: Final = f"{ORIGIN}/poppy-test/jwks.json"

AGENT_METADATA: Final[dict[str, object]] = {
    "client_id": CLIENT_ID,
    "client_name": "Poppy live check (test)",
    "jwks_uri": JWKS_URI,
    "redirect_uris": [f"{ORIGIN}/poppy-test/callback"],
    "token_endpoint_auth_method": "private_key_jwt",
}

AGENT_JWKS: Final[dict[str, list[dict[str, str]]]] = {
    "keys": [
        {
            "kty": "EC",
            "crv": "P-256",
            "x": "5CBnCZFl8XZsb5YE0NdabapWj-jBl21DYf8c64AyvsU",
            "y": "GWSyjYhjdQBlZ7qVdzayiXIW77nTLYv-0xbmCmWE19s",
            "kid": "SAJW1jOYY4YGd5NS",
            "alg": "ES256",
            "use": "sig",
        }
    ]
}

router = APIRouter(prefix="/poppy-test")


@router.get("/agent.json")
async def agent_metadata() -> dict[str, object]:
    return AGENT_METADATA


@router.get("/jwks.json")
async def agent_jwks() -> dict[str, list[dict[str, str]]]:
    return AGENT_JWKS
