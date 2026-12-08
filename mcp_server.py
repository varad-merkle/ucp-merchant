from fastmcp import FastMCP, Context
import logging
import sys
import uuid
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from ucp_sdk.models.schemas.shopping.catalog_search import SearchResponse
from ucp_sdk.models.schemas.ucp import ResponseCatalogSchema
from ucp_sdk.models.schemas.capability import ResponseSchema
from ucp_sdk.models.schemas.shopping.checkout import Checkout
from ucp_sdk.models.schemas.ucp import ResponseCheckoutSchema
from ucp_sdk.models.schemas.shopping.checkout_create_request import CheckoutCreateRequest
from ucp_sdk.models.schemas.shopping.types.line_item import LineItem
from ucp_sdk.models.schemas.shopping.types.item import Item
from ucp_sdk.models.schemas.shopping.types.buyer import Buyer
from ucp_sdk.models.schemas.shopping.types.order_confirmation import OrderConfirmation
from ucp_sdk.models.schemas.common.types.totals import Total
from ucp_sdk.models.schemas.common.types.link import Link
from ucp_sdk.models.schemas.common.types.available_payment_instrument import AvailablePaymentInstrument
from ucp_sdk.models.schemas.payment_handler import ResponseSchema as PaymentHandlerResponse
from ucp_sdk.models.schemas.shopping.cart_create_request import CartCreateRequest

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


checkout_sessions = {}

# Configure available payment handlers.
# We advertise support for a generic mock payment handler.
payment_handlers = {
    "com.example.mock_pay": [
        PaymentHandlerResponse(
            id="mock_pay_handler_1",
            version="2026-08-25",
            available_instruments=[
                AvailablePaymentInstrument(type="mock_instrument")
            ]
        )
    ]
}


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
        logger.info(f"Sending response = {response}")
        return response.model_dump(mode='json', exclude_none=True)

    except Exception as e:
        logger.exception(f"Error in catalog_search: {str(e)}")
        await ctx.info(f"Search failed: {str(e)}")
        raise

@mcp.tool(
    name="create_checkout",
    description="Create a cart from Merkle's store",
    tags={"cart", "create"}
)
async def create_checkout(
        checkout_body: dict,
        ctx: Context,
        meta: dict | None = None
):
    """Create a new UCP checkout session."""
    try:
        await ctx.info(f"Creating checkout with {len(checkout_body.get('line_items', []))} items")
        logger.info(f"Checkout request: {checkout_body}")

        session_id = f"chk_{uuid.uuid4().hex[:10]}"

        output_line_items = []
        subtotal = 0
        tax = 0

        for index, item_req in enumerate(checkout_body.get('line_items', [])):
            # Mock product database lookup
            # In production: perform real-time inventory verification and stock reservation
            product_id = item_req['item']['id']
            quantity = item_req['quantity']

            price = 2500  # $25.00 in minor units (cents)
            title = f"Product {product_id}"
            item_subtotal = price * quantity
            item_tax = int(item_subtotal * 0.08)  # 8% tax
            item_total = item_subtotal + item_tax

            subtotal += item_subtotal
            tax += item_tax

            output_line_items.append(
                LineItem(
                    id=f"li_{index}",
                    item=Item(id=product_id, title=title, price=price),
                    quantity=quantity,
                    totals=[
                        Total(type="subtotal", amount=item_subtotal),
                        Total(type="tax", amount=item_tax),
                        Total(type="total", amount=item_total)
                    ]
                )
            )

            total = subtotal + tax

        # Construct UCP protocol metadata
        # (In production, populate active capabilities from UCP-Agent negotiation)
        ucp_metadata = ResponseCheckoutSchema(
            version="2026-08-25",
            status="success",
            payment_handlers=payment_handlers
        )

        # Assemble the final Checkout payload
        checkout = Checkout(
            ucp=ucp_metadata,
            id=session_id,
            status="incomplete",
            currency="USD",
            line_items=output_line_items,
            totals=[
                Total(type="subtotal", amount=subtotal),
                Total(type="tax", amount=tax),
                Total(type="total", amount=total)
            ],
            links=[Link(type="privacy_policy", url="https://business.example.com/privacy")]
        )

        # Save to database and return
        checkout_sessions[session_id] = checkout
        return checkout.model_dump(mode='json', exclude_none=True)

    except Exception as e:
        logger.exception(f"Error creating checkout: {str(e)}")
        await ctx.info(f"Checkout creation failed: {str(e)}")
        raise

