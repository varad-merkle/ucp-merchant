"""Platform-side UCP client for the Catalog capability.

discover()  fetch /.well-known/ucp, validate it, select the protocol version,
            verify namespace bindings and intersect capabilities.
call()      invoke a catalog operation over the REST or MCP binding and
            validate the response against the official UCP SDK models.
"""

import json
import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError
from ucp_sdk.models.schemas.common.types.error_response import ErrorResponse
from ucp_sdk.models.schemas.profile import BusinessSchema as BusinessProfile
from ucp_sdk.models.schemas.shopping import catalog_lookup, catalog_search

from ucp_common.negotiation import bound_capabilities, intersect_capabilities
from ucp_common.profiles import ProfileCache, ProfileFetchError
from ucp_common.protocol import (
    CATALOG_LOOKUP,
    CATALOG_SEARCH,
    MCP_PROTOCOL_VERSION,
    SHOPPING_SERVICE,
    UCP_VERSION,
    catalog_capabilities,
)

from .exchanges import ExchangeLog

# operation -> (required capability, REST path, success response model)
OPERATIONS: dict[str, tuple[str, str, type[BaseModel]]] = {
    "search_catalog": (CATALOG_SEARCH, "/catalog/search", catalog_search.SearchResponse),
    "lookup_catalog": (CATALOG_LOOKUP, "/catalog/lookup", catalog_lookup.LookupResponse),
    "get_product": (CATALOG_LOOKUP, "/catalog/product", catalog_lookup.GetProductResponse),
}


