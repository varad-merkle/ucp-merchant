"""Catalog MCP binding: JSON-RPC 2.0 over HTTP POST.

Supported methods: initialize, ping, tools/list, tools/call and notifications.
Tools: search_catalog, lookup_catalog, get_product. Every call carries
`arguments = {"meta": {"ucp-agent": {"profile": ...}}, "catalog": {...}}`.

Business outcomes are successful results whose `structuredContent` holds the
UCP response; transport problems are JSON-RPC errors.
"""

import json
import logging
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from ucp_common.protocol import MCP_PROTOCOL_VERSION

from .catalog import CatalogRequestError
from .negotiation import MCP_ERROR_CODE, NegotiationError, profile_from_meta
from .operations import OPERATIONS
from .store import StoreError

router = APIRouter()

SUPPORTED_MCP_VERSIONS = {"2025-03-26", "2025-06-18", "2025-11-25"}

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602
SERVER_ERROR, INTERNAL_ERROR = -32000, -32603
RETRY_AFTER_SECONDS = 30

logger = logging.getLogger(__name__)

# The `meta` parameter as defined by the UCP shopping OpenRPC document.
_META_SCHEMA = {
    "type": "object",
    "description": "Request metadata.",
    "required": ["ucp-agent"],
    "additionalProperties": True,
    "properties": {
        "ucp-agent": {
            "type": "object",
            "required": ["profile"],
            "properties": {"profile": {"type": "string", "format": "uri"}},
        }
    },
}

_DESCRIPTIONS = {
    "search_catalog": "Search for products using query text, filters, and pagination.",
    "lookup_catalog": "Batch lookup of products or variants by identifier.",
    "get_product": "Retrieve complete product detail by identifier with optional option selection.",
}


def _tool(name: str) -> dict[str, Any]:
    catalog_schema = OPERATIONS[name].request_model.model_json_schema()
    definitions = catalog_schema.pop("$defs", {})  # hoisted so "#/$defs/..." refs resolve
    return {
        "name": name,
        "description": _DESCRIPTIONS[name],
        "inputSchema": {
            "type": "object",
            "properties": {"meta": _META_SCHEMA, "catalog": catalog_schema},
            "required": ["meta", "catalog"],
            "$defs": definitions,
        },
    }


TOOLS = [_tool(name) for name in OPERATIONS]


def _result(request_id: Any, result: dict) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": result})


def _error(
    request_id: Any, code: int, message: str, data: dict | None = None, http_status: int = 200
) -> JSONResponse:
    """For MCP over HTTP the HTTP status is the primary signal, the JSON-RPC code secondary."""
    error: dict[str, Any] = {"code": code, "message": message}
    if data:
        error["data"] = data
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "error": error}, status_code=http_status)


@router.post("/mcp", summary="MCP (JSON-RPC 2.0) endpoint")
async def mcp_endpoint(request: Request) -> Response:
    try:
        message = await request.json()
    except ValueError:
        return _error(None, PARSE_ERROR, "Parse error")
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(None, INVALID_REQUEST, "Invalid Request")

    method, request_id = message.get("method"), message.get("id")
    params = message.get("params") or {}

    if not isinstance(method, str):
        return _error(request_id, INVALID_REQUEST, "Invalid Request")
    if request_id is None:  # notification (e.g. notifications/initialized)
        return Response(status_code=202)
    if not isinstance(params, dict):
        return _error(request_id, INVALID_PARAMS, "Invalid params")

    if method == "initialize":
        requested = params.get("protocolVersion")
        return _result(
            request_id,
            {
                "protocolVersion": requested if requested in SUPPORTED_MCP_VERSIONS else MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": request.app.title, "version": request.app.version},
            },
        )
    if method == "ping":
        return _result(request_id, {})
    if method == "tools/list":
        return _result(request_id, {"tools": TOOLS})
    if method == "tools/call":
        return await _call_tool(request, request_id, params)
    return _error(request_id, METHOD_NOT_FOUND, f"Method not found: {method}")


async def _call_tool(request: Request, request_id: Any, params: dict) -> JSONResponse:
    name = params.get("name")
    arguments = params.get("arguments") or {}
    if name not in OPERATIONS:
        return _error(request_id, INVALID_PARAMS, f"Unknown tool: {name}")
    if not isinstance(arguments, dict):
        return _error(request_id, INVALID_PARAMS, "Tool arguments must be an object")

    try:
        profile_url = profile_from_meta(arguments.get("meta"))
        catalog_request = OPERATIONS[name].request_model.model_validate(arguments.get("catalog"))
    except NegotiationError as exc:
        return _discovery_error(request, request_id, exc)
    except ValidationError as exc:
        errors = exc.errors(include_url=False, include_context=False)
        return _error(request_id, INVALID_PARAMS, "Invalid params", {"errors": errors})

    try:
        body = await request.app.state.operations.run(name, profile_url, catalog_request)
    except NegotiationError as exc:
        return _discovery_error(request, request_id, exc)
    except CatalogRequestError as exc:
        return _error(request_id, INVALID_PARAMS, exc.content, {"code": exc.code})
    except StoreError as exc:
        data = {"content": str(exc), "retry_after": RETRY_AFTER_SECONDS}
        return _error(request_id, SERVER_ERROR, "Store temporarily unavailable", data, http_status=503)
    except Exception:
        logger.exception("tools/call %s failed", name)
        return _error(request_id, INTERNAL_ERROR, "Internal error", http_status=500)

    return _result(
        request_id,
        {
            "structuredContent": body,
            # Serialised copy for MCP clients that only read text content.
            "content": [{"type": "text", "text": json.dumps(body)}],
            "isError": False,
        },
    )


def _discovery_error(request: Request, request_id: Any, exc: NegotiationError) -> JSONResponse:
    data = {"code": exc.code, "content": exc.content, "continue_url": request.app.state.continue_url}
    return _error(request_id, MCP_ERROR_CODE, "UCP discovery failed", data, http_status=exc.http_status)
