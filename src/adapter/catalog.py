"""Catalog operations: search_catalog, lookup_catalog and get_product.

These are transport-agnostic: the REST and MCP bindings validate the request
into the official UCP SDK models, negotiate, and then call into this module.

Filtering notes for the SingOn store:

* A single category filter is sent to the store (its category filter already
  includes sub-categories). Several categories (OR) are matched locally.
* The store's own price filter is broken, so price filters are applied here.

Because some filtering is local, search walks the store's pages itself and
the pagination cursor records the exact position reached in the store.
"""

import asyncio
import base64
import binascii
import json
import time
from dataclasses import dataclass, replace

from ucp_sdk.models.schemas.common.types.context import Context
from ucp_sdk.models.schemas.common.types.error_response import ErrorResponse
from ucp_sdk.models.schemas.common.types.message_error import MessageError
from ucp_sdk.models.schemas.common.types.message_info import MessageInfo
from ucp_sdk.models.schemas.common.types.pagination import Response as PaginationResponse
from ucp_sdk.models.schemas.shopping import catalog_lookup, catalog_search
from ucp_sdk.models.schemas.shopping.types.product import Product
from ucp_sdk.models.schemas.shopping.types.search_filters import SearchFilters
from ucp_sdk.models.schemas.ucp import ResponseCatalogSchema

from .mapping import parse_id, to_product, variant_id
from .selection import detail_product
from .store import StoreClient

DEFAULT_PAGE_SIZE = 10  # recommended default from the pagination contract
MAX_PAGE_SIZE = 50
MAX_LOOKUP_IDS = 50  # the spec asks for at least 10
STORE_PAGE_SIZE = 50
MAX_STORE_PAGES_PER_SEARCH = 10  # bounds the work for heavily filtered searches
CATEGORY_CACHE_SECONDS = 3600


class CatalogRequestError(Exception):
    """The request is invalid (REST 400 / JSON-RPC -32602)."""

    def __init__(self, code: str, content: str):
        super().__init__(content)
        self.code = code
        self.content = content


@dataclass(frozen=True)
class _Cursor:
    page: int  # store page number (1-based)
    offset: int  # records of that page already consumed

    def encode(self) -> str:
        raw = json.dumps({"page": self.page, "offset": self.offset}).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    @classmethod
    def decode(cls, token: str) -> "_Cursor":
        try:
            data = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
            cursor = cls(page=int(data["page"]), offset=int(data["offset"]))
        except (ValueError, KeyError, TypeError, binascii.Error):
            raise CatalogRequestError("invalid_cursor", "The pagination cursor is not valid.") from None
        if cursor.page < 1 or cursor.offset < 0:
            raise CatalogRequestError("invalid_cursor", "The pagination cursor is not valid.")
        return cursor


@dataclass(frozen=True)
class _Filters:
    """Filters that are evaluated locally, on mapped UCP products."""

    price_min: int | None = None
    price_max: int | None = None
    categories: tuple[str, ...] = ()

    @property
    def active(self) -> bool:
        return self.price_min is not None or self.price_max is not None or bool(self.categories)

    def apply(self, product: Product) -> Product | None:
        """Keep only matching variants; None when the product is excluded."""
        if self.categories and not any(
            _in_category(category.value, wanted)
            for category in product.categories or []
            for wanted in self.categories
        ):
            return None
        variants = [
            v for v in product.variants
            if (self.price_min is None or v.price.amount >= self.price_min)
            and (self.price_max is None or v.price.amount <= self.price_max)
        ]
        if not variants:
            return None
        return product.model_copy(update={"variants": variants})


def _in_category(value: str, wanted: str) -> bool:
    """"A > B > C" is in "A > B > C" and in its ancestors "A > B" and "A"."""
    value, wanted = value.casefold(), wanted.strip().casefold()
    return value == wanted or value.startswith(f"{wanted} > ")


