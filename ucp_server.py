import json
import pathlib
from http.client import HTTPException

from fastapi import FastAPI, Request, Response, HTTPException
from fastapi.middleware.cors import CORSMiddleware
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



app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_headers=["*"],
    allow_methods=["*"],
)

PROFILE_CACHE_CONTROL = "public, max-age=3600"
PROFILE_PATH = pathlib.Path(__file__).parent /  "discovery_profile.json"

PRODUCTS_DB = {
    "SKU-001": {
        "id": "SKU-001",
        "title": "Widget",
        "description": "A useful widget for everyday tasks",
        "price_in_minor_units": 1999,  # $19.99 in cents
        "currency": "USD",
        "stock": 42,
        "image_url": "https://example.com/widget.jpg",
    },
    "SKU-002": {
        "id": "SKU-002",
        "title": "Gadget",
        "description": "An advanced gadget with multiple features",
        "price_in_minor_units": 2999,  # $29.99 in cents
        "currency": "USD",
        "stock": 15,
        "image_url": "https://example.com/gadget.jpg",
    },
    "SKU-003": {
        "id": "SKU-003",
        "title": "Doohickey",
        "description": "A mysterious doohickey of unknown purpose",
        "price_in_minor_units": 999,  # $9.99 in cents
        "currency": "USD",
        "stock": 0,
        "image_url": "https://example.com/doohickey.jpg",
    },
}


def build_product_from_db(db_entry: dict) -> Product:
    """
    Convert database entry to UCP Product model.
    This ensures strict compliance with UCP schema.
    """
    price_in_minor = db_entry["price_in_minor_units"]

    # Create price range (for now, same min/max since we have fixed price)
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

    # Create the product with UCP schema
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
    response.headers["Cache-Control"] =PROFILE_CACHE_CONTROL

    with PROFILE_PATH.open(encoding="utf-8") as f:
        template = f.read()

    profile_json = template.replace(
        "{{ENDPOINT}}", str(request.base_url).rstrip("/")
    )

    profile_data = json.loads(profile_json)

    ucp = profile_data.setdefault("ucp", {})
    ucp.setdefault("payment_handlers", [])

    return profile_data

@app.post("/catalog/product")
def product_lookup(request_data: dict) -> dict:
    try:
        if not isinstance(request_data, dict) or "id" not in request_data:
            raise HTTPException(status_code=400, detail="Request must include 'id' field")

        product_id = request_data.get("id")

        if product_id not in PRODUCTS_DB:
            raise HTTPException(status_code=404, detail="Product not found")

        product = build_product_from_db(PRODUCTS_DB[product_id])

        return {
            "ucp": {
                "version": "2026-04-08",
            },
            "product": product.model_dump(exclude_none=True),
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/catalog/lookup")
def products_lookup(request_data: dict) -> dict:
    try:
        query = request_data.get("query", "").lower()

        # return all products if no search query present
        if not query:
            products = [build_product_from_db(product) for product in PRODUCTS_DB]
        else:
            products = []
            for db_entry in PRODUCTS_DB.values():
                if (query in db_entry["title"].lower() or query in db_entry["description"].lower()):
                    products.append(build_product_from_db(db_entry))

        return {
            "ucp": {
                "version": "2026-04-08",
                "products": [product.model_dump(exclude_none=True) for product in products],
            }
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))