from fastmcp import FastMCP, Context
import logging
import sys
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from ucp_sdk.models.schemas.shopping.catalog_search import SearchResponse
from ucp_sdk.models.schemas.ucp import ResponseCatalogSchema
from ucp_sdk.models.schemas.capability import ResponseSchema
from ucp_server_multi import MERCHANTS_PRODUCTS
from ucp_sdk.models.schemas.shopping.cart_create_request import CartCreateRequest
from cart import create_cart as create_cart_service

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
    description="Create a cart for the widgets merchant",
    tags={"cart", "create"},
    
)
async def create_cart_tool(
    cart:CartCreateRequest,
    ctx:Context,
    meta:dict | None = None,
):
   products = MERCHANTS_PRODUCTS["widgets"]["products"]
   created_cart=create_cart_service(cart,products)

   await ctx.info(f"Created cart {created_cart.id}")
   return created_cart.model_dump(mode="json", exclude_none=True)

mcp_app = mcp.http_app(path="/mcp")
