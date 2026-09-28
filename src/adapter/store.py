"""Client for the SingOn storefront's native product API.

Endpoints used (all return {"success": bool, "data": ..., "error": ...}):

* GET /ucp/products            ?search=&category_id=&page=&per_page=
* GET /ucp/products/{id}
* GET /ucp/categories          ?parent_id=
"""

import httpx


class StoreError(Exception):
    """The storefront could not be reached or reported a failure."""


class StoreClient:
    def __init__(self, base_url: str, timeout: float):
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout)

    async def close(self) -> None:
        await self._http.aclose()

    async def list_products(
        self,
        *,
        search: str | None = None,
        category_id: int | None = None,
        page: int = 1,
        per_page: int = 50,
    ) -> tuple[list[dict], dict]:
        """Return one page of product records and the store's pagination block."""
        params: dict = {"page": page, "per_page": per_page}
        if search:
            params["search"] = search
        if category_id is not None:
            params["category_id"] = category_id
        body = await self._get("/ucp/products", params)
        return body["data"], body.get("pagination", {})

    async def get_product(self, record_id: int) -> dict | None:
        """Return a single product record, or None when it does not exist."""
        body = await self._get(f"/ucp/products/{record_id}", allow_missing=True)
        return body["data"] if body else None

    async def list_categories(self, parent_id: int | None = None) -> list[dict]:
        """Top-level categories, or the direct children of `parent_id`."""
        params = {"parent_id": parent_id} if parent_id is not None else {}
        body = await self._get("/ucp/categories", params)
        return body["data"]

    async def _get(self, path: str, params: dict | None = None, allow_missing: bool = False):
        try:
            response = await self._http.get(path, params=params)
        except httpx.HTTPError as exc:
            raise StoreError(f"Store request failed: {exc}") from exc

        if allow_missing and response.status_code == 404:
            return None
        try:
            body = response.json()
        except ValueError:
            raise StoreError(f"Store returned a non-JSON response (HTTP {response.status_code})") from None
        if response.status_code != 200 or not body.get("success"):
            error = body.get("error") or {}
            raise StoreError(f"Store error: {error.get('message', response.status_code)}")
        return body
