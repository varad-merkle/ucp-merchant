"""UCP platform service: the backend the shopping frontend talks to.

It acts as the UCP *platform*: it publishes its own profile, discovers the
merchant, negotiates capabilities and calls the Catalog capability.

    GET  /.well-known/ucp        platform profile (sent as UCP-Agent)
    GET  /api/merchants          configured merchant and negotiated capabilities
    POST /api/search             Catalog Search       (body: UCP search request)
    POST /api/lookup             Catalog Lookup       (body: UCP lookup request)
    POST /api/product            Catalog Get Product  (body: UCP get-product request)

    POST /api/chat               chat turn -> UCP calls -> renderable blocks (frontend/)
    GET  /api/health             agent and merchant status
    GET  /api/exchanges          log of UCP requests/responses (protocol inspector)
    DELETE /api/exchanges

The catalog endpoints accept ?merchant_id= and an optional ?transport=rest|mcp
and return the merchant's UCP response unchanged.

Run with:  uv run main.py service
"""

import hashlib
import json
import time
from contextlib import asynccontextmanager
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel
from ucp_sdk.models.schemas.shopping import catalog_lookup, catalog_search

from ucp_common.profiles import ProfileCache
from ucp_common.protocol import (
    MCP_SCHEMA_URL,
    REST_SCHEMA_URL,
    SERVICE_SPEC_URL,
    SHOPPING_SERVICE,
    UCP_VERSION,
    catalog_capabilities,
)

from .chat import ChatEngine
from .config import load_settings
from .exchanges import ExchangeLog
from .ucp_client import Merchant, MerchantError, UcpClient

settings = load_settings()

PROFILE_CACHE_CONTROL = "public, max-age=3600"


def platform_profile() -> dict:
    return {
        "ucp": {
            "version": UCP_VERSION,
            "services": {
                SHOPPING_SERVICE: [
                    {"version": UCP_VERSION, "spec": SERVICE_SPEC_URL, "transport": "rest", "schema": REST_SCHEMA_URL},
                    {"version": UCP_VERSION, "spec": SERVICE_SPEC_URL, "transport": "mcp", "schema": MCP_SCHEMA_URL},
                ]
            },
            "capabilities": catalog_capabilities(),
            "payment_handlers": {},
        }
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    timeout = httpx.Timeout(settings.request_timeout, connect=5.0)
    http = httpx.AsyncClient(timeout=timeout, follow_redirects=False)
    app.state.http = http
    app.state.exchanges = ExchangeLog()
    app.state.client = UcpClient(http, ProfileCache(http), settings.agent_profile, app.state.exchanges)
    app.state.chat = ChatEngine(
        app.state.client, settings.merchant_origin, settings.merchant_name, settings.currency, settings.transport
    )
    yield
    await http.aclose()


app = FastAPI(title="UCP platform service", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Content-Type"],
)


@app.exception_handler(MerchantError)
async def on_merchant_error(request: Request, exc: MerchantError) -> JSONResponse:
    return JSONResponse({"detail": exc.detail}, status_code=exc.status)


@app.get("/.well-known/ucp", summary="UCP platform profile")
async def well_known_ucp() -> Response:
    body = json.dumps(platform_profile(), separators=(",", ":"))
    return Response(
        body,
        media_type="application/json",
        headers={
            "Cache-Control": PROFILE_CACHE_CONTROL,
            "ETag": f'"{hashlib.sha256(body.encode()).hexdigest()[:32]}"',
        },
    )


async def _merchant(request: Request, merchant_id: str | None) -> Merchant:
    if merchant_id not in (None, "", settings.merchant_id):
        raise HTTPException(status_code=404, detail=f"Unknown merchant: {merchant_id}")
    return await request.app.state.client.discover(settings.merchant_origin)


@app.get("/api/merchants", summary="List merchants")
async def list_merchants(request: Request) -> dict:
    entry = {
        "id": settings.merchant_id,
        "name": settings.merchant_name,
        "origin": settings.merchant_origin,
    }
    try:
        merchant = await _merchant(request, None)
        entry["capabilities"] = sorted(merchant.capabilities)
        entry["transports"] = sorted(merchant.endpoints)
        entry["description"] = f"UCP {merchant.version} · " + ", ".join(
            name.rsplit(".", 1)[-1] for name in entry["capabilities"]
        )
    except MerchantError as exc:
        entry["capabilities"] = []
        entry["transports"] = []
        entry["description"] = f"Unavailable: {exc.detail}"
    return {"merchants": [entry], "total": 1}


async def _call(
    request: Request, operation: str, body: BaseModel, merchant_id: str | None, transport: str | None
) -> dict:
    merchant = await _merchant(request, merchant_id)
    payload = body.model_dump(mode="json", by_alias=True, exclude_none=True)
    return await request.app.state.client.call(merchant, operation, payload, transport or settings.transport)


Transport = Literal["rest", "mcp"]


@app.post("/api/search", summary="Search the merchant catalog")
async def search(
    request: Request,
    body: catalog_search.SearchRequest,
    merchant_id: str | None = None,
    transport: Transport | None = None,
) -> dict:
    return await _call(request, "search_catalog", body, merchant_id, transport)


@app.post("/api/lookup", summary="Look up products or variants by identifier")
async def lookup(
    request: Request,
    body: catalog_lookup.LookupRequest,
    merchant_id: str | None = None,
    transport: Transport | None = None,
) -> dict:
    return await _call(request, "lookup_catalog", body, merchant_id, transport)


@app.post("/api/product", summary="Get full product detail")
async def product(
    request: Request,
    body: catalog_lookup.GetProductRequest,
    merchant_id: str | None = None,
    transport: Transport | None = None,
) -> dict:
    return await _call(request, "get_product", body, merchant_id, transport)


# ------------------------------------------------------------------ chat UI


class ChatRequest(BaseModel):
    message: str
    session_id: str | None = None


@app.post("/api/chat", summary="One chat turn, answered with renderable blocks")
async def chat(request: Request, body: ChatRequest) -> dict:
    return await request.app.state.chat.reply(body.message, body.session_id)


@app.get("/api/health", summary="Agent and merchant status")
async def health(request: Request) -> dict:
    merchant: dict = {"reachable": False, "status": 0, "latency_ms": 0, "name": settings.merchant_name}
    started = time.perf_counter()
    try:
        response = await request.app.state.http.get(f"{settings.merchant_origin}/.well-known/ucp")
        merchant["status"] = response.status_code
        merchant["reachable"] = response.status_code == 200
    except httpx.HTTPError:
        pass
    merchant["latency_ms"] = round((time.perf_counter() - started) * 1000)
    return {
        "agent": {
            "status": "ok",
            "version": UCP_VERSION,
            "profile_url": settings.agent_profile,
            "merchant_url": settings.merchant_origin,
        },
        "merchant": merchant,
    }


@app.get("/api/exchanges", summary="Recent UCP exchanges, newest first")
async def list_exchanges(request: Request, limit: int = 40) -> dict:
    log = request.app.state.exchanges
    return {"exchanges": log.recent(max(1, min(limit, 200))), "total": len(log)}


@app.delete("/api/exchanges", summary="Clear the exchange log")
async def clear_exchanges(request: Request) -> Response:
    request.app.state.exchanges.clear()
    return Response(status_code=204)
