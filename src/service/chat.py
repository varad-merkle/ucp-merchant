"""Chat engine: turns a shopper's message into UCP Catalog calls.

The rules are deliberately simple and deterministic (no LLM):

    "what can the merchant do?"          -> discovery (capabilities card)
    "tell me about the second one"       -> get_product (on the last results)
    "in black"                           -> get_product with `selected` options
    "prod_2510 and prod_2504"            -> lookup_catalog
    "show more"                          -> search_catalog with the next cursor
    "more in Power Banks"                -> search_catalog with a category filter
    "power bank under Rs 5,000"          -> search_catalog with query + price filter

Cart, checkout and orders are not implemented yet; those messages get a notice.
"""

import re
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from ucp_common.money import to_minor_units

from . import blocks
from .ucp_client import Merchant, MerchantError, UcpClient

PAGE_SIZE = 8
MAX_SESSIONS = 500

EMPTY_STATE = {"cart_count": 0, "cart_subtotal": 0, "checkout_id": None, "order_id": None}

CAPABILITIES_RE = re.compile(
    r"\b(capabilit\w*|what can (the |this )?(merchant|store|shop) do|discovery|what do you support)\b", re.I
)
GREETING_RE = re.compile(r"^\s*(hi|hello|hey|namaste|help|start|what can you do)\b[\s!?.]*$", re.I)
COMMERCE_RE = re.compile(
    r"\b(add|cart|checkout|check out|pay|payment|remove)\b|\b(place|my|track)\s+(the\s+|an\s+)?order\b", re.I
)
MORE_RE = re.compile(r"^\s*(show |load |see )?(more|next( page)?)\s*[.!]?\s*$", re.I)
MORE_IN_RE = re.compile(r"^\s*(show )?more (in|from) (?P<category>.+?)\s*$", re.I)
OPTION_RE = re.compile(r"^\s*in (?P<label>[\w .+/-]{1,40}?)\s*$", re.I)
DETAIL_RE = re.compile(
    r"^\s*(tell me (more )?about|more about|details? (of|for|on|about)|show me details (of|for)|describe|"
    r"info(rmation)? (on|about))\s+(the\s+)?(?P<target>.+?)\s*[?.!]?\s*$",
    re.I,
)
IDENTIFIER_RE = re.compile(r"\b(?:prod|var)_\d+\b")

ORDINALS = {
    "first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3, "fourth": 4, "4th": 4,
    "fifth": 5, "5th": 5, "sixth": 6, "6th": 6, "seventh": 7, "7th": 7, "eighth": 8, "8th": 8, "last": -1,
}

_NUMBER = r"(?:rs\.?|npr|₹|रु\.?)?\s*(\d[\d,]*(?:\.\d+)?)\s*(k)?"
PRICE_BETWEEN_RE = re.compile(rf"\bbetween\s+{_NUMBER}\s+(?:and|to|-)\s+{_NUMBER}", re.I)
PRICE_MAX_RE = re.compile(rf"\b(?:under|below|less than|upto|up to|within|max(?:imum)?|cheaper than)\s+{_NUMBER}", re.I)
PRICE_MIN_RE = re.compile(rf"\b(?:over|above|more than|at least|min(?:imum)?|from)\s+{_NUMBER}", re.I)

FILLER = {
    "show", "me", "find", "search", "for", "i", "want", "need", "looking", "look", "get", "some", "any",
    "anything", "a", "an", "the", "please", "products", "product", "items", "item", "with", "price",
    "priced", "cost", "costing", "and", "or", "of", "in", "on", "to", "is", "are", "you", "have", "do",
    "can", "buy", "rs", "npr", "only", "something", "stuff", "all", "list", "what", "which", "good",
}


@dataclass
class Session:
    id: str
    products: list[dict] = field(default_factory=list)
    """UCP products last shown, in display order (for "the second one")."""
    last_search: dict | None = None
    """The last search request and its next-page cursor."""
    next_cursor: str | None = None
    detail: dict | None = None
    """The UCP product last shown in detail (for "in <option>")."""
    touched: float = field(default_factory=time.monotonic)


