<<<<<<< HEAD
# UCP Catalog — SingOn

An implementation of the **Catalog** capability of the
[Universal Commerce Protocol](https://ucp.dev) (UCP version `2026-08-25`):

| Capability | Operations | REST | MCP tool |
|---|---|---|---|
| `dev.ucp.shopping.catalog.search` | Search | `POST /catalog/search` | `search_catalog` |
| `dev.ucp.shopping.catalog.lookup` | Batch lookup, Get product | `POST /catalog/lookup`, `POST /catalog/product` | `lookup_catalog`, `get_product` |

Request and response payloads are validated with the official UCP Python SDK
(`ucp-sdk`, generated from the published UCP JSON schemas).

## Why there are two servers

UCP has two roles: a **business** (the merchant) and a **platform** (the agent
or app shopping on the buyer's behalf).

The SingOn store (`https://singon.com.np`) publishes its own `/.well-known/ucp`,
but it does not follow the official profile format and does not implement the
standard catalog endpoints or tools (for example, `POST /catalog/search` returns
404 and its MCP tool is called `ucp.search_products`). So this project contains:

```
 frontend (React + Vite, :5173)            frontend/
      │  POST /api/chat, GET /api/health, GET /api/exchanges
      ▼
 service  — UCP platform (:7000)          src/service
      │  discovery + negotiation, then REST or MCP catalog calls
      ▼
 adapter  — UCP business (:8000)          src/adapter
      │  spec-conformant profile and catalog endpoints
      ▼
 SingOn native API  (/ucp/products, /ucp/categories)
```

* **adapter** makes SingOn behave as a conformant UCP business.
* **service** is a conformant UCP platform and the backend for the frontend.
  It works with any UCP business, not just this adapter.
* **frontend** is a chat UI. It sends plain text to the service, which picks
  the UCP operation and answers with renderable blocks (product cards,
  product detail, capabilities).
* **ucp_common** holds what both sides share: protocol constants, the
  capability intersection algorithm and safe profile fetching.

## Running

Requirements: [uv](https://docs.astral.sh/uv/) and Python 3.12.

```bash
uv sync
uv run main.py adapter      # http://localhost:8000
uv run main.py service      # http://localhost:7000   (second terminal)
```

Then start the frontend (third terminal; Node.js 20+):

```bash
cd frontend
npm install        # first time only
npm run dev        # http://localhost:5173
```

Vite proxies `/api` to the service on port 7000 (override with
`VITE_UCP_CLIENT_URL` in `frontend/.env.local`), so the browser never needs CORS.
Press <kbd>/</kbd> in the UI to open the **protocol log**: every UCP request
and response, with its headers.

Interactive API docs: http://localhost:8000/docs and http://localhost:7000/docs.

Tests: `uv run pytest`.

> Real environment variables take precedence over `.env`. If a terminal was
> opened with older values (e.g. `UCP_SERVICE_MERCHANT_ORIGIN=https://singon.com.np`),
> open a new terminal or unset them first.

## Configuration (`.env`)

| Variable | Default | Purpose |
|---|---|---|
| `UCP_ADAPTER_STORE_BASE_URL` | `https://singon.com.np` | Store whose native API is wrapped |
| `UCP_ADAPTER_STORE_NAME` | `SingOn` | Display name |
| `UCP_ADAPTER_STORE_CURRENCY` | `NPR` | Store currency (used for price filters) |
| `UCP_ADAPTER_PUBLIC_ORIGIN` | `http://localhost:8000` | Origin written into the adapter's profile endpoints |
| `UCP_ADAPTER_REQUEST_TIMEOUT` | `30` | Seconds, calls to the store |
| `UCP_SERVICE_MERCHANT_ORIGIN` | `http://localhost:8000` | Business to discover |
| `UCP_SERVICE_MERCHANT_NAME` | host name | Name shown in the frontend; its slug is the merchant id (`singon`) |
| `UCP_SERVICE_AGENT_PROFILE` | `http://localhost:7000/.well-known/ucp` | This platform's profile URI (sent as `UCP-Agent`) |
| `UCP_SERVICE_TRANSPORT` | `rest` | Default binding: `rest` or `mcp` |
| `UCP_SERVICE_REQUEST_TIMEOUT` | `30` | Seconds, calls to the business |
| `UCP_SERVICE_CURRENCY` | `NPR` | Buyer currency sent as `context.currency`; chat price filters use it |
| `UCP_SERVICE_CORS_ORIGINS` | `http://localhost:5173,http://localhost:3000` | Comma-separated browser origins |

## Walking through one search

1. The frontend calls `POST /api/search?merchant_id=singon` with `{"query": "power bank"}`.
2. **Discovery** (`service/ucp_client.py`): the service fetches
   `http://localhost:8000/.well-known/ucp`, validates it as a business profile
   and selects protocol version `2026-08-25`. It then checks that each capability's
   schema is hosted by its namespace owner (`dev.ucp.*` → `ucp.dev`) and
   intersects the business's capabilities with its own.
3. The service sends `POST http://localhost:8000/ucp/catalog/search` with the
   headers `UCP-Agent: profile="http://localhost:7000/.well-known/ucp"` and
   `Request-Id`. With `?transport=mcp` it calls `tools/call search_catalog`
   on `/ucp/mcp` instead, passing the profile in `meta["ucp-agent"]`.
4. **Negotiation** (`adapter/negotiation.py`): the adapter fetches the platform
   profile, validates it, checks the protocol version and intersects
   capabilities. It confirms `dev.ucp.shopping.catalog.search` is active.
5. **Catalog** (`adapter/catalog.py`): the request is translated to
   `GET /ucp/products?search=power bank` on SingOn, and each record is mapped
   to a UCP product (`adapter/mapping.py`).
6. The response is a standard UCP search response. Its `ucp` envelope names
   the version and the capability used, and it carries `products` and
   `pagination`. The service checks it against the SDK models and returns it
   unchanged.

Example response (trimmed):

```json
{
  "ucp": {
    "version": "2026-08-25",
    "status": "success",
    "capabilities": { "dev.ucp.shopping.catalog.search": [{ "version": "2026-08-25" }] }
  },
  "products": [
    {
      "id": "prod_2529",
      "title": "Ultima Boost 10K Mini 10000mAh ...",
      "description": { "plain": "Ultima Boost 10K Mini 10000mAh ..." },
      "categories": [{ "value": "Mobiles & Tablets > Mobile Accessories > Power Banks", "taxonomy": "merchant" }],
      "price_range": { "min": { "amount": 399900, "currency": "NPR" }, "max": { "amount": 399900, "currency": "NPR" } },
      "media": [{ "type": "image", "url": "https://singon.com.np/web/image/product.product/2529/image_1920" }],
      "variants": [
        {
          "id": "var_2529",
          "sku": "BOOST10KMINI",
          "price": { "amount": 399900, "currency": "NPR" },
          "availability": { "available": true, "status": "in_stock" }
        }
      ]
    }
  ],
  "pagination": { "cursor": "eyJwYWdlIjogMSwgIm9mZnNldCI6IDN9", "has_next_page": true, "total_count": 6 }
}
```

## Talking to the chat

The chat rules are simple and deterministic (`src/service/chat.py`); no LLM is involved.

| You type | UCP operation |
|---|---|
| “power bank under Rs 5,000”, “earbuds between Rs 2,000 and Rs 4,000” | `search_catalog` with query + price filter |
| “smart watches”, “cameras” | `search_catalog`; if the name search finds nothing, retried as a category filter |
| “show more” | `search_catalog` with the next cursor |
| “More in Power Banks” | `search_catalog` with `filters.categories` |
| “tell me about the second one”, clicking a card | `get_product` |
| “in black” (option chip) | `get_product` with `selected` |
| “prod_2510 and prod_2504” | `lookup_catalog` |
| “what can the merchant do?” | discovery: the negotiated capabilities |
| “add …”, “cart”, “checkout” | not enabled yet; only the catalog capability is live |

## Platform API (service, port 7000)

| Method & path | Body | Notes |
|---|---|---|
| `GET /.well-known/ucp` | — | Platform profile |
| `GET /api/merchants` | — | Merchant plus negotiated capabilities and transports |
| `POST /api/search` | UCP search request | `query`, `filters.categories`, `filters.price`, `context`, `pagination` |
| `POST /api/lookup` | UCP lookup request | `ids` (product ID, variant ID or SKU) |
| `POST /api/product` | UCP get-product request | `id`, `selected`, `preferences` |
| `POST /api/chat` | `{"message", "session_id"}` | Chat turn; returns `blocks`, `suggestions`, `session_id` |
| `GET /api/health` | — | Service and merchant status |
| `GET` / `DELETE /api/exchanges` | — | Protocol log of UCP requests and responses |

All catalog endpoints accept `?merchant_id=singon` and `?transport=rest|mcp`.
Business outcomes, including "product not found", come back as HTTP 200 with the
UCP body. Transport failures become an HTTP error with `{"detail": "..."}`.

```bash
curl -X POST "http://localhost:7000/api/search?merchant_id=singon" -H "Content-Type: application/json" \
     -d '{"query": "power bank", "pagination": {"limit": 5}}'

curl -X POST "http://localhost:7000/api/search?transport=mcp" -H "Content-Type: application/json" \
     -d '{"filters": {"categories": ["Mobiles & Tablets > Mobile Accessories > Power Banks"],
                      "price": {"max": 500000}}, "context": {"currency": "NPR"}}'

curl -X POST http://localhost:7000/api/lookup  -H "Content-Type: application/json" -d '{"ids": ["prod_2510", "PB20KMINI-GD"]}'
curl -X POST http://localhost:7000/api/product -H "Content-Type: application/json" -d '{"id": "var_6033"}'
```

## How SingOn data maps to UCP

| SingOn | UCP | Why |
|---|---|---|
| record `2510` | product `prod_2510` with one variant `var_2510` | SingOn exposes every sellable variant as its own record and does not link siblings |
| `name` `"[PB20K-GD] Ultima 20K"` | `title` `"Ultima 20K"` | The `[...]` prefix is Odoo's internal reference |
| `price` `7999.0` NPR | `amount` `799900` | UCP amounts are integers in ISO 4217 minor units |
| `description` / `description_html` | `description.plain` / `.html` | Falls back to the title because UCP requires a description |
| `category_path` | `categories[{value: "A > B > C", taxonomy: "merchant"}]` | Same value is accepted by `filters.categories` |
| `images` (main first) | `media` | The first entry is the featured image |
| `attributes` | `options` + variant `options` | |
| `stock > 0` | `availability.available`, `status` | |
| `sku`, `barcode` | variant `sku`, `barcodes` | SKU also works as a lookup identifier |

Filters:

* **Categories**: a single category is resolved to SingOn's category ID and
  filtered by the store (including sub-categories). Several categories use
  OR logic and are matched in the adapter.
* **Price**: SingOn's own price filter returns a server error, so the adapter
  applies it. Values are in `context.currency`. If that is not the store
  currency, the filter is ignored and an info message says so.
* **Pagination**: cursors are opaque. They encode the position reached in the
  store's result pages, which keeps paging correct when filtering is local.
  `total_count` is only reported when every filter runs in the store.

## Spec conformance notes

Implemented per the specification:

* Profiles use the official structure (`ucp.version`, `services`, `capabilities`,
  `payment_handlers`). They are served with `Cache-Control: public, max-age=3600`
  and an `ETag`.
* The platform profile is sent on every request (`UCP-Agent` header / MCP
  `meta`). The business fetches and validates it, checks the version, intersects
  capabilities and returns only the capability used in `ucp.capabilities`.
* Negotiation errors: `invalid_profile_url` 400, `profile_unreachable` 424,
  `profile_malformed` / `version_unsupported` 422 (MCP `-32001`), and
  `capabilities_incompatible` as an HTTP 200 business outcome.
* Profile fetching: no redirects, timeouts, a size limit, a 60 s minimum cache
  TTL, and rejection of private or reserved addresses.
* Search needs a query or a filter. Lookup removes duplicate IDs, correlates
  `inputs` (`featured`/`exact`), reports `not_found` info messages and
  rejects more than 50 IDs (`request_too_large`, REST 400 / MCP `-32602`).
* Get product: `selected` / `preferences` relaxation, a requested variant is
  featured first, option values carry `available` / `exists`, and an unknown ID
  returns `ucp.status: "error"` with an `unrecoverable` `not_found` message.

Not implemented / local-development allowances:

* HTTP message signatures (optional in the catalog binding).
* Plain `http://` is accepted only for loopback hosts. Published deployments
  must use HTTPS, which the spec requires.
* Product `url` is omitted because SingOn exposes no reliable product page URL
  for a variant.

## Project layout

```
main.py                    start either server
src/ucp_common/            protocol.py · negotiation.py · profiles.py · money.py
src/adapter/               app.py · rest.py · mcp.py · operations.py · negotiation.py
                           catalog.py · selection.py · mapping.py · store.py · config.py
src/service/               app.py · ucp_client.py · chat.py · blocks.py · exchanges.py · config.py
tests/                     unit tests (no network needed)
frontend/                  chat UI (React + TypeScript + Vite)
  src/lib/                 API client, block types, money formatting
  src/state/               conversation state
  src/components/blocks/   products, product detail, capabilities (cart/checkout/order kept for later)
```

---

## Reference notes

What you're actually building

A UCP shopping agent is four things glued together: a manifest fetcher, an MCP client, a tool-call dispatcher, and (optionally) an LLM to pick which tools to call. That's it. Every step below is one of those layers.

1. Fetch the store's UCP manifest from /.well-known/ucp. This tells you what the store can do and where the MCP endpoint is.

2. Parse the capability list and service declarations. Decide whether this store supports the flow you want to run.

3. Connect an MCP client to the declared transport endpoint. List available tools, pick one, call it with JSON arguments.

4. Compose the tool calls into a flow: search_catalog → update_cart → get_cart → checkout. Optionally wire an LLM to pick steps automatically.


What you need
-A language runtime with an MCP client library. Python and TypeScript have official SDKs from Anthropic and OpenAI. Any language works — the protocol is just JSON-RPC, ~100   lines to roll your own.

-An HTTP client (curl, requests, fetch, whatever). You'll use it to fetch the manifest before MCP takes over.

-A test store from the UCP directory. We provide 6 ready-to-use targets below — all verified, all with deep capability declarations.

-Optional: an LLM (Claude, GPT-4, etc.) if you want the agent to pick which tools to call. You can also hard-code the flow for deterministic testing.


Step 1:-  Pick a target store

Start with a store that already has deep UCP coverage so your agent has real tools to call. The 6 stores below are top of the directory by capability depth — pick any one as your first target.

https://singon.com.np/


Step 2:- Fetch the manifest

Every UCP store publishes a JSON manifest at /.well-known/ucp. Fetch it first — it tells you which capabilities are declared and which transports you can use.





The Catalog capability is implemented and tested against the live SingOn store. Search, lookup and get-product all work over both REST and MCP, and the exact request your frontend sends returns SingOn products. I didn't run the frontend itself, because another process of yours is holding port 7000 (details at the end). The frontend is unchanged.

What I found: SingOn publishes a /.well-known/ucp, but it doesn't follow the official format. It also doesn't have the standard catalog endpoints: POST /catalog/search returns 404, and its MCP tool is called ucp.search_products instead of search_catalog. So a client that follows the spec can't talk to it directly.

What I built: two small servers.

frontend :3000 → service (UCP platform) :7000 → adapter (UCP merchant) :8000 → SingOn's own API

- src/adapter makes SingOn behave like a merchant that follows the spec. It publishes an official profile and implements the catalog on both REST and MCP. For every request it reads the caller's profile, checks the protocol version, and agrees which capabilities both sides support before answering.
- src/service is the platform side and the backend for your frontend. It discovers the merchant, checks its profile, and calls the catalog over REST (default) or MCP (?transport=mcp). It serves /api/merchants and /api/search, which your frontend already calls, plus /api/lookup and /api/product.
- src/ucp_common holds the rules both sides share: protocol constants, the capability-matching algorithm, and safe fetching of profiles.
- Requests and responses are checked against the official UCP Python SDK models (ucp-sdk 0.5.0, spec version 2026-08-25).

How SingOn data maps:
- SingOn lists each sellable variant as its own record, so each record becomes one product with one variant (prod_2510 / var_2510).
- Prices are converted to minor units (7999 NPR → 799900).
- SingOn's own price filter returns a server error, so the adapter applies price filters itself. Pagination still works correctly when it does.
- Product page links (url) are left out, because SingOn gives no reliable URL for a variant.
- readme.md explains every mapping and walks through one request step by step. Your original notes are kept at the end of it.

Testing: 44 unit tests pass (uv run pytest) and the linter is clean. I also ran about 60 live scenarios against the real store over both REST and MCP: paging, price and category filters, lookup by ID or SKU, not-found cases, option selection, and every negotiation error. An independent code review then found 4 major and 7 minor issues, including crashes on malformed IDs or profile URLs, and a namespace check that didn't follow the spec's algorithm. All are fixed, and the verified ones have regression tests.

No traces: nothing in the project mentions Claude or any tool ownership. The review step had written a notes folder (.claude/) into the project; I deleted it along with other leftover files.

To run it:

uv sync
uv run main.py adapter     # terminal 1
uv run main.py service     # terminal 2
npm run dev                # terminal 3


Before you check it with the frontend:
1. Port 7000 is taken by another FastAPI app of yours that only serves /profile (a Python process, PID 32028). I didn't stop it. Stop it first, because the frontend is hardcoded to port 7000. I tested my service on port 7001 instead.
2. Open a fresh terminal. The terminal I was given still had the old .env values loaded, including the merchant pointing straight at https://singon.com.np. Real environment variables take precedence over .env, so a stale terminal will point the service at the wrong place.
3. .env changes: UCP_SERVICE_MERCHANT_ORIGIN now points to the adapter (http://localhost:8000). UCP_SERVICE_AGENT_PROFILE is now the service's real profile URL (http://localhost:7000/.well-known/ucp). I also added a few optional settings, all listed in readme.md.
4. Frontend display (for later): it will show NPR prices as $ (e.g. $2999.00), and its stock label reads a field the spec doesn't use. Neither blocks the check.


=======
<h1>A minimal UCP merchant implementation</h1>
<section>
This project demonstrates a minimal working version of the UCP on the merchant side.
It uses the ucp-sdk to obtain the pydantic models required to conform with the protocol.

Requirements are listed in the .toml file.
Project uses uv.
</section>
<h5>Files </h5>
<ul>
    <li><code>discovery_profile.json</code> - Shows services & capabilities as required by the protocol schema, not exhaustive</li>
    <li><code>ucp_server</code> - FastAPI server exposing a route for discovery & 2 other routes for product lookup</li>
</ul>
<h3>To run</h3>
<p>Either run the main file directly in your IDE or use <code>uv run uvicorn ucp_server:app --reload</code></p>
>>>>>>> origin/Om