@mcp.tool(
    name="get_checkout",
    description="Get a checkout session",
    tags={"checkout"}
)
async def get_checkout(
        checkout_body: dict,
        ctx: Context,
        meta: dict | None = None
):
    """Retrieve an existing checkout session by ID."""
    try:
        session_id = checkout_body.get('id')

        if not session_id:
            error_msg = "No checkout session ID provided"
            logger.error(error_msg)
            await ctx.info(f"{error_msg}")
            raise ValueError(error_msg)

        logger.info(f"Retrieving checkout: {session_id}")
        await ctx.info(f"Retrieving checkout: {session_id}")

        if session_id not in checkout_sessions:
            error_msg = f"Checkout session '{session_id}' not found"
            logger.error(error_msg)
            await ctx.info(f"{error_msg}")
            raise ValueError(error_msg)

        checkout = checkout_sessions[session_id]

        logger.info(f"Checkout retrieved: {session_id}")
        await ctx.info(f"Checkout retrieved: {session_id}")

        return checkout.model_dump(mode='json', exclude_none=True)

    except Exception as e:
        logger.exception(f"Error retrieving checkout: {str(e)}")
        await ctx.info(f"Failed to retrieve checkout: {str(e)}")
        raise

@mcp.tool(
    name="update_checkout",
    description="Update a checkout session",
    tags={"checkout"}
)
async def update_checkout(
        checkout_body: dict,
        ctx: Context,
        meta: dict | None = None
):
    """Replace an existing checkout session's line items and buyer details."""
    try:
        session_id = checkout_body.get('id')

        if not session_id:
            error_msg = "No checkout session ID provided"
            logger.error(error_msg)
            await ctx.info(f"{error_msg}")
            raise ValueError(error_msg)

        if session_id not in checkout_sessions:
            error_msg = f"Checkout session '{session_id}' not found"
            logger.error(error_msg)
            await ctx.info(f"{error_msg}")
            raise ValueError(error_msg)

        existing = checkout_sessions[session_id]
        if existing.status == "complete_in_progress":
            error_msg = f"Checkout session '{session_id}' is completing and cannot be updated"
            logger.error(error_msg)
            await ctx.info(f"{error_msg}")
            raise ValueError(error_msg)

        update = checkout_body.get('checkout', {})
        logger.info(f"Updating checkout {session_id}: {update}")
        await ctx.info(f"Updating checkout: {session_id}")

        # Update is a full replacement of the checked-out line items.
        output_line_items = []
        subtotal = 0
        tax = 0

        for index, item_req in enumerate(update.get('line_items', [])):
            # Mock product database lookup
            # In production: perform real-time inventory verification and stock reservation
            product_id = item_req['item']['id']
            quantity = item_req['quantity']

            price = 2500  # $25.00 in minor units (cents)
            title = f"Product {product_id}"
            item_subtotal = price * quantity
            item_tax = int(item_subtotal * 0.08)  # 8% tax
            item_total = item_subtotal + item_tax

            subtotal += item_subtotal
            tax += item_tax

            output_line_items.append(
                LineItem(
                    id=item_req.get('id') or f"li_{index}",
                    item=Item(id=product_id, title=title, price=price),
                    quantity=quantity,
                    totals=[
                        Total(type="subtotal", amount=item_subtotal),
                        Total(type="tax", amount=item_tax),
                        Total(type="total", amount=item_total)
                    ]
                )
            )

        total = subtotal + tax

        buyer = Buyer(**update['buyer']) if update.get('buyer') else existing.buyer

        # Once the buyer is known, the checkout has what it needs to be completed.
        status = "ready_for_complete" if buyer else "incomplete"

        updated_checkout = existing.model_copy(update={
            "line_items": output_line_items,
            "buyer": buyer,
            "status": status,
            "totals": [
                Total(type="subtotal", amount=subtotal),
                Total(type="tax", amount=tax),
                Total(type="total", amount=total)
            ],
        })

        checkout_sessions[session_id] = updated_checkout
        return updated_checkout.model_dump(mode='json', exclude_none=True)

    except Exception as e:
        logger.exception(f"Error updating checkout: {str(e)}")
        await ctx.info(f"Checkout update failed: {str(e)}")
        raise

