"""Personal Agent Protocol (Poppy) discovery document for the public MCP server."""

from typing import Final

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

PUBLIC_DOMAIN: Final = "epguides.frecar.no"
POPPY_PROTOCOL_VERSION: Final = "1.0"
MCP_REGISTRY_PUBLIC_KEY: Final = "JSIY8sgLE5FkQT6hU2SRSUiQ0/SgTMBy45nnJ0BlnOg="
MCP_REGISTRY_PROOF: Final = f"v=MCPv1; k=ed25519; p={MCP_REGISTRY_PUBLIC_KEY}"

router = APIRouter()


class PoppyOrganization(BaseModel):
    name: str
    domain: str


class PoppyApi(BaseModel):
    type: str
    url: str
    description: str


class PoppyDiscovery(BaseModel):
    protocol_version: str
    organization: PoppyOrganization
    apis: list[PoppyApi]


POPPY_DISCOVERY: Final = PoppyDiscovery(
    protocol_version=POPPY_PROTOCOL_VERSION,
    organization=PoppyOrganization(name="Epguides API", domain=PUBLIC_DOMAIN),
    apis=[
        PoppyApi(
            type="mcp",
            url=f"https://{PUBLIC_DOMAIN}/mcp",
            description=("Find TV shows, list the episodes of a season and look up when the next episode airs."),
        ),
        PoppyApi(
            type="openapi",
            url=f"https://{PUBLIC_DOMAIN}/openapi.json",
            description="REST API for TV show metadata, episodes, air dates and summaries.",
        ),
    ],
)


@router.get(
    "/.well-known/poppy.json",
    summary="Personal Agent Protocol discovery",
    response_model=PoppyDiscovery,
)
def poppy_discovery() -> PoppyDiscovery:
    return POPPY_DISCOVERY


@router.get("/.well-known/mcp-registry-auth", response_class=PlainTextResponse)
def mcp_registry_auth() -> PlainTextResponse:
    """Domain proof the MCP Registry reads before accepting a publish under this domain's namespace."""
    return PlainTextResponse(MCP_REGISTRY_PROOF)
