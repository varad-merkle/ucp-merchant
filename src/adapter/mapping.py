"""Translation of SingOn product records into UCP catalog entities.

SingOn exposes every sellable variant as its own record (its `id` and
`variant_id` are always equal) and does not link sibling variants together.
Each record therefore becomes one UCP product with exactly one variant:

    record 2510  ->  product "prod_2510"  with variant "var_2510"

The variant ID is what checkout will later receive as `line_items[].item.id`.
"""

import re

from ucp_sdk.models.schemas.shopping.types.product import Product

from ucp_common.money import to_minor_units

PRODUCT_PREFIX = "prod_"
VARIANT_PREFIX = "var_"

# Odoo prefixes display names with the internal reference: "[PB20K-GD] Ultima 20K".
_REFERENCE_PREFIX = re.compile(r"^\[[^\]]*\]\s*")

_RECORD_NUMBER = re.compile(r"[0-9]{1,18}")  # ASCII digits only


def product_id(record_id: int) -> str:
    return f"{PRODUCT_PREFIX}{record_id}"


def variant_id(record_id: int) -> str:
    return f"{VARIANT_PREFIX}{record_id}"


def parse_id(identifier: str) -> tuple[str, int] | None:
    """Split "prod_12" / "var_12" into ("product" | "variant", 12)."""
    for prefix, kind in ((PRODUCT_PREFIX, "product"), (VARIANT_PREFIX, "variant")):
        number = identifier[len(prefix):]
        if identifier.startswith(prefix) and _RECORD_NUMBER.fullmatch(number):
            return kind, int(number)
    return None


def to_product(record: dict, sells_without_stock: bool = False) -> Product:
    """Build a UCP Product (with its single variant) from a SingOn record.

    With `sells_without_stock`, a record with no units on hand is still
    purchasable and reported as backorder rather than out of stock.
    """
    title = _REFERENCE_PREFIX.sub("", record["name"]).strip() or record["name"]
    description = _description(record, title)
    price = {
        "amount": to_minor_units(record["price"], record["currency"]),
        "currency": record["currency"].upper(),
    }
    categories = _categories(record)
    media = _media(record, title)
    options = [
        {"name": attribute["name"], "values": [{"label": value} for value in attribute["values"]]}
        for attribute in record.get("attributes") or []
        if attribute.get("values")
    ]
    # A variant's selected options: the (single) value of each attribute.
    selected = [{"name": option["name"], "label": option["values"][0]["label"]} for option in options]
    in_stock = (record.get("stock") or 0) > 0
    if in_stock:
        availability = {"available": True, "status": "in_stock"}
    elif sells_without_stock:
        availability = {"available": True, "status": "backorder"}
    else:
        availability = {"available": False, "status": "out_of_stock"}

    variant = {
        "id": variant_id(record["id"]),
        "title": " / ".join(option["label"] for option in selected) or title,
        "description": description,
        "price": price,
        "availability": availability,
        "options": selected or None,
        "media": media or None,
        "categories": categories or None,
    }
    if record.get("sku"):
        variant["sku"] = record["sku"]
    if record.get("barcode"):
        variant["barcodes"] = [{"type": "GTIN", "value": record["barcode"]}]

    return Product.model_validate(
        {
            "id": product_id(record["id"]),
            "title": title,
            "description": description,
            "categories": categories or None,
            "price_range": {"min": price, "max": price},
            "media": media or None,
            "options": options or None,
            "variants": [variant],
        }
    )


def _description(record: dict, title: str) -> dict:
    description = {}
    if record.get("description"):
        description["plain"] = record["description"]
    if record.get("description_html"):
        description["html"] = record["description_html"]
    # UCP requires a description; most SingOn records have none, so fall back to the title.
    return description or {"plain": title}


def _categories(record: dict) -> list[dict]:
    names = [node["name"] for node in record.get("category_path") or [] if node.get("name")]
    if not names and (record.get("category") or {}).get("name"):
        names = [record["category"]["name"]]
    return [{"value": " > ".join(names), "taxonomy": "merchant"}] if names else []


def _media(record: dict, title: str) -> list[dict]:
    images = sorted(record.get("images") or [], key=lambda image: not image.get("main"))
    return [{"type": "image", "url": image["url"], "alt_text": title} for image in images if image.get("url")]
