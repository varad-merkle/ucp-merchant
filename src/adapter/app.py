"""UCP business adapter for the SingOn storefront.

Publishes a UCP business profile and implements the Catalog capability
(search + lookup) over both REST and MCP, backed by SingOn's native API.

    GET  /.well-known/ucp          business profile
    POST /ucp/catalog/search       REST binding
    POST /ucp/catalog/lookup
    POST /ucp/catalog/product
    POST /ucp/mcp                  MCP binding

Run with:  uv run main.py adapter
"""

import hashlib
import json
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response

from ucp_common.profiles import ProfileCache
from ucp_common.protocol import (
    MCP_SCHEMA_URL,
    REST_SCHEMA_URL,
    SERVICE_SPEC_URL,
    SHOPPING_SERVICE,
    UCP_VERSION,
    catalog_capabilities,
)

from . import mcp, rest
from .catalog import Catalog, CatalogRequestError
from .config import load_settings
from .negotiation import NegotiationError, Negotiator
from .operations import Operations
from .store import StoreClient, StoreError

settings = load_settings()

# Profiles must be publicly cacheable for at least 60 seconds.
PROFILE_CACHE_CONTROL = "public, max-age=3600"


def business_profile() -> dict:
    endpoint = f"{settings.public_origin}/ucp"
    return {
        "ucp": {
            "version": UCP_VERSION,
            "services": {
                SHOPPING_SERVICE: [
                    {
                        "version": UCP_VERSION,
                        "spec": SERVICE_SPEC_URL,
                        "transport": "rest",
                        "schema": REST_SCHEMA_URL,
                        "endpoint": endpoint,
                    },
                    {
                        "version": UCP_VERSION,
                        "spec": SERVICE_SPEC_URL,
                        "transport": "mcp",
                        "schema": MCP_SCHEMA_URL,
                        "endpoint": f"{endpoint}/mcp",
                    },
                ]
            },
            "capabilities": catalog_capabilities(),
            "payment_handlers": {},
        }
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    store = StoreClient(settings.store_base_url, settings.request_timeout)
    profile_http = httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0))
    app.state.continue_url = settings.store_base_url
    app.state.operations = Operations(
        Negotiator(ProfileCache(profile_http)),
        Catalog(store, settings.store_currency, settings.sells_without_stock),
        continue_url=settings.store_base_url,
    )
    yield
    await store.close()
    await profile_http.aclose()


app = FastAPI(title=f"{settings.store_name} UCP adapter", version="0.1.0", lifespan=lifespan)
app.include_router(rest.router, prefix="/ucp")
app.include_router(mcp.router, prefix="/ucp")


@app.get("/.well-known/ucp", summary="UCP business profile")
async def well_known_ucp() -> Response:
    body = json.dumps(business_profile(), separators=(",", ":"))
    return Response(
        body,
        media_type="application/json",
        headers={
            "Cache-Control": PROFILE_CACHE_CONTROL,
            "ETag": f'"{hashlib.sha256(body.encode()).hexdigest()[:32]}"',
        },
    )


# ----------------------------------------------------------------- REST errors
# Transport errors use HTTP status codes with a {"code", "content"} body.


def _transport_error(status: int, code: str, content: str, **extra) -> JSONResponse:
    return JSONResponse({"code": code, "content": content, **extra}, status_code=status)


@app.exception_handler(NegotiationError)
async def on_negotiation_error(request: Request, exc: NegotiationError) -> JSONResponse:
    return _transport_error(exc.http_status, exc.code, exc.content, continue_url=settings.store_base_url)


@app.exception_handler(RequestValidationError)
async def on_invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    problems = "; ".join(
        f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}" for error in exc.errors()
    )
    return _transport_error(400, "invalid_request", problems)


@app.exception_handler(CatalogRequestError)
async def on_catalog_request_error(request: Request, exc: CatalogRequestError) -> JSONResponse:
    return _transport_error(400, exc.code, exc.content)


@app.exception_handler(StoreError)
async def on_store_error(request: Request, exc: StoreError) -> JSONResponse:
    response = _transport_error(503, "service_unavailable", str(exc))
    response.headers["Retry-After"] = "30"
    return response
