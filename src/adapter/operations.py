"""The catalog operations, shared by the REST and MCP bindings.

Each operation names the capability it requires and the SDK model its
request body must validate against. `run` performs negotiation, builds the
`ucp` response envelope and dispatches to the catalog.
"""

from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel
from ucp_sdk.models.schemas.shopping import catalog_lookup, catalog_search
from ucp_sdk.models.schemas.ucp import ResponseCatalogSchema

from ucp_common.protocol import CATALOG_LOOKUP, CATALOG_SEARCH

from .catalog import Catalog
from .negotiation import Negotiator


@dataclass(frozen=True)
class Operation:
    capability: str
    request_model: type[BaseModel]
    method: str
    """Name of the Catalog method implementing the operation."""


OPERATIONS = {
    "search_catalog": Operation(CATALOG_SEARCH, catalog_search.SearchRequest, "search"),
    "lookup_catalog": Operation(CATALOG_LOOKUP, catalog_lookup.LookupRequest, "lookup"),
    "get_product": Operation(CATALOG_LOOKUP, catalog_lookup.GetProductRequest, "get_product"),
}


def dump(model: BaseModel) -> dict[str, Any]:
    """Serialise an SDK model the way it appears on the wire."""
    return model.model_dump(mode="json", by_alias=True, exclude_none=True)


class Operations:
    def __init__(self, negotiator: Negotiator, catalog: Catalog, continue_url: str):
        self._negotiator = negotiator
        self._catalog = catalog
        self._continue_url = continue_url

    async def run(self, name: str, profile_url: str, request: BaseModel) -> dict[str, Any]:
        operation = OPERATIONS[name]
        negotiated = await self._negotiator.negotiate(profile_url)

        entry = negotiated.capabilities.get(operation.capability)
        if entry is None:
            # Capability negotiation failure is a business outcome (HTTP 200).
            return {
                "ucp": {"version": negotiated.version, "status": "error", "capabilities": {}},
                "messages": [
                    {
                        "type": "error",
                        "code": "capabilities_incompatible",
                        "content": f"{operation.capability} is not in the negotiated capabilities.",
                        "severity": "unrecoverable",
                    }
                ],
                "continue_url": self._continue_url,
            }

        # The response confirms the protocol version and the capability used.
        ucp = ResponseCatalogSchema(
            version=negotiated.version,
            capabilities={operation.capability: [{"version": entry["version"]}]},
        )
        response = await getattr(self._catalog, operation.method)(request, ucp)
        return dump(response)