def _amount(number: str, thousands: str | None, currency: str) -> int:
    value = float(number.replace(",", "")) * (1000 if thousands else 1)
    return to_minor_units(value, currency)


def parse_price(text: str, currency: str) -> tuple[int | None, int | None, str]:
    """Extract a price range (minor units) and return the text without it."""
    low = high = None
    if match := PRICE_BETWEEN_RE.search(text):
        low, high = _amount(match[1], match[2], currency), _amount(match[3], match[4], currency)
        text = text.replace(match[0], " ")
    if match := PRICE_MAX_RE.search(text):
        high = _amount(match[1], match[2], currency)
        text = text.replace(match[0], " ")
    if match := PRICE_MIN_RE.search(text):
        low = _amount(match[1], match[2], currency)
        text = text.replace(match[0], " ")
    if low is not None and high is not None and low > high:
        low, high = high, low
    return low, high, text


def keywords(text: str) -> list[str]:
    words = re.findall(r"[\w&+-]+", text.lower())
    return [w for w in words if w not in FILLER and not w.isdigit()]


def ordinal(text: str) -> int | None:
    lowered = text.lower()
    for word, position in ORDINALS.items():
        if re.search(rf"\b{word}\b", lowered):
            return position
    if match := re.search(r"(?:#|number |no\.? ?)(\d+)\b", lowered):
        return int(match[1])
    return None


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("ches", "shes", "xes", "sses")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


