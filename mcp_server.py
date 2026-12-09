from fastmcp import FastMCP, Context
import logging
import sys
from exceptions import ResourceNotFoundError
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from ucp_sdk.models.schemas.shopping.catalog_search import SearchResponse
from ucp_sdk.models.schemas.ucp import ResponseCatalogSchema
from ucp_sdk.models.schemas.capability import ResponseSchema
from ucp_server_multi import MERCHANTS_PRODUCTS
from ucp_sdk.models.schemas.shopping.cart_create_request import CartCreateRequest
from ucp_sdk.models.schemas.shopping.cart_update_request import CartUpdateRequest

from cart import create_cart as create_cart_service
from cart import get_cart as get_cart_service
from cart import update_cart as update_cart_service
from cart import cancel_cart as cancel_cart_service

import config
import dependencies

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    stream=sys.stderr,  # Directing to stderr is safest for MCP servers
    force=True
)

logger = logging.getLogger("ucpmcp")

logger.info("MCP SERVER INITIALIZED")

SERVER_VERSION = config.get_server_version()


def all_products() -> dict[str, dict]:
    # Combine product groups so cart operations can find any catalog item;
    # reject duplicate IDs to avoid silently replacing a product from another group.
    products = {}
    for merchant_data in MERCHANTS_PRODUCTS.values():
        for product_id, product in merchant_data["products"].items():
            if product_id in products:
                raise ValueError(f"Duplicate product ID in merchant catalog: {product_id}")
            products[product_id] = product
    return products

mcp = FastMCP("ucp-mcp-server")

middleware = [
    Middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["mcp-session-id"],
    )
]

@mcp.tool(
    name="search_catalog",
    description="Search for products from Merkle's store",
    tags={"catalog", "search"}
)
async def catalog_search(
        catalog: dict,
        ctx: Context,
        meta: dict | None = None
):
    await ctx.info(f"ARGUMENTS: {catalog}")
    logger.info(f"ARGUMENTS RECEIVED: {catalog}")
    try:
        query = catalog.get("query")
        if not query:
            error_msg = "No query provided in catalog"
            logger.error(error_msg)
            await ctx.info(f"ERROR: {error_msg}")
            raise ValueError(error_msg)

        logger.info(f"Executing search for query: {query}")
        logger.debug(f"Pagination: {catalog.get('pagination')}")
        logger.debug(f"Signals: {catalog.get('signals')}")

        products = await dependencies.search_products_across_merchants(query)
        logger.info(f"Found {len(products)} products")

        response = SearchResponse(
            ucp=ResponseCatalogSchema(
                version=SERVER_VERSION,
                capabilities={
                    dependencies.get_required_capability("/catalog/search"): [
                        ResponseSchema(version=SERVER_VERSION)
                    ],
                }
            ),
            products=products,
        )

        await ctx.info(f"✓ Found {len(products)} products")
        return response.model_dump(mode='json', exclude_none=True)

    except Exception as e:
        logger.exception(f"Error in catalog_search: {str(e)}")
        await ctx.info(f"Search failed: {str(e)}")
        raise

@mcp.tool(
    name="create_cart",
    description="Create a cart with products from this merchant's catalog",
    tags={"cart", "create"},
    
)
async def create_cart_tool(
    cart:CartCreateRequest,
    ctx:Context,
    meta:dict
):
   products = all_products()
   created_cart=create_cart_service(cart,products)

   await ctx.info(f"Created cart {created_cart.id}")
   return created_cart.model_dump(mode="json", exclude_none=True)

@mcp.tool(
    name="get_cart",
    description="Get the current state of a cart",
    tags={"cart", "read"},
)
async def get_cart_tool(
    id:str,
    meta:dict
):
    try:
        cart=get_cart_service(id)
        return cart.model_dump(mode="json", exclude_none=True)
    except ResourceNotFoundError as error:
        return {
            "ucp": {
                "version": SERVER_VERSION,
                "status": "error",
                "capabilities": {
                    "dev.ucp.shopping.cart": [
                        {"version": SERVER_VERSION}
                    ]
                },
            },
            "messages": [
                {
                    "type": "error",
                    "code": "not_found",
                    "content": str(error),
                    "severity": "unrecoverable",
                }
        ],
    }


@mcp.tool(
    name="update_cart",
    description="Replace the items and update the state of an existing cart",
    tags={"cart", "update"},
)
async def update_cart_tool(
    id:str,
    cart:CartUpdateRequest,
    meta:dict
):
    products = all_products()
    updated_cart=update_cart_service(id,cart,products)
    return updated_cart.model_dump(mode="json", exclude_none=True)    

@mcp.tool(
    name="cancel_cart",
    description="Cancel a cart and return its final state",
    tags={"cart", "cancel"},
)
async def cancel_cart_tool(
    id: str,
    meta: dict,
):
    cart = cancel_cart_service(id)
    return cart.model_dump(mode="json", exclude_none=True)
               
mcp_app = mcp.http_app(path="/mcp")
