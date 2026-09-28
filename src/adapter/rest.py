"""Catalog REST binding: POST /catalog/search, /catalog/lookup, /catalog/product.

Paths are relative to the REST endpoint advertised in /.well-known/ucp.
Business outcomes (including "not found") are HTTP 200 with the UCP envelope;
transport problems use HTTP status codes (see app.py for the error handlers).
"""

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse
from ucp_sdk.models.schemas.shopping import catalog_lookup, catalog_search

from .negotiation import profile_from_header

router = APIRouter()


async def _run(request: Request, name: str, body, ucp_agent: str | None, request_id: str | None):
    profile_url = profile_from_header(ucp_agent)
    result = await request.app.state.operations.run(name, profile_url, body)
    headers = {"Request-Id": request_id} if request_id else None
    return JSONResponse(result, headers=headers)


@router.post("/catalog/search", summary="Search the catalog")
async def search_catalog(
    request: Request,
    body: catalog_search.SearchRequest,
    ucp_agent: str | None = Header(None, alias="UCP-Agent"),
    request_id: str | None = Header(None, alias="Request-Id"),
):
    return await _run(request, "search_catalog", body, ucp_agent, request_id)


@router.post("/catalog/lookup", summary="Look up products or variants by identifier")
async def lookup_catalog(
    request: Request,
    body: catalog_lookup.LookupRequest,
    ucp_agent: str | None = Header(None, alias="UCP-Agent"),
    request_id: str | None = Header(None, alias="Request-Id"),
):
    return await _run(request, "lookup_catalog", body, ucp_agent, request_id)


@router.post("/catalog/product", summary="Get full product detail")
async def get_product(
    request: Request,
    body: catalog_lookup.GetProductRequest,
    ucp_agent: str | None = Header(None, alias="UCP-Agent"),
    request_id: str | None = Header(None, alias="Request-Id"),
):
    return await _run(request, "get_product", body, ucp_agent, request_id)