@mcp.tool(
    name="complete_checkout",
    description="Complete a checkout session and place the order",
    tags={"checkout"}
)
async def complete_checkout(
        checkout_body: dict,
        ctx: Context,
        meta: dict | None = None
):
    """Finalize a checkout session with payment, creating an order."""
    try:
        session_id = checkout_body.get('id')

        if not session_id:
            error_msg = "No checkout session ID provided"
            logger.error(error_msg)
            await ctx.info(f"{error_msg}")
            raise ValueError(error_msg)

        if session_id not in checkout_sessions:
            error_msg = f"Checkout session '{session_id}' not found"
            logger.error(error_msg)
            await ctx.info(f"{error_msg}")
            raise ValueError(error_msg)

        existing = checkout_sessions[session_id]

        if existing.status != "ready_for_complete":
            error_msg = f"Checkout session '{session_id}' is not ready to be completed (status: {existing.status})"
            logger.error(error_msg)
            await ctx.info(f"{error_msg}")
            raise ValueError(error_msg)

        payment = checkout_body.get('checkout', {}).get('payment')
        if not payment:
            error_msg = "No payment provided to complete checkout"
            logger.error(error_msg)
            await ctx.info(f"{error_msg}")
            raise ValueError(error_msg)

        logger.info(f"Completing checkout: {session_id}")
        await ctx.info(f"Completing checkout: {session_id}")

        # Mock order placement
        # In production: capture payment and create the order in the order management system
        order_id = f"order_{uuid.uuid4().hex[:10]}"
        order = OrderConfirmation(
            id=order_id,
            permalink_url=f"https://business.example.com/orders/{order_id}"
        )

        completed_checkout = existing.model_copy(update={
            "status": "completed",
            "order": order,
        })

        checkout_sessions[session_id] = completed_checkout
        return completed_checkout.model_dump(mode='json', exclude_none=True)

    except Exception as e:
        logger.exception(f"Error completing checkout: {str(e)}")
        await ctx.info(f"Checkout completion failed: {str(e)}")
        raise

@mcp.tool(
    name="cancel_checkout",
    description="Cancel a checkout session",
    tags={"checkout"}
)
async def cancel_checkout(
        checkout_body: dict,
        ctx: Context,
        meta: dict | None = None
):
    """Cancel an existing checkout session."""
    try:
        session_id = checkout_body.get('id')

        if not session_id:
            error_msg = "No checkout session ID provided"
            logger.error(error_msg)
            await ctx.info(f"{error_msg}")
            raise ValueError(error_msg)

        if session_id not in checkout_sessions:
            error_msg = f"Checkout session '{session_id}' not found"
            logger.error(error_msg)
            await ctx.info(f"{error_msg}")
            raise ValueError(error_msg)

        existing = checkout_sessions[session_id]

        if existing.status in ("completed", "canceled"):
            error_msg = f"Checkout session '{session_id}' cannot be canceled (status: {existing.status})"
            logger.error(error_msg)
            await ctx.info(f"{error_msg}")
            raise ValueError(error_msg)

        logger.info(f"Canceling checkout: {session_id}")
        await ctx.info(f"Canceling checkout: {session_id}")

        canceled_checkout = existing.model_copy(update={"status": "canceled"})
        checkout_sessions[session_id] = canceled_checkout

        return canceled_checkout.model_dump(mode='json', exclude_none=True)

    except Exception as e:
        logger.exception(f"Error canceling checkout: {str(e)}")
        await ctx.info(f"Checkout cancellation failed: {str(e)}")
        raise

mcp_app = mcp.http_app(path="/mcp")