class Catalog:
    def __init__(self, store: StoreClient, store_currency: str, sells_without_stock: bool = False):
        self._store = store
        self._currency = store_currency
        self._sells_without_stock = sells_without_stock
        self._category_children: dict[int | None, tuple[float, list[dict]]] = {}

    # ------------------------------------------------------------------ search

    async def search(
        self, request: catalog_search.SearchRequest, ucp: ResponseCatalogSchema
    ) -> catalog_search.SearchResponse:
        query = (request.query or "").strip()
        filters = request.filters
        if not query and not _has_filters(filters):
            raise CatalogRequestError(
                "invalid_request", "A search needs a non-empty query or at least one filter."
            )

        limit = min((request.pagination and request.pagination.limit) or DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE)
        cursor = (
            _Cursor.decode(request.pagination.cursor)
            if request.pagination and request.pagination.cursor
            else _Cursor(page=1, offset=0)
        )
        messages: list[MessageInfo] = []
        local = self._local_filters(filters, request.context, messages)

        # A single category is delegated to the store; several are matched locally.
        category_id = None
        if len(local.categories) == 1:
            category_id = await self._category_id(local.categories[0])
            if category_id is None:  # unknown category: nothing can match
                return catalog_search.SearchResponse(
                    ucp=ucp,
                    products=[],
                    pagination=PaginationResponse(has_next_page=False),
                    messages=messages or None,
                )
            local = replace(local, categories=())

        products: list[Product] = []
        page, offset = cursor.page, cursor.offset
        more, total = True, None
        for _ in range(MAX_STORE_PAGES_PER_SEARCH):
            records, info = await self._store.list_products(
                search=query or None, category_id=category_id, page=page, per_page=STORE_PAGE_SIZE
            )
            total = info.get("total")
            while offset < len(records) and len(products) < limit:
                product = local.apply(self._to_product(records[offset]))
                offset += 1
                if product is not None:
                    products.append(product)
            if offset >= len(records):  # this store page is fully consumed
                if not info.get("has_next"):
                    more = False
                    break
                page, offset = page + 1, 0
            if len(products) >= limit:
                break

        pagination: dict[str, object] = {"has_next_page": more}
        if more:
            pagination["cursor"] = _Cursor(page, offset).encode()
        if not local.active and total is not None:
            pagination["total_count"] = total
        return catalog_search.SearchResponse(
            ucp=ucp,
            products=products,
            pagination=PaginationResponse.model_validate(pagination),
            messages=messages or None,
        )

    # ------------------------------------------------------------------ lookup

    async def lookup(
        self, request: catalog_lookup.LookupRequest, ucp: ResponseCatalogSchema
    ) -> catalog_lookup.LookupResponse:
        ids = list(dict.fromkeys(request.ids))  # duplicates MUST be removed
        if len(ids) > MAX_LOOKUP_IDS:
            raise CatalogRequestError(
                "request_too_large", f"At most {MAX_LOOKUP_IDS} identifiers are accepted per lookup."
            )
        messages: list[MessageInfo] = []
        local = self._local_filters(request.filters, request.context, messages)

        resolved = await asyncio.gather(*(self._resolve(identifier) for identifier in ids))

        # Several identifiers may resolve to the same product: return it once,
        # with one `inputs` entry per identifier on the variant.
        found: dict[int, tuple[dict, list[dict]]] = {}
        for identifier, matches in zip(ids, resolved, strict=True):
            if not matches:
                messages.append(MessageInfo(type="info", code="not_found", content=identifier))
            for record, match in matches:
                found.setdefault(record["id"], (record, []))[1].append({"id": identifier, "match": match})

        products = []
        for record, inputs in found.values():
            product = local.apply(self._to_product(record))
            if product is None:
                continue
            data = product.model_dump(mode="json", by_alias=True, exclude_none=True)
            for variant in data["variants"]:
                variant["inputs"] = inputs
            products.append(catalog_lookup.Product.model_validate(data))

        return catalog_lookup.LookupResponse(ucp=ucp, products=products, messages=messages or None)

    # ------------------------------------------------------------- get_product

    async def get_product(
        self, request: catalog_lookup.GetProductRequest, ucp: ResponseCatalogSchema
    ) -> catalog_lookup.GetProductResponse | ErrorResponse:
        parsed = parse_id(request.id)
        record = await self._store.get_product(parsed[1]) if parsed else None
        if record is None:
            return _error(ucp, "not_found", f"Product not found: {request.id}", "unrecoverable")

        messages: list[MessageInfo] = []
        local = self._local_filters(request.filters, request.context, messages)
        product = self._to_product(record)
        requested_variant = variant_id(record["id"]) if parsed[0] == "variant" else None
        detail = detail_product(product, request.selected, request.preferences, requested_variant)

        filtered = local.apply(detail)
        if filtered is None:
            return _error(
                ucp, "not_found", f"No variant of {request.id} matches the requested filters.", "recoverable"
            )
        return catalog_lookup.GetProductResponse(ucp=ucp, product=filtered, messages=messages or None)

    # ----------------------------------------------------------------- helpers

    def _to_product(self, record: dict) -> Product:
        return to_product(record, self._sells_without_stock)

    def _local_filters(
        self, filters: SearchFilters | None, context: Context | None, messages: list[MessageInfo]
    ) -> _Filters:
        """Collect the request filters that are evaluated on mapped products.

        Price filter values are denominated in context.currency, so they are
        applied only when that matches the store currency (or is absent).
        """
        if filters is None:
            return _Filters()
        categories = tuple(c.strip() for c in filters.categories or [] if c.strip())
        price = filters.price
        if price is None or (price.min is None and price.max is None):
            return _Filters(categories=categories)
        if price.min is not None and price.max is not None and price.min > price.max:
            raise CatalogRequestError("invalid_request", "filters.price.min must not exceed filters.price.max.")
        if context and context.currency and context.currency.upper() != self._currency:
            messages.append(
                MessageInfo(
                    type="info",
                    code="price_filter_ignored",
                    content=f"Price filter ignored: prices are in {self._currency} and currency "
                    f"conversion from {context.currency.upper()} is not supported.",
                )
            )
            return _Filters(categories=categories)
        return _Filters(price_min=price.min, price_max=price.max, categories=categories)

    async def _resolve(self, identifier: str) -> list[tuple[dict, str]]:
        """Resolve one lookup identifier to (record, match) pairs.

        Product IDs resolve as "featured", variant IDs and SKUs as "exact".
        """
        if not identifier.strip():
            return []
        parsed = parse_id(identifier)
        if parsed:
            kind, record_id = parsed
            record = await self._store.get_product(record_id)
            return [(record, "featured" if kind == "product" else "exact")] if record else []

        # Secondary identifier: an exact SKU match (sku is a field on returned variants).
        records, _ = await self._store.list_products(search=identifier, per_page=STORE_PAGE_SIZE)
        return [(record, "exact") for record in records if record.get("sku") and record["sku"] == identifier]

    async def _category_id(self, path: str) -> int | None:
        """Resolve "A > B > C" to the store category ID by walking the tree."""
        parent = None
        for name in (part.strip().casefold() for part in path.split(">")):
            children = await self._children(parent)
            match = next((c for c in children if c["name"].casefold() == name), None)
            if match is None:
                return None
            parent = match["id"]
        return parent

    async def _children(self, parent_id: int | None) -> list[dict]:
        cached = self._category_children.get(parent_id)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        children = await self._store.list_categories(parent_id)
        self._category_children[parent_id] = (time.monotonic() + CATEGORY_CACHE_SECONDS, children)
        return children


def _has_filters(filters: SearchFilters | None) -> bool:
    if filters is None:
        return False
    has_price = filters.price is not None and (filters.price.min is not None or filters.price.max is not None)
    return has_price or any(c.strip() for c in filters.categories or [])


def _error(ucp: ResponseCatalogSchema, code: str, content: str, severity: str) -> ErrorResponse:
    envelope = ucp.model_dump(mode="json", by_alias=True, exclude_none=True) | {"status": "error"}
    return ErrorResponse(
        ucp=envelope,
        messages=[MessageError(type="error", code=code, content=content, severity=severity)],
    )
