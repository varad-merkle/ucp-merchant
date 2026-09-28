"""Catalog operations against an in-memory stand-in for the SingOn API."""

import asyncio

import pytest
from ucp_sdk.models.schemas.shopping import catalog_lookup, catalog_search
from ucp_sdk.models.schemas.shopping.types.product import Product
from ucp_sdk.models.schemas.shopping.types.selected_option import SelectedOption
from ucp_sdk.models.schemas.ucp import ResponseCatalogSchema

from adapter.catalog import Catalog, CatalogRequestError
from adapter.selection import detail_product

UCP = ResponseCatalogSchema(version="2026-08-25")


def record(record_id, price, category="Audio", sku=""):
    return {
        "id": record_id, "name": f"Item {record_id}", "sku": sku, "price": price, "currency": "NPR",
        "category_path": [{"name": category}], "images": [], "attributes": [], "stock": 5,
    }


class FakeStore:
    def __init__(self, records):
        self.records = records
        self.categories = {None: [{"id": 1, "name": "Audio"}, {"id": 2, "name": "Video"}]}

    async def list_products(self, *, search=None, category_id=None, page=1, per_page=50):
        items = [
            r for r in self.records
            if not search or search.lower() in r["name"].lower() or search == r["sku"]
        ]
        if category_id is not None:
            name = {1: "Audio", 2: "Video"}[category_id]
            items = [r for r in items if r["category_path"][0]["name"] == name]
        start = (page - 1) * per_page
        return items[start:start + per_page], {"total": len(items), "has_next": start + per_page < len(items)}

    async def get_product(self, record_id):
        return next((r for r in self.records if r["id"] == record_id), None)

    async def list_categories(self, parent_id=None):
        return self.categories.get(parent_id, [])


def run(coro):
    return asyncio.run(coro)


def search(catalog, **body):
    return run(catalog.search(catalog_search.SearchRequest.model_validate(body), UCP))


def test_search_paginates_with_cursor_across_store_pages():
    catalog = Catalog(FakeStore([record(i, 10 + i) for i in range(1, 121)]), "NPR")
    seen, cursor = [], None
    while True:
        body = {"query": "item", "pagination": {"limit": 45, **({"cursor": cursor} if cursor else {})}}
        response = search(catalog, **body)
        seen += [p.id for p in response.products]
        if not response.pagination.has_next_page:
            break
        cursor = response.pagination.cursor
    assert seen == [f"prod_{i}" for i in range(1, 121)]


def test_price_filter_is_applied_locally_in_minor_units():
    catalog = Catalog(FakeStore([record(1, 50), record(2, 150), record(3, 250)]), "NPR")
    response = search(catalog, query="item", filters={"price": {"min": 10000, "max": 20000}})
    assert [p.id for p in response.products] == ["prod_2"]
    assert response.pagination.total_count is None  # unknown once filtering is local


def test_price_filter_in_another_currency_is_ignored_with_message():
    catalog = Catalog(FakeStore([record(1, 50), record(2, 150)]), "NPR")
    response = search(catalog, query="item", filters={"price": {"max": 1}}, context={"currency": "USD"})
    assert len(response.products) == 2
    assert response.messages[0].code == "price_filter_ignored"


def test_category_filters_single_and_multiple():
    catalog = Catalog(FakeStore([record(1, 1, "Audio"), record(2, 1, "Video"), record(3, 1, "Other")]), "NPR")
    assert [p.id for p in search(catalog, filters={"categories": ["Audio"]}).products] == ["prod_1"]
    both = search(catalog, filters={"categories": ["Audio", "Video"]})
    assert [p.id for p in both.products] == ["prod_1", "prod_2"]
    assert search(catalog, filters={"categories": ["Missing"]}).products == []


def test_search_requires_an_input():
    catalog = Catalog(FakeStore([]), "NPR")
    with pytest.raises(CatalogRequestError):
        search(catalog, query="  ")