class MerchantError(Exception):
    """The merchant could not be used; `status` is the HTTP status to report."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass(frozen=True)
class Merchant:
    origin: str
    version: str
    capabilities: dict[str, dict]
    """Negotiated capabilities: name -> business entry."""
    endpoints: dict[str, str]
    """Transport ("rest" / "mcp") -> endpoint of the dev.ucp.shopping service."""


def _dump(model: BaseModel) -> dict[str, Any]:
    return model.model_dump(mode="json", by_alias=True, exclude_none=True)


class UcpClient:
    def __init__(self, http: httpx.AsyncClient, profiles: ProfileCache, agent_profile: str, log: ExchangeLog):
        self._http = http
        self._profiles = profiles
        self._agent_profile = agent_profile
        self._log = log

    # ---------------------------------------------------------------- discovery

    async def discover(self, origin: str) -> Merchant:
        profile = await self._load_profile(f"{origin}/.well-known/ucp")
        profile = await self._select_version(profile)

        declared = {
            name: [_dump(entry) for entry in entries]
            for name, entries in (profile.ucp.capabilities or {}).items()
        }
        capabilities = intersect_capabilities(bound_capabilities(declared), catalog_capabilities())

        endpoints = {}
        for service in profile.ucp.services.get(SHOPPING_SERVICE, []):
            if service.version == profile.ucp.version and service.transport in ("rest", "mcp"):
                endpoints.setdefault(service.transport, str(service.endpoint).rstrip("/"))
        return Merchant(origin, profile.ucp.version, capabilities, endpoints)

    async def _load_profile(self, url: str) -> BusinessProfile:
        entry = None if self._profiles.is_fresh(url) else self._log.start("discovery", "GET", url, {})
        try:
            document = await self._profiles.get(url)
        except ProfileFetchError as exc:
            if entry:
                self._log.finish(entry, 0, error=f"{exc.code}: {exc.content}")
            raise MerchantError(502, f"Merchant discovery failed ({exc.code}): {exc.content}") from exc
        if entry:
            self._log.finish(entry, 200, document)
        try:
            return BusinessProfile.model_validate(document)
        except ValidationError as exc:
            raise MerchantError(502, f"Merchant profile violates the UCP schema: {exc.error_count()} error(s)") from exc

    async def _select_version(self, profile: BusinessProfile) -> BusinessProfile:
        """Use the current profile, or the linked profile for our protocol version."""
        if profile.ucp.version == UCP_VERSION:
            return profile
        linked = (profile.ucp.supported_versions or {}).get(UCP_VERSION)
        if linked is None:
            raise MerchantError(
                502, f"Merchant does not support UCP {UCP_VERSION} (it implements {profile.ucp.version})"
            )
        leaf = await self._load_profile(str(linked))
        if leaf.ucp.version != UCP_VERSION or leaf.ucp.supported_versions:
            # A version-specific profile is a leaf: its version must match, and it
            # must not itself declare supported_versions.
            raise MerchantError(502, "Merchant's version-specific profile is invalid")
        return leaf

    # -------------------------------------------------------------------- calls

    async def call(self, merchant: Merchant, operation: str, payload: dict, transport: str) -> dict:
        capability, path, response_model = OPERATIONS[operation]
        if capability not in merchant.capabilities:
            raise MerchantError(409, f"Merchant and platform did not negotiate {capability}")
        endpoint = merchant.endpoints.get(transport)
        if endpoint is None:
            raise MerchantError(409, f"Merchant does not offer the {transport} transport")

        if transport == "rest":
            body = await self._call_rest(capability, f"{endpoint}{path}", payload)
        else:
            body = await self._call_mcp(capability, endpoint, operation, payload)

        # Validate the response against the official schema models.
        is_error = isinstance(body.get("ucp"), dict) and body["ucp"].get("status") == "error"
        try:
            (ErrorResponse if is_error else response_model).model_validate(body)
        except ValidationError as exc:
            detail = f"Merchant response violates the UCP schema: {exc.error_count()} error(s)"
            raise MerchantError(502, detail) from exc
        return body

    async def _call_rest(self, capability: str, url: str, payload: dict) -> dict:
        headers = {
            "UCP-Agent": f'profile="{self._agent_profile}"',
            "Request-Id": str(uuid.uuid4()),
            "Accept": "application/json",
        }
        entry = self._log.start(capability, "POST", url, headers, payload)
        try:
            response = await self._http.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            self._log.finish(entry, 0, error=str(exc))
            raise MerchantError(502, f"Merchant unreachable: {exc}") from exc
        try:
            body = _json(response)
        finally:
            self._log.finish(entry, response.status_code, _safe_json(response))
        if response.status_code != 200:
            raise MerchantError(
                502, f"Merchant error {response.status_code} ({body.get('code')}): {body.get('content')}"
            )
        return body

    async def _call_mcp(self, capability: str, endpoint: str, tool: str, payload: dict) -> dict:
        """initialize -> notifications/initialized -> tools/call."""
        headers = {"Accept": "application/json, text/event-stream"}
        init = await self._rpc(
            "mcp",
            endpoint,
            headers,
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "ucp-platform-service", "version": "0.1.0"},
            },
        )
        headers["MCP-Protocol-Version"] = init["result"].get("protocolVersion", MCP_PROTOCOL_VERSION)
        if "mcp-session-id" in init["headers"]:
            headers["Mcp-Session-Id"] = init["headers"]["mcp-session-id"]
        await self._rpc("mcp", endpoint, headers, "notifications/initialized", None, notification=True)

        reply = await self._rpc(
            capability,
            endpoint,
            headers,
            "tools/call",
            {
                "name": tool,
                "arguments": {"meta": {"ucp-agent": {"profile": self._agent_profile}}, "catalog": payload},
            },
        )
        result = reply["result"]
        texts = [item.get("text", "") for item in result.get("content") or [] if item.get("type") == "text"]
        if result.get("isError"):
            raise MerchantError(502, f"Merchant tool error: {' '.join(texts) or 'no details'}")
        if isinstance(result.get("structuredContent"), dict):
            return result["structuredContent"]
        for text in texts:  # fallback: serialised JSON text content
            try:
                body = json.loads(text)
            except ValueError:
                continue
            if isinstance(body, dict):
                return body
        raise MerchantError(502, "Merchant MCP result carried no structured content")

    async def _rpc(
        self, capability: str, endpoint: str, headers: dict, method: str, params, notification: bool = False
    ) -> dict:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params
        if not notification:
            message["id"] = str(uuid.uuid4())
        entry = self._log.start(capability, f"MCP {method}", endpoint, headers, message)
        try:
            response = await self._http.post(endpoint, json=message, headers=headers)
        except httpx.HTTPError as exc:
            self._log.finish(entry, 0, error=str(exc))
            raise MerchantError(502, f"Merchant unreachable: {exc}") from exc
        self._log.finish(entry, response.status_code, _safe_json(response))
        if notification:
            return {}

        body = _json(response)
        if "error" in body:
            error = body["error"] if isinstance(body["error"], dict) else {}
            data = error.get("data") if isinstance(error.get("data"), dict) else {}
            detail = data.get("content") or error.get("message")
            raise MerchantError(502, f"Merchant MCP error {error.get('code')} ({data.get('code', method)}): {detail}")
        if "result" not in body:
            raise MerchantError(502, f"Merchant MCP reply to {method} has no result")
        return {"result": body["result"], "headers": response.headers}


def _safe_json(response: httpx.Response) -> Any:
    """Response body for the exchange log: parsed JSON when possible, else text."""
    try:
        return _json(response)
    except MerchantError:
        return response.text or None


def _json(response: httpx.Response) -> dict:
    """Decode a JSON body, or the JSON-RPC response carried in an SSE stream."""
    text = response.text
    if response.headers.get("content-type", "").startswith("text/event-stream"):
        text = _sse_response(text)
    try:
        body = json.loads(text)
    except ValueError:
        raise MerchantError(502, f"Merchant returned a non-JSON response (HTTP {response.status_code})") from None
    if not isinstance(body, dict):
        raise MerchantError(502, "Merchant returned an unexpected JSON value")
    return body


def _sse_response(stream: str) -> str:
    """Return the data of the first SSE event that is a JSON-RPC response.

    Events are separated by blank lines; an event's data may span several
    `data:` lines. Server notifications (no "result"/"error") are skipped.
    """
    for event in stream.replace("\r\n", "\n").split("\n\n"):
        data = "\n".join(line[5:].lstrip() for line in event.split("\n") if line.startswith("data:"))
        try:
            message = json.loads(data)
        except ValueError:
            continue
        if isinstance(message, dict) and ("result" in message or "error" in message):
            return data
    return ""
