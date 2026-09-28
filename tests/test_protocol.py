import asyncio

import pytest

from adapter.mapping import parse_id, to_product
from adapter.negotiation import NegotiationError, profile_from_header, profile_from_meta
from ucp_common.money import to_minor_units
from ucp_common.negotiation import intersect_capabilities, schema_matches_namespace
from ucp_common.profiles import ProfileFetchError, _check_url


def test_minor_units_follow_iso_4217_exponents():
    assert to_minor_units(7999.0, "NPR") == 799900
    assert to_minor_units(0.1 + 0.2, "USD") == 30
    assert to_minor_units(1200, "JPY") == 1200
    assert to_minor_units(1.2345, "KWD") == 1235


def test_ids_round_trip():
    assert parse_id("prod_12") == ("product", 12)
    assert parse_id("var_7") == ("variant", 7)
    assert parse_id("SKU-1") is None
    assert parse_id("prod_") is None


def test_record_maps_to_product_with_one_variant():
    record = {
        "id": 42, "variant_id": 42, "name": "[ABC-1] Earbuds (black)", "sku": "ABC-1", "barcode": "",
        "description": "", "description_html": "", "price": 3999.0, "currency": "NPR",
        "category": {"id": 3, "name": "Earbuds"},
        "category_path": [{"id": 1, "name": "Audio"}, {"id": 3, "name": "Earbuds"}],
        "images": [{"url": "https://img/2", "main": False}, {"url": "https://img/1", "main": True}],
        "attributes": [{"name": "Color", "values": ["black"]}], "stock": 0.0,
    }
    product = to_product(record)
    assert product.id == "prod_42"
    assert product.title == "Earbuds (black)"
    assert product.description.plain == "Earbuds (black)"  # fallback when the store has none
    assert product.categories[0].value == "Audio > Earbuds"
    assert str(product.media[0].url) == "https://img/1"  # main image first
    [variant] = product.variants
    assert variant.id == "var_42" and variant.sku == "ABC-1"
    assert variant.price.amount == 399900
    assert variant.availability.available is False
    assert [(o.name, o.label) for o in variant.options] == [("Color", "black")]


def test_ucp_agent_header_parsing():
    assert profile_from_header('profile="https://p.example/.well-known/ucp"') == "https://p.example/.well-known/ucp"
    assert profile_from_header('a=1, profile="https://p.example/x"') == "https://p.example/x"
    with pytest.raises(NegotiationError):
        profile_from_header(None)
    with pytest.raises(NegotiationError):
        profile_from_meta({"ucp-agent": {}})


@pytest.mark.parametrize(
    ("name", "host", "accepted"),
    [  # the table from the specification's Authority Binding section
        ("dev.ucp.shopping.checkout", "ucp.dev", True),
        ("dev.ucp.shopping.checkout", "shopping.ucp.dev", True),
        ("com.example.payments.installments", "example.com", True),
        ("com.example.pay", "pay.example.com", True),
        ("com.example.pay", "example.com", True),
        ("com.example.pay", "evil.example", False),
        ("dev.ucp.shopping.checkout", "evil.example", False),
        ("com.examplecorp.pay", "example.com", False),
        ("com.example.pay", "cdn.example.com", False),
        ("dev.ucp.shopping.checkout", "evil.ucp.dev", False),
        ("dev.ucp.shopping.checkout", "ucp.dev.", True),  # trailing dot is stripped
    ],
)
def test_namespace_binding(name, host, accepted):
    assert schema_matches_namespace(name, f"https://{host}/schema.json") is accepted


@pytest.mark.parametrize(
    "url",
    ["http://ucp.dev/x.json", "https://ucp.dev@evil.example/x.json", "https://203.0.113.10/x.json",
     "https://localhost/x.json", None],
)
def test_namespace_binding_rejects_invalid_schema_urls(url):
    assert not schema_matches_namespace("dev.ucp.shopping.checkout", url)


@pytest.mark.parametrize("identifier", ["prod_²", "prod_٣", "prod_" + "9" * 5000, "prod_-1", "prod_1.5"])
def test_malformed_ids_are_not_parsed(identifier):
    assert parse_id(identifier) is None


def test_intersection_selects_latest_shared_version_and_prunes_orphans():
    business = {
        "a": [{"version": "2026-01-01"}, {"version": "2026-02-01"}],
        "b": [{"version": "2026-01-01"}],
        "ext": [{"version": "2026-01-01", "extends": "b"}],
    }
    platform = {
        "a": [{"version": "2026-01-01"}, {"version": "2026-02-01"}],
        "b": [{"version": "2025-12-01"}],  # no shared version -> dropped
        "ext": [{"version": "2026-01-01"}],
    }
    active = intersect_capabilities(business, platform)
    assert set(active) == {"a"}
    assert active["a"]["version"] == "2026-02-01"


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com:99999/.well-known/ucp",  # invalid port
        f"https://{'a' * 70}.example/.well-known/ucp",  # label longer than 63 characters
        "https://10.1.2.3/.well-known/ucp",  # private address
        "http://example.com/.well-known/ucp",  # plain HTTP outside loopback
        "ftp://example.com/ucp",
    ],
)
def test_unsafe_or_invalid_profile_urls_are_rejected(url):
    with pytest.raises(ProfileFetchError) as error:
        asyncio.run(_check_url(url))
    assert error.value.code == "invalid_profile_url"


def test_zero_stock_is_backorder_when_the_store_sells_without_stock():
    record = {
        "id": 1, "name": "Buds", "price": 10.0, "currency": "NPR", "images": [], "attributes": [], "stock": 0.0,
    }
    backorder = to_product(record, sells_without_stock=True).variants[0].availability
    assert (backorder.available, backorder.status) == (True, "backorder")
    sold_out = to_product(record).variants[0].availability
    assert (sold_out.available, sold_out.status) == (False, "out_of_stock")
    in_stock = to_product({**record, "stock": 3.0}, sells_without_stock=True).variants[0].availability
    assert (in_stock.available, in_stock.status) == (True, "in_stock")
