from uuid import uuid4
import config
from exceptions import InvalidRequestError
from ucp_sdk.models.schemas.capability import ResponseSchema
from ucp_sdk.models.schemas.common.types.totals import Total as CartTotal
from ucp_sdk.models.schemas.ucp import ResponseCartSchema
from ucp_sdk.models.schemas.shopping.cart import Cart
from ucp_sdk.models.schemas.shopping.cart_create_request import CartCreateRequest
from ucp_sdk.models.schemas.shopping.cart_update_request import CartUpdateRequest
from ucp_sdk.models.schemas.shopping.types.line_item import LineItem
from ucp_sdk.models.schemas.shopping.types.item import Item
from ucp_sdk.models.schemas.common.types.total import Total as LineTotal

SERVER_VERSION = config.get_server_version()
CARTS: dict[str,Cart]={}

from exceptions import InvalidRequestError,OutOfStockError


def get_product_for_cart(
    product_id: str,
    quantity: int,
    products: dict[str, dict]
) -> dict:
    product = products.get(product_id)
    if product is None:
        raise InvalidRequestError(f"Product {product_id} not found")

    if quantity <= 0:
        raise InvalidRequestError("Quantity must be greater than zero")

    stock = product["stock"]
    if stock <= 0 or quantity > stock:
        raise OutOfStockError(
            f"Insufficient stock for product {product_id}"
        )

    return product

def build_line_item(line_request, product: dict) -> LineItem:
    quantity = line_request.quantity
    amount = product["price_in_minor_units"] * quantity

    return LineItem(
        id=f"li_{uuid4().hex}",
        item=Item(
            id=product["id"],
            title=product["title"],
            price=product["price_in_minor_units"],
            image_url=product["image_url"],
        ),
        quantity=quantity,
        totals=[
            LineTotal(type="subtotal", amount=amount),
            LineTotal(type="total", amount=amount),
        ],
    )

def create_cart(
        cart_req:CartCreateRequest,
        products:dict[str,dict],
)-> Cart:
    if not cart_req.line_items:
        raise InvalidRequestError("Cart must contain at least one item")

    line_items = []
    currencies = set()
    subtotal=0
    optional_fields={}

    for field_name in ("context", "signals", "attribution", "buyer"):
        value = getattr(cart_req, field_name, None)
        if value is not None:
            optional_fields[field_name] = value.model_dump(
                mode="python",
                exclude_none=True,
            )

    for line_request in cart_req.line_items:
        product=get_product_for_cart(
            product_id=line_request.item.id,
            quantity=line_request.quantity,
            products=products,
        )
        currencies.add(product["currency"])
        subtotal+=(
            product["price_in_minor_units"]*line_request.quantity
        )

        line_items.append(build_line_item(line_request,product))

    if len(currencies) != 1:
        raise InvalidRequestError("All cart items must use the same currency")

    currency=next(iter(currencies))
    cart_id=f"cart_{uuid4().hex}"

    cart=Cart(
        ucp=ResponseCartSchema(
            version=SERVER_VERSION,
            capabilities={
                "dev.ucp.shopping.cart": [
                    ResponseSchema(version=SERVER_VERSION)
                ]
            },
        ),
        id=cart_id,
        line_items=line_items,
        currency=currency,
        totals=[
            CartTotal(type="subtotal", amount=subtotal),
            CartTotal(type="total", amount=subtotal),
        ],
        **optional_fields
    )

    CARTS[cart_id]=cart
    return cart