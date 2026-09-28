"""Platform service settings, read from environment variables (and the project .env file)."""

import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from dotenv import load_dotenv

DEFAULT_CORS = "http://localhost:5173,http://localhost:3000"


@dataclass(frozen=True)
class Settings:
    merchant_origin: str
    """Origin of the business to discover (its profile lives at /.well-known/ucp)."""
    merchant_name: str
    merchant_id: str
    agent_profile: str
    """URI of this platform's own profile, sent in every request (UCP-Agent)."""
    transport: str
    """Preferred binding for catalog calls: "rest" or "mcp"."""
    currency: str
    """Buyer's preferred currency (context.currency); also the denomination of price filters."""
    request_timeout: float
    cors_origins: list[str]


def load_settings() -> Settings:
    load_dotenv()
    origin = os.getenv("UCP_SERVICE_MERCHANT_ORIGIN", "http://localhost:8000").rstrip("/")
    name = os.getenv("UCP_SERVICE_MERCHANT_NAME") or urlsplit(origin).hostname or origin
    transport = os.getenv("UCP_SERVICE_TRANSPORT", "rest").lower()
    if transport not in ("rest", "mcp"):
        raise ValueError("UCP_SERVICE_TRANSPORT must be 'rest' or 'mcp'")
    return Settings(
        merchant_origin=origin,
        merchant_name=name,
        merchant_id=re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-"),
        agent_profile=os.getenv("UCP_SERVICE_AGENT_PROFILE", "http://localhost:7000/.well-known/ucp"),
        transport=transport,
        currency=os.getenv("UCP_SERVICE_CURRENCY", "NPR").upper(),
        request_timeout=float(os.getenv("UCP_SERVICE_REQUEST_TIMEOUT", "30")),
        cors_origins=[o.strip() for o in os.getenv("UCP_SERVICE_CORS_ORIGINS", DEFAULT_CORS).split(",") if o.strip()],
    )
