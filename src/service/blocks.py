"""Presentation: turn UCP catalog entities into the frontend's chat blocks.

The frontend never sees raw UCP; each assistant turn is a list of blocks
(`text`, `notice`, `products`, `product`, `capabilities`). The shapes here
match `frontend/src/lib/types.ts`.
"""

from typing import Any


def text(markdown: str) -> dict:
    return {"type": "text", "text": markdown}


def notice(tone: str, message: str) -> dict:
    return {"type": "notice", "tone": tone, "text": message}


def notices(messages: list[dict] | None) -> list[dict]:
    """UCP messages (error / warning / info) become notice blocks; warnings must stay visible."""
    return [notice(m.get("type", "info"), m.get("content", "")) for m in messages or [] if m.get("content")]


def _category(product: dict) -> str | None:
    categories = product.get("categories") or []
    return categories[0]["value"] if categories else None


def _availability(variant: dict) -> tuple[bool, str | None]:
    availability = variant.get("availability") or {}
    available = availability.get("available", True)
    return available, availability.get("status") or ("in_stock" if available else "out_of_stock")


def _variant_label(product: dict, variant: dict) -> str | None:
    return variant.get("title") if product.get("options") else None


def product_card(product: dict) -> dict[str, Any]:
    variants = product.get("variants") or []
    featured = variants[0]
    _, status = _availability(featured)
    price_range = product.get("price_range") or {}
    card: dict[str, Any] = {
        "id": product["id"],
        "title": product["title"],
        "image": (product.get("media") or [{}])[0].get("url"),
        "price": featured["price"],
        "availability": status,
        "variant_count": len(variants),
        "variant_label": _variant_label(product, featured),
        "stock": None,  # UCP reports availability, not stock counts
        "variants": [
            {
                "id": v["id"],
                "label": _variant_label(product, v),
                "price": v["price"],
                "list_price": v.get("list_price"),
                "available": _availability(v)[0],
                "status": _availability(v)[1],
                "stock": None,
            }
            for v in variants
        ],
    }
    if featured.get("list_price"):
        card["list_price"] = featured["list_price"]
    if price_range.get("min") and price_range.get("max") and price_range["min"] != price_range["max"]:
        card["price_from"] = price_range["min"]
    if product.get("rating"):
        card["rating"] = product["rating"]
    if category := _category(product):
        card["category"] = category.split(" > ")[-1]
    if product.get("options"):
        card["option_name"] = product["options"][0]["name"]
    return card


def product_detail(product: dict, policies: list[dict] | None = None) -> dict[str, Any]:
    """A get_product response's `product` rendered as the detail card."""
    detail = product_card(product)
    featured = product["variants"][0]
    available, status = _availability(featured)
    description = (product.get("description") or {}).get("plain")

    highlights = []
    if category := _category(product):
        highlights.append(f"Category: {category}")
    if featured.get("sku"):
        highlights.append(f"SKU: {featured['sku']}")
    if description and description != product["title"]:
        highlights.append(description)

    options = (product.get("options") or [{}])[0]
    detail.update(
        {
            "description": description,
            "highlights": highlights,
            "tags": product.get("tags") or [],
            "option_name": options.get("name"),
            "options": [
                {"label": value["label"], "available": value.get("available", True)}
                for value in options.get("values") or []
            ],
            "variant": {
                "id": featured["id"],
                "sku": featured.get("sku"),
                "label": _variant_label(product, featured),
                "price": featured["price"],
                "list_price": featured.get("list_price"),
                "availability": status,
                "purchasable": available,
                "stock": None,
                "backorderable": status == "backorder",
            },
            "policies": [
                {
                    "label": policy["type"].rsplit(".", 1)[-1].replace("_", " ").title(),
                    "text": (policy.get("description") or {}).get("plain"),
                }
                for policy in policies or []
            ],
        }
    )
    return {"type": "product", "product": detail}


def capabilities(
    profile_version: str, merchant_name: str, capabilities: dict[str, dict], currency: str | None
) -> dict[str, Any]:
    """The negotiated capabilities, as shown by the frontend's capabilities card."""
    return {
        "type": "capabilities",
        "version": profile_version,
        "business": {"name": merchant_name, "currency": currency},
        "capabilities": [
            {"name": name, "version": entry["version"], "spec": entry.get("spec")}
            for name, entry in sorted(capabilities.items())
        ],
        "payment_handlers": [],
    }