def test_lookup_correlates_inputs_and_reports_missing_ids():
    catalog = Catalog(FakeStore([record(7, 1, sku="SKU-7")]), "NPR")
    request = catalog_lookup.LookupRequest(ids=["prod_7", "var_7", "SKU-7", "prod_7", "prod_8"])
    response = run(catalog.lookup(request, UCP))
    [product] = response.products
    inputs = [(i.id, i.match) for i in product.variants[0].inputs]
    assert inputs == [("prod_7", "featured"), ("var_7", "exact"), ("SKU-7", "exact")]
    assert [m.content for m in response.messages] == ["prod_8"]


def test_get_product_not_found_is_an_error_envelope():
    catalog = Catalog(FakeStore([]), "NPR")
    response = run(catalog.get_product(catalog_lookup.GetProductRequest(id="prod_1"), UCP))
    assert response.ucp.status == "error"
    assert response.messages[0].severity == "unrecoverable"


def _shirt() -> Product:
    def variant(color, size, available=True):
        return {
            "id": f"v-{color}-{size}", "title": f"{color}/{size}", "description": {"plain": "x"},
            "price": {"amount": 100, "currency": "NPR"}, "availability": {"available": available},
            "options": [{"name": "Color", "label": color}, {"name": "Size", "label": size}],
        }
    return Product.model_validate({
        "id": "p", "title": "Shirt", "description": {"plain": "x"},
        "price_range": {"min": {"amount": 100, "currency": "NPR"}, "max": {"amount": 100, "currency": "NPR"}},
        "options": [
            {"name": "Color", "values": [{"label": "Blue"}, {"label": "Red"}]},
            {"name": "Size", "values": [{"label": "S"}, {"label": "L"}]},
        ],
        "variants": [variant("Blue", "S"), variant("Blue", "L", available=False), variant("Red", "S")],
    })


def test_selection_relaxes_from_the_end_of_preferences():
    detail = detail_product(
        _shirt(), [SelectedOption(name="Color", label="Red"), SelectedOption(name="Size", label="L")], ["Color", "Size"]
    )
    assert [(s.name, s.label) for s in detail.selected] == [("Color", "Red")]  # Size relaxed
    assert [v.id for v in detail.variants] == ["v-Red-S"]


def test_selection_availability_signals():
    detail = detail_product(_shirt(), [SelectedOption(name="Color", label="Blue")], None)
    sizes = {v.label: (v.available, v.exists) for v in detail.options[1].values}
    assert sizes == {"S": (True, True), "L": (False, True)}
    colors = {v.label: (v.available, v.exists) for v in detail.options[0].values}
    assert colors == {"Blue": (True, True), "Red": (True, True)}


def test_variant_id_determines_selection():
    detail = detail_product(_shirt(), [SelectedOption(name="Color", label="Red")], None, "v-Blue-L")
    assert detail.variants[0].id == "v-Blue-L"
    assert [(s.name, s.label) for s in detail.selected] == [("Color", "Blue"), ("Size", "L")]


def test_duplicate_preferences_do_not_break_relaxation():
    detail = detail_product(
        _shirt(),
        [SelectedOption(name="Color", label="Green"), SelectedOption(name="Size", label="XL")],
        ["Color", "Size", "Size"],
    )
    assert detail.selected == []


def test_blank_ids_and_empty_skus_never_match():
    catalog = Catalog(FakeStore([record(1, 1, sku=""), record(2, 1, sku="")]), "NPR")
    response = run(catalog.lookup(catalog_lookup.LookupRequest(ids=["", "  "]), UCP))
    assert response.products == []


def test_inverted_price_range_is_rejected():
    catalog = Catalog(FakeStore([record(1, 1)]), "NPR")
    with pytest.raises(CatalogRequestError):
        search(catalog, query="item", filters={"price": {"min": 500, "max": 100}})
