"""Adapter settings, read from environment variables (and the project .env file)."""

import os
from dataclasses import dataclass

from dotenv import load_dotenv

TRUE_VALUES = ("1", "true", "yes")


@dataclass(frozen=True)
class Settings:
    store_base_url: str
    """Origin of the SingOn storefront whose native API is wrapped."""
    store_name: str
    store_currency: str
    """ISO 4217 presentment currency of the store."""
    sells_without_stock: bool
    """The store accepts orders for items with no units on hand (backorder)."""
    public_origin: str
    """Origin this adapter is reachable on; used for the endpoints in /.well-known/ucp."""
    request_timeout: float


def load_settings() -> Settings:
    load_dotenv()
    return Settings(
        store_base_url=os.getenv("UCP_ADAPTER_STORE_BASE_URL", "https://singon.com.np").rstrip("/"),
        store_name=os.getenv("UCP_ADAPTER_STORE_NAME", "SingOn"),
        store_currency=os.getenv("UCP_ADAPTER_STORE_CURRENCY", "NPR").upper(),
        sells_without_stock=os.getenv("UCP_ADAPTER_SELLS_WITHOUT_STOCK", "true").strip().lower() in TRUE_VALUES,
        public_origin=os.getenv("UCP_ADAPTER_PUBLIC_ORIGIN", "http://localhost:8000").rstrip("/"),
        request_timeout=float(os.getenv("UCP_ADAPTER_REQUEST_TIMEOUT", "30")),
    )
