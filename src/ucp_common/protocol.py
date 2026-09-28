"""UCP protocol constants for the Catalog capability.

Every URL here points at the official, versioned UCP publication so both
parties advertise exactly the same capability definitions.
"""

UCP_VERSION = "2026-08-25"

# MCP revision spoken by the MCP binding (JSON-RPC over streamable HTTP).
MCP_PROTOCOL_VERSION = "2025-06-18"

SHOPPING_SERVICE = "dev.ucp.shopping"
CATALOG_SEARCH = "dev.ucp.shopping.catalog.search"
CATALOG_LOOKUP = "dev.ucp.shopping.catalog.lookup"

_RELEASE = f"https://ucp.dev/{UCP_VERSION}"

SERVICE_SPEC_URL = f"{_RELEASE}/specification/overview"
REST_SCHEMA_URL = f"{_RELEASE}/services/shopping/rest.openapi.json"
MCP_SCHEMA_URL = f"{_RELEASE}/services/shopping/mcp.openrpc.json"


def catalog_capabilities() -> dict[str, list[dict]]:
    """Capability registry entries for Catalog Search and Catalog Lookup."""
    return {
        CATALOG_SEARCH: [
            {
                "version": UCP_VERSION,
                "spec": f"{_RELEASE}/specification/shopping/catalog/search",
                "schema": f"{_RELEASE}/schemas/shopping/catalog_search.json",
            }
        ],
        CATALOG_LOOKUP: [
            {
                "version": UCP_VERSION,
                "spec": f"{_RELEASE}/specification/shopping/catalog/lookup",
                "schema": f"{_RELEASE}/schemas/shopping/catalog_lookup.json",
            }
        ],
    }
