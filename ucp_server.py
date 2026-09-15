import json
import pathlib
from http.client import HTTPException
from typing import Annotated

from fastapi import FastAPI, Request, Response, HTTPException, Body, Depends
from ucp_sdk.models.schemas.capability import ResponseSchema
from ucp_sdk.models.schemas.shopping.catalog_search import SearchResponse, SearchRequest
from ucp_sdk.models.schemas.ucp import ResponseCatalogSchema
from fastapi.middleware.cors import CORSMiddleware

import config
import dependencies
from ucp_server_multi import MERCHANTS_PRODUCTS
from ucp_sdk.models.schemas.common.types.description import Description
from ucp_sdk.models.schemas.common.types.media import Media

# Import UCP SDK models
from ucp_sdk.models.schemas.shopping.catalog_lookup import (
    LookupRequest,
    LookupResponse,
    Product,
    Variant
)

from ucp_sdk.models.schemas.common.types.price import Price
from ucp_sdk.models.schemas.common.types.price_range import PriceRange

SERVER_VERSION = config.get_server_version()

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_headers=["*"],
    allow_methods=["*"],
)

PROFILE_CACHE_CONTROL = "public, max-age=3600"
PROFILE_PATH = pathlib.Path(__file__).parent /  "discovery_profile.json"


def build_product_from_db(db_entry: dict) -> Product:
    """Convert database entry to UCP Product model."""
    price_in_minor = db_entry["price_in_minor_units"]

    price_range = PriceRange(
        min=Price(
            amount=price_in_minor,
            currency=db_entry["currency"],
        ),
        max=Price(
            amount=price_in_minor,
            currency=db_entry["currency"]
        ),
    )

    return Product(
        id=db_entry["id"],
        title=db_entry["title"],
        description=Description(plain=db_entry["description"]),
        price_range=price_range,
        media=[Media(type="image", url=db_entry["image_url"])],
        metadata={"stock": "in_stock" if db_entry["stock"] > 0 else "out_of_stock"},
    )

# discovery
@app.get("/.well-known/ucp")
async def get_merchant_profile(request: Request, response: Response):
    """Discover merchant capabilities."""
    response.headers["Cache-Control"] = PROFILE_CACHE_CONTROL

    try:
        with PROFILE_PATH.open(encoding="utf-8") as f:
            template = f.read()
    except FileNotFoundError:
        # Return minimal profile if file not found
        return {
            "ucp": {
                "version": "2026-04-08",
                "capabilities": {
                    "dev.ucp.shopping.catalog.lookup": [
                        {
                            "version": "2026-04-08",
                            "description": "Look up products by ID",
                            "endpoint": "/catalog/lookup",
                            "method": "POST",
                        }
                    ],
                    "dev.ucp.shopping.catalog.product": [
                        {
                            "version": "2026-04-08",
                            "description": "Get product details",
                            "endpoint": "/catalog/product",
                            "method": "POST",
                        }
                    ],
                },
            },
        }

    profile_json = template.replace(
        "{{ENDPOINT}}", str(request.base_url).rstrip("/")
    )

    profile_data = json.loads(profile_json)

    # Ensure proper structure
    ucp = profile_data.setdefault("ucp", {})
    ucp.setdefault("payment_handlers", [])

    return profile_data


@app.post("/catalog/search")
async def product_search(
        search_req: Annotated[
            SearchRequest,
            Body(...),
        ],
        common_headers: Annotated[
            dependencies.CommonHeaders, Depends(dependencies.common_headers)
        ],
) -> SearchResponse:
    query = search_req.query
    results = await search_products_across_merchants(query)
    response = SearchResponse(
        ucp=ResponseCatalogSchema(
            version=SERVER_VERSION,
            capabilities={
                dependencies.get_required_capability("/catalog/search"): [ResponseSchema(version=SERVER_VERSION)],
            }
        ),
        products=results,
    )
    return response


async def search_products_across_merchants(query: str) -> list[Product]:
    """Search all products across all merchants."""
    results = []
    query_lower = query.lower()

    for merchant_id, merchant_data in MERCHANTS_PRODUCTS.items():
        for product in merchant_data["products"].values():
            if (query_lower in product["title"].lower() or
                    query_lower in product["description"].lower()):
                # Add merchant_id to track which merchant has this product
                product_with_merchant = {**product, "merchant_id": merchant_id}
                results.append(build_product_from_db(product_with_merchant))

    return results


# TODO: Not implemented in a UCP compliant manner
@app.post("/catalog/product")
async def product_lookup(request: Request) -> dict:
    """Get a single product by ID."""
    pass


# TODO: Not implemented in a UCP compliant manner
@app.post("/catalog/lookup")
async def products_lookup(request: Request) -> dict:
    """Look up multiple products or search."""
    pass