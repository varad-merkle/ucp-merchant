"""
Parametrized UCP Server - Run multiple instances with different products/merchants

Usage:
  # Default (Widget Store on port 8000)
  python ucp_server.py

  # Gadget Store on port 8001
  python ucp_server.py --merchant gadgets --port 8001

  # Custom merchant on port 9000
  python ucp_server.py --merchant custom --port 9000
"""

import json
import pathlib
import argparse
import os
from typing import Annotated, Dict, Any

from fastapi import FastAPI, Request, Response, HTTPException, Body, Depends
from fastapi.middleware.cors import CORSMiddleware
from ucp_sdk.models.schemas.capability import ResponseSchema
from ucp_sdk.models.schemas.shopping.catalog_search import SearchResponse, SearchRequest
from ucp_sdk.models.schemas.ucp import ResponseCatalogSchema
from uvicorn import run

from ucp_sdk.models.schemas.common.types.description import Description
from ucp_sdk.models.schemas.common.types.media import Media
from ucp_sdk.models.schemas.shopping.catalog_lookup import Product, Variant
from ucp_sdk.models.schemas.common.types.price import Price
from ucp_sdk.models.schemas.common.types.price_range import PriceRange
from ucp_sdk.models.schemas.shopping.types.availability import Availability

import dependencies
import config

SERVER_VERSION = config.get_server_version()

# ============================================================================
# PRODUCT DEFINITIONS BY MERCHANT
# ============================================================================

MERCHANTS_PRODUCTS = {
    "widgets": {
        "name": "Local Tech Store",
        "description": "Premium widgets for everyday tasks",
        "products": {
            "WIDGET-001": {
                "id": "WIDGET-001",
                "title": "Wireless Headphones",
                "description": "Premium sound quality with noise cancellation - widget",
                "price_in_minor_units": 999,
                "currency": "USD",
                "stock": 50,
                "image_url": "https://images.unsplash.com/photo-1505740420928-5e560c06d30e?w=500&h=500&fit=crop",
            },
            "WIDGET-002": {
                "id": "WIDGET-002",
                "title": "Smart Watch",
                "description": "Track your fitness and stay connected - widget",
                "price_in_minor_units": 1999,
                "currency": "USD",
                "stock": 35,
                "image_url": "https://images.unsplash.com/photo-1523275335684-37898b6baf30?w=500&h=500&fit=crop",
            },
            "WIDGET-003": {
                "id": "WIDGET-003",
                "title": "Portable Charger",
                "description": "20000mAh capacity with fast charging - widget",
                "price_in_minor_units": 4999,
                "currency": "USD",
                "stock": 12,
                "image_url": "https://images.unsplash.com/photo-1609042231411-d2b59c3fb3b6?w=500&h=500&fit=crop",
            },
        },
    },
    "gadgets": {
        "name": "Gadget Emporium",
        "description": "Cutting-edge gadgets and tech accessories",
        "products": {
            "GAD-001": {
                "id": "GAD-001",
                "title": "Smart Gadget Pro",
                "description": "Connected gadget with IoT capabilities",
                "price_in_minor_units": 5999,
                "currency": "USD",
                "stock": 20,
                "image_url": "https://images.unsplash.com/photo-1505740420928-5e560c06d30e?w=500&h=500&fit=crop",
            },
            "GAD-002": {
                "id": "GAD-002",
                "title": "Gadget Mini",
                "description": "Compact gadget perfect for travel",
                "price_in_minor_units": 2499,
                "currency": "USD",
                "stock": 45,
                "image_url": "https://example.com/gadget-mini.jpg",
            },
            "GAD-003": {
                "id": "GAD-003",
                "title": "Gadget Max",
                "description": "Ultimate gadget with all features included",
                "price_in_minor_units": 8999,
                "currency": "USD",
                "stock": 8,
                "image_url": "https://example.com/gadget-max.jpg",
            },
        },
    },
    "doohickeys": {
        "name": "Doohickey Depot",
        "description": "Mysterious and wonderful doohickeys",
        "products": {
            "DOOH-001": {
                "id": "DOOH-001",
                "title": "Mysterious Doohickey",
                "description": "What does it do? Nobody knows!",
                "price_in_minor_units": 799,
                "currency": "USD",
                "stock": 100,
                "image_url": "https://example.com/doohickey-mystery.jpg",
            },
            "DOOH-002": {
                "id": "DOOH-002",
                "title": "Deluxe Doohickey",
                "description": "An even more mysterious deluxe version",
                "price_in_minor_units": 1599,
                "currency": "USD",
                "stock": 60,
                "image_url": "https://images.unsplash.com/photo-1523275335684-37898b6baf30?w=500&h=500&fit=crop",
            },
            "DOOH-003": {
                "id": "DOOH-003",
                "title": "Legendary Doohickey",
                "description": "The rarest and most mysterious doohickey",
                "price_in_minor_units": 9999,
                "currency": "USD",
                "stock": 2,
                "image_url": "https://example.com/doohickey-legend.jpg",
            },
        },
    },
}


# ============================================================================
# SERVER FACTORY
# ============================================================================

def create_app(merchant_type: str = "widgets", merchant_name: str = None) -> FastAPI:
    """
    Create a FastAPI app for a specific merchant.

    Args:
        merchant_type: Key in MERCHANTS_PRODUCTS (widgets, gadgets, doohickeys)
        merchant_name: Override merchant name (optional)

    Returns:
        Configured FastAPI app
    """

    if merchant_type not in MERCHANTS_PRODUCTS:
        raise ValueError(
            f"Unknown merchant type: {merchant_type}. "
            f"Available: {list(MERCHANTS_PRODUCTS.keys())}"
        )

    merchant_config = MERCHANTS_PRODUCTS[merchant_type]
    PRODUCTS_DB = merchant_config["products"]

    # Use provided name or default from config
    MERCHANT_NAME = merchant_name or merchant_config["name"]
    MERCHANT_DESCRIPTION = merchant_config["description"]

    # Create app
    app = FastAPI(title=f"{MERCHANT_NAME} - UCP Service")

    # Add CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_headers=["*"],
        allow_methods=["*"],
    )

    # Constants
    PROFILE_CACHE_CONTROL = "public, max-age=3600"
    if merchant_type == "gadgets":
        # PROFILE_PATH = pathlib.Path(__file__).parent / "discovery_profile_empty.json"
        PROFILE_PATH = pathlib.Path(__file__).parent / "discovery_profile.json"
    elif merchant_type == "widgets":
        PROFILE_PATH = pathlib.Path(__file__).parent / "discovery_profile.json"
    else:
        PROFILE_PATH = pathlib.Path(__file__).parent / "discovery.json"

    # ========================================================================
    # HELPERS
    # ========================================================================

    def build_product_from_db(db_entry: dict) -> Product:
        """Convert database entry to UCP Product model."""
        price_in_minor = db_entry["price_in_minor_units"]

        price_obj = Price(
            amount=price_in_minor,
            currency=db_entry["currency"],
        )

        price_range = PriceRange(
            min=price_obj,
            max=price_obj,
        )

        # Create a synthetic variant from the product
        variant = Variant(
            id=f"{db_entry['id']}-default",
            price=price_obj,
            availability=Availability(
                available=db_entry["stock"] > 0
            ),
        )

        return Product(
            id=db_entry["id"],
            title=db_entry["title"],
            description=Description(plain=db_entry["description"]),
            price_range=price_range,
            media=[Media(type="image", url=db_entry["image_url"])],
            variants=[variant],
            metadata={"stock": "in_stock" if db_entry["stock"] > 0 else "out_of_stock"},
        )

    # ========================================================================
    # ENDPOINTS
    # ========================================================================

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
                "service_info": {
                    "name": MERCHANT_NAME,
                    "description": MERCHANT_DESCRIPTION,
                }
            }

        profile_json = template.replace(
            "{{ENDPOINT}}", str(request.base_url).rstrip("/")
        )

        profile_data = json.loads(profile_json)

        # Ensure proper structure
        ucp = profile_data.setdefault("ucp", {})
        ucp.setdefault("payment_handlers", [])

        # Add service info
        service_info = profile_data.setdefault("service_info", {})
        service_info["name"] = MERCHANT_NAME
        service_info["description"] = MERCHANT_DESCRIPTION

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
        try:
            request_data = await request.json()
        except:
            raise HTTPException(status_code=400, detail="Invalid JSON")

        try:
            if not isinstance(request_data, dict) or "id" not in request_data:
                raise HTTPException(status_code=400, detail="Request must include 'id' field")

            product_id = request_data.get("id")

            if product_id not in PRODUCTS_DB:
                raise HTTPException(status_code=404, detail=f"Product '{product_id}' not found")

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


    # TODO: Not implemented in a UCP compliant manner
    @app.post("/catalog/lookup")
    async def products_lookup(request: Request) -> dict:
        """Look up multiple products or search."""
        try:
            request_data = await request.json()
        except:
            raise HTTPException(status_code=400, detail="Invalid JSON")

        try:
            # Support both "ids" (lookup) and "query" (search)
            product_ids = request_data.get("ids", [])
            query = request_data.get("query", "").lower()

            products = []

            if product_ids:
                # Lookup by IDs
                for product_id in product_ids:
                    if product_id in PRODUCTS_DB:
                        products.append(build_product_from_db(PRODUCTS_DB[product_id]))
            elif query:
                # Search by query
                for db_entry in PRODUCTS_DB.values():
                    if (query in db_entry["title"].lower() or
                            query in db_entry["description"].lower()):
                        products.append(build_product_from_db(db_entry))
            else:
                # Return all products
                products = [build_product_from_db(db) for db in PRODUCTS_DB.values()]

            return {
                "ucp": {
                    "version": "2026-04-08",
                },
                "products": [product.model_dump(exclude_none=True) for product in products],
            }
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    return app


# ============================================================================
# CLI & MAIN
# ============================================================================

def main():
    """Parse arguments and start the server."""
    parser = argparse.ArgumentParser(
        description="UCP Merchant Server - Run multiple instances with different products"
    )
    parser.add_argument(
        "--merchant",
        type=str,
        default="widgets",
        choices=list(MERCHANTS_PRODUCTS.keys()),
        help=f"Merchant type: {', '.join(MERCHANTS_PRODUCTS.keys())}"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Port to run on (default: 8000)"
    )
    parser.add_argument(
        "--name",
        type=str,
        default=None,
        help="Override merchant name"
    )

    args = parser.parse_args()

    # Get merchant config
    merchant_config = MERCHANTS_PRODUCTS[args.merchant]

    print("\n" + "=" * 70)
    print(f"🏪 {merchant_config['name']}")
    print("=" * 70)
    print(f"📍 URL: http://localhost:{args.port}")
    print(f"📍 Discovery: http://localhost:{args.port}/.well-known/ucp")
    print(f"📍 Products: {len(merchant_config['products'])} available")
    print("=" * 70 + "\n")

    # Create and run app
    app = create_app(merchant_type=args.merchant, merchant_name=args.name)

    run(
        app,
        host="0.0.0.0",
        port=args.port,
        log_level="info"
    )


if __name__ == "__main__":
    main()