class ChatEngine:
    def __init__(self, client: UcpClient, merchant_origin: str, merchant_name: str, currency: str, transport: str):
        self._client = client
        self._origin = merchant_origin
        self._merchant_name = merchant_name
        self._currency = currency
        self._transport = transport
        self._sessions: OrderedDict[str, Session] = OrderedDict()

    # ---------------------------------------------------------------- sessions

    def _session(self, session_id: str | None) -> Session:
        session = self._sessions.get(session_id or "")
        if session is None:
            session = Session(id=str(uuid.uuid4()))
            self._sessions[session.id] = session
        self._sessions.move_to_end(session.id)
        session.touched = time.monotonic()
        while len(self._sessions) > MAX_SESSIONS:
            self._sessions.popitem(last=False)
        return session

    # -------------------------------------------------------------------- turn

    async def reply(self, message: str, session_id: str | None) -> dict[str, Any]:
        session = self._session(session_id)
        try:
            merchant = await self._client.discover(self._origin)
            result, suggestions = await self._route(message.strip(), session, merchant)
        except MerchantError as exc:
            result = [blocks.notice("error", f"The merchant could not be reached: {exc.detail}")]
            suggestions = ["Try again", "What can the merchant do?"]
        return {"session_id": session.id, "blocks": result, "suggestions": suggestions, "state": EMPTY_STATE}

    async def _route(self, message: str, session: Session, merchant: Merchant) -> tuple[list[dict], list[str]]:
        if not message or GREETING_RE.match(message):
            return self._help(), ["Power bank under Rs 5,000", "Wireless earbuds", "What can the merchant do?"]

        if CAPABILITIES_RE.search(message):
            block = blocks.capabilities(merchant.version, self._merchant_name, merchant.capabilities, self._currency)
            intro = blocks.text(f"**{self._merchant_name}** supports these UCP capabilities with this assistant:")
            return [intro, block], ["Show me power banks", "Smart watches under Rs 10,000"]

        if COMMERCE_RE.search(message):
            return [
                blocks.notice(
                    "info",
                    "Cart, checkout and orders aren't enabled yet — only the catalog capability is live. "
                    "You can keep browsing and asking about products.",
                )
            ], ["Tell me about the first one", "Show more"]

        if MORE_RE.match(message):
            return await self._more(session)

        if (match := OPTION_RE.match(message)) and session.detail:
            return await self._select_option(session, match["label"])

        if match := MORE_IN_RE.match(message):
            return await self._search(session, query=None, categories=[self._category_path(session, match["category"])])

        identifiers = IDENTIFIER_RE.findall(message)
        if len(identifiers) > 1:
            return await self._lookup(session, identifiers)
        if len(identifiers) == 1:
            return await self._detail(session, identifiers[0])

        if match := DETAIL_RE.match(message):
            product_id = self._resolve_product(session, match["target"])
            if product_id:
                return await self._detail(session, product_id)
            message = match["target"]  # not something we showed: search for it instead
        elif ordinal(message) is not None and session.products:
            if product_id := self._resolve_product(session, message):
                return await self._detail(session, product_id)

        low, high, rest = parse_price(message, self._currency)
        words = keywords(rest)
        if not words and low is None and high is None:
            return self._help(), ["Power bank under Rs 5,000", "What can the merchant do?"]
        return await self._search(session, query=" ".join(words) or None, low=low, high=high)

    # --------------------------------------------------------------- handlers

    def _help(self) -> list[dict]:
        return [
            blocks.text(
                f"I can search **{self._merchant_name}**'s live catalog over UCP. Try:\n\n"
                "- *power bank under Rs 5,000* — search with a price filter\n"
                "- *tell me about the second one* — full product detail\n"
                "- *show more* — next page of results\n"
                "- *what can the merchant do?* — the negotiated capabilities"
            )
        ]

    async def _call(self, operation: str, payload: dict) -> dict:
        merchant = await self._client.discover(self._origin)
        return await self._client.call(merchant, operation, payload, self._transport)

    async def _search(
        self,
        session: Session,
        query: str | None,
        low: int | None = None,
        high: int | None = None,
        categories: list[str] | None = None,
    ) -> tuple[list[dict], list[str]]:
        request: dict[str, Any] = {"pagination": {"limit": PAGE_SIZE}, "context": {"currency": self._currency}}
        if query:
            request["query"] = query
        filters: dict[str, Any] = {}
        if low is not None or high is not None:
            filters["price"] = {k: v for k, v in (("min", low), ("max", high)) if v is not None}
        if categories:
            filters["categories"] = categories
        if filters:
            request["filters"] = filters

        response = await self._call("search_catalog", request)
        # The store matches product names literally. When nothing matched, retry
        # simpler forms of the query, then the query as a category name
        # ("cameras" -> filters.categories ["Cameras"]).
        if not response.get("products") and query and not categories:
            for retry in self._fallback_requests(request, query):
                response = await self._call("search_catalog", retry)
                if response.get("products"):
                    request = retry
                    break
        return self._show_results(session, request, response, first_page=True)

    @classmethod
    def _fallback_requests(cls, request: dict, query: str) -> list[dict]:
        # A category match beats a partial name match, so categories go first.
        retries = []
        by_category = {k: v for k, v in request.items() if k != "query"}
        for name in dict.fromkeys([query, " ".join(_singular(w) for w in query.split())]):
            filters = {**(request.get("filters") or {}), "categories": [name.title()]}
            retries.append({**by_category, "filters": filters})
        retries += [{**request, "query": q} for q in cls._fallback_queries(query)]
        return retries

    @staticmethod
    def _fallback_queries(query: str | None) -> list[str]:
        if not query:
            return []
        words = query.split()
        options = [" ".join(_singular(w) for w in words)]
        if len(words) > 1:
            options += sorted({_singular(w) for w in words}, key=len, reverse=True)[:2]
        return [o for o in dict.fromkeys(options) if o != query]

    async def _more(self, session: Session) -> tuple[list[dict], list[str]]:
        if not session.last_search or not session.next_cursor:
            return [blocks.text("There are no more results for the last search.")], ["Power bank under Rs 5,000"]
        request = {**session.last_search}
        request["pagination"] = {"limit": PAGE_SIZE, "cursor": session.next_cursor}
        response = await self._call("search_catalog", request)
        return self._show_results(session, request, response, first_page=False)

    def _show_results(
        self, session: Session, request: dict, response: dict, first_page: bool
    ) -> tuple[list[dict], list[str]]:
        products = response.get("products") or []
        pagination = response.get("pagination") or {}
        session.last_search = {k: v for k, v in request.items() if k != "pagination"}
        session.next_cursor = pagination.get("cursor") if pagination.get("has_next_page") else None
        result = blocks.notices(response.get("messages"))

        described = self._describe(request)
        if not products:
            result.insert(0, blocks.text(f"I couldn't find anything {described}. Try different words?"))
            return result, ["Power banks", "Wireless earbuds", "Smart watches"]

        session.products = products
        total = pagination.get("total_count")
        count = f"{len(products)} of {total}" if total else str(len(products))
        heading = f"Here are {count} products {described}:" if first_page else "Here are more:"
        cards = {"type": "products", "products": [blocks.product_card(p) for p in products]}
        result[:0] = [blocks.text(heading), cards]

        suggestions = ["Tell me about the first one"]
        if session.next_cursor:
            suggestions.append("Show more")
        if category := (products[0].get("categories") or [{}])[0].get("value"):
            suggestions.append(f"More in {category.split(' > ')[-1]}")
        return result, suggestions

    def _describe(self, request: dict) -> str:
        parts = [f"for “{request['query']}”"] if request.get("query") else []
        filters = request.get("filters") or {}
        if categories := filters.get("categories"):
            parts.append("in " + ", ".join(c.split(" > ")[-1] for c in categories))
        price = filters.get("price") or {}
        if "min" in price:
            parts.append(f"from {self._money(price['min'])}")
        if "max" in price:
            parts.append(f"up to {self._money(price['max'])}")
        return " ".join(parts) or "for your search"

    def _money(self, amount: int) -> str:
        return f"Rs {amount / 100:,.0f}" if self._currency == "NPR" else f"{amount / 100:,.2f} {self._currency}"

    def _resolve_product(self, session: Session, target: str) -> str | None:
        """Map "the second one" or a product title onto the last results."""
        if not session.products:
            return None
        if (position := ordinal(target)) is not None:
            index = position - 1 if position > 0 else len(session.products) - 1
            return session.products[index]["id"] if 0 <= index < len(session.products) else None
        wanted = target.strip().lower()
        for product in session.products:
            if product["title"].lower() == wanted:
                return product["id"]
        wanted_words = set(keywords(wanted))
        best = max(session.products, key=lambda p: len(wanted_words & set(keywords(p["title"]))))
        return best["id"] if wanted_words & set(keywords(best["title"])) else None

    async def _detail(
        self, session: Session, product_id: str, selected: list[dict] | None = None
    ) -> tuple[list[dict], list[str]]:
        request: dict[str, Any] = {"id": product_id, "context": {"currency": self._currency}}
        if selected:
            request["selected"] = selected
        response = await self._call("get_product", request)
        if response.get("ucp", {}).get("status") == "error":
            return blocks.notices(response.get("messages")), ["Show me power banks"]

        product = response["product"]
        session.detail = product
        result = [blocks.product_detail(product, response.get("policies")), *blocks.notices(response.get("messages"))]
        suggestions = []
        if category := (product.get("categories") or [{}])[0].get("value"):
            suggestions.append(f"More in {category.split(' > ')[-1]}")
        if session.next_cursor:
            suggestions.append("Show more")
        return result, suggestions

    async def _select_option(self, session: Session, label: str) -> tuple[list[dict], list[str]]:
        product = session.detail or {}
        for option in product.get("options") or []:
            for value in option["values"]:
                if value["label"].lower() == label.lower():
                    selected = [{"name": option["name"], "label": value["label"]}]
                    return await self._detail(session, product["id"], selected=selected)
        return [blocks.text(f"“{label}” isn't an option for this product.")], []

    async def _lookup(self, session: Session, identifiers: list[str]) -> tuple[list[dict], list[str]]:
        response = await self._call("lookup_catalog", {"ids": identifiers, "context": {"currency": self._currency}})
        products = response.get("products") or []
        result = blocks.notices(response.get("messages"))
        if products:
            session.products = products
            result[:0] = [
                blocks.text(f"Found {len(products)} of {len(identifiers)} requested products:"),
                {"type": "products", "products": [blocks.product_card(p) for p in products]},
            ]
        return result, ["Tell me about the first one"]

    def _category_path(self, session: Session, name: str) -> str:
        """Expand "Power Banks" to its full path using categories we've already seen."""
        wanted = name.strip().lower()
        for product in [*session.products, *([session.detail] if session.detail else [])]:
            for category in product.get("categories") or []:
                path = category["value"]
                if path.split(" > ")[-1].lower() == wanted or path.lower() == wanted:
                    return path
        return name.strip()
