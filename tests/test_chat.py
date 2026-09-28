"""Chat engine: message parsing, block shapes and routing to UCP operations."""

import asyncio

import pytest

from service import blocks
from service.chat import ChatEngine, _singular, keywords, ordinal, parse_price
from service.ucp_client import Merchant


@pytest.mark.parametrize(
    ("text", "low", "high", "words"),
    [
        ("power bank under Rs 5,000", None, 500000, ["power", "bank"]),
        ("earbuds between 2000 and 4k", 200000, 400000, ["earbuds"]),
        ("cameras above rs. 10000", 1000000, None, ["cameras"]),
        ("anything under 1000", None, 100000, []),
    ],
)
def test_price_and_keywords(text, low, high, words):
    parsed_low, parsed_high, rest = parse_price(text, "NPR")
    assert (parsed_low, parsed_high) == (low, high)
    assert keywords(rest) == words


def test_ordinals_and_singulars():
    assert ordinal("tell me about the second one") == 2
    assert ordinal("the last one") == -1
    assert ordinal("#3") == 3
    assert ordinal("power banks") is None
    assert [_singular(w) for w in ["watches", "batteries", "banks", "glass"]] == ["watch", "battery", "bank", "glass"]


def ucp_product(number, title="Item", price=100000, options=None):
    variant = {
        "id": f"var_{number}", "title": options[0]["values"][0]["label"] if options else title,
        "description": {"plain": title}, "price": {"amount": price, "currency": "NPR"},
        "availability": {"available": True, "status": "in_stock"}, "sku": f"SKU-{number}",
    }
    return {
        "id": f"prod_{number}", "title": title, "description": {"plain": title},
        "categories": [{"value": "Audio > Earbuds", "taxonomy": "merchant"}],
        "price_range": {"min": variant["price"], "max": variant["price"]},
        "media": [{"type": "image", "url": f"https://img/{number}"}],
        "options": options, "variants": [variant],
    }


def test_product_card_shape():
    card = blocks.product_card(ucp_product(1, "Buds"))
    assert card["id"] == "prod_1" and card["image"] == "https://img/1"
    assert card["price"] == {"amount": 100000, "currency": "NPR"}
    assert card["category"] == "Earbuds" and card["variant_count"] == 1
    assert card["variants"][0]["available"] is True


class FakeClient:
    """Records operations instead of calling a merchant."""

    def __init__(self):
        self.calls = []
        self.catalog = [ucp_product(1, "Atom Buds"), ucp_product(2, "Boost Power Bank")]

    async def discover(self, origin):
        caps = {"dev.ucp.shopping.catalog.search": {"version": "2026-08-25"}}
        return Merchant(origin, "2026-08-25", caps, {"rest": "http://merchant/ucp"})

    async def call(self, merchant, operation, payload, transport):
        self.calls.append((operation, payload))
        if operation == "search_catalog":
            query = (payload.get("query") or "").lower()
            found = [p for p in self.catalog if query and query in p["title"].lower()]
            return {"ucp": {"version": "2026-08-25"}, "products": found, "pagination": {"has_next_page": False}}
        if operation == "get_product":
            product = next(p for p in self.catalog if p["id"] == payload["id"])
            return {"ucp": {"version": "2026-08-25"}, "product": product}
        return {"ucp": {"version": "2026-08-25"}, "products": self.catalog}


def turn(engine, message, session_id=None):
    return asyncio.run(engine.reply(message, session_id))


def test_search_then_detail_by_ordinal():
    client = FakeClient()
    engine = ChatEngine(client, "http://merchant", "SingOn", "NPR", "rest")
    first = turn(engine, "power bank under Rs 5,000")
    assert client.calls[0] == (
        "search_catalog",
        {
            "pagination": {"limit": 8},
            "context": {"currency": "NPR"},
            "query": "power bank",
            "filters": {"price": {"max": 500000}},
        },
    )
    assert [b["type"] for b in first["blocks"]] == ["text", "products"]

    second = turn(engine, "tell me about the first one", first["session_id"])
    assert client.calls[-1][0] == "get_product" and client.calls[-1][1]["id"] == "prod_2"
    assert second["blocks"][0]["type"] == "product"


def test_capabilities_cart_and_lookup_routes():
    client = FakeClient()
    engine = ChatEngine(client, "http://merchant", "SingOn", "NPR", "rest")
    capabilities = turn(engine, "What can the merchant do?")
    assert capabilities["blocks"][1]["type"] == "capabilities" and client.calls == []

    cart = turn(engine, "Add the Atom Buds")
    assert cart["blocks"][0]["type"] == "notice" and client.calls == []

    turn(engine, "prod_1 and prod_2")
    assert client.calls[-1] == ("lookup_catalog", {"ids": ["prod_1", "prod_2"], "context": {"currency": "NPR"}})


def test_no_match_falls_back_to_category_filter():
    client = FakeClient()
    engine = ChatEngine(client, "http://merchant", "SingOn", "NPR", "rest")
    turn(engine, "cameras")
    retried = [payload for operation, payload in client.calls if operation == "search_catalog"]
    assert retried[1]["filters"] == {"categories": ["Cameras"]} and "query" not in retried[1]
