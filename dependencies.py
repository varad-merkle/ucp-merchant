import re

import logging
from pydantic import BaseModel
from ucp_sdk.models.schemas.common.location_lookup import Input
from ucp_sdk.models.schemas.shopping.types.input_correlation import InputCorrelation

import config
from fastapi import Header, Request, HTTPException
from exceptions import UcpVersionError, UcpCapabilityError, UcpError
import httpx
from ucp_version import parse_ucp_version

from ucp_server_multi import MERCHANTS_PRODUCTS
from ucp_sdk.models.schemas.shopping.catalog_lookup import Product, Variant, LookupVariant

from ucp_sdk.models.schemas.common.types.price import Price
from ucp_sdk.models.schemas.common.types.price_range import PriceRange

from ucp_sdk.models.schemas.common.types.description import Description
from ucp_sdk.models.schemas.common.types.media import Media
from ucp_sdk.models.schemas.shopping.types.availability import Availability

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)

logger = logging.getLogger(__name__)

ENDPOINT_TO_CAPABILITY = {
    "/catalog/lookup": "dev.ucp.shopping.catalog.lookup",
    "/catalog/search": "dev.ucp.shopping.catalog.search",
    "/checkout/create": "dev.ucp.shopping.checkout",
}

client = httpx.Client(base_url="http://localhost:7000")

class CommonHeaders(BaseModel):
    ucp_agent: str
    x_api_key: str | None = None
    request_signature: str | None = None
    request_id: str

async def common_headers(
        request: Request,
        ucp_agent: str = Header(...),
        x_api_key: str | None = Header(None),
        request_signature: str | None = Header(None),
        request_id: str = Header(...),
) -> CommonHeaders:
    logger.info("UCP Agent received: %s", ucp_agent)
    await validate_ucp_headers(ucp_agent)
    endpoint = request.url.path
    await negotiate_capabilities(ucp_agent, endpoint)
    return CommonHeaders(
        x_api_key=x_api_key,
        ucp_agent=ucp_agent,
        request_signature=request_signature,
        request_id=request_id,
    )

async def validate_ucp_headers(ucp_agent: str):
    """Validate UCP headers & version configuration"""
    server_version = config.get_server_version()
    try:
        server_date = parse_ucp_version(server_version)
    except UcpVersionError as exc:
        raise UcpError(message="Server version config is invalid") from exc

    agent_version = server_version
    agent_date = server_date

    match = re.search(r"(?:^|;)\s*version=(?:\"([^\"]+)\"|([^;]+))", ucp_agent, re.IGNORECASE)
    if match:
        logger.info("MATCH DETAILS: %s - %s - %s", match, match.groups(), match.group(2))
        agent_version = match.group(2)
        agent_date = parse_ucp_version(agent_version)

    if agent_date > server_date:
        raise UcpVersionError(
            message=(
                f"Version {agent_version} is not supported. This merchant"
                f" implements version {server_version}."
            ),
            code="VERSION_UNSUPPORTED",
            status_code=422,
        )

async def negotiate_capabilities(ucp_agent: str, required_cap: str):
    # obtain the profile endpoint; ucp-agent="profile=https:example.agent.com/profile.json; version=YYYY-MM-DD"
    agent_profile_uri = ucp_agent.split(";")[0].split("=")[1]
    logger.info("agent profile uri: %s", agent_profile_uri)
    agent_profile = await fetch_agent_profile(agent_profile_uri.strip('"'))
    agent_caps = agent_profile["ucp"]["capabilities"]
    merchant_caps = config.get_capability_names()
    logger.info("Agent capabilities: %s", agent_caps)
    logger.info("Merchant capabilities: %s", merchant_caps)
    required_cap = get_required_capability(required_cap)
    if required_cap not in merchant_caps:
        raise UcpCapabilityError(f"Merchant does not support {required_cap} capability")
    if required_cap not in agent_caps:
        raise UcpCapabilityError(f"Agent does not support {required_cap} capability")



async def fetch_agent_profile(agent_profile_uri: str):
    logger.info("Fetching agent profile uri: %s with type: %s", agent_profile_uri, type(agent_profile_uri))
    response = client.get(agent_profile_uri)
    if response.status_code != 200:
        raise HTTPException(status_code=response.status_code, detail=response.text)
    agent_profile = response.json()
    return agent_profile

def build_product_from_db(db_entry: dict) -> Product:
    """Convert database entry to UCP Product model."""
    price_in_minor = db_entry["price_in_minor_units"]

    price_obj = Price(
        amount=price_in_minor,
        currency=db_entry["currency"],
    )

    price_range = PriceRange(
        min=price_obj,
        max=price_obj,
    )

    title = db_entry["title"]
    description = Description(plain=db_entry["description"])

    # Create a synthetic variant from the product
    variant = LookupVariant(
        title=title,
        description=description,
        id=f"{db_entry['id']}-default",
        price=price_obj,
        availability=Availability(
            available=db_entry["stock"] > 0
        ),
        inputs=[
            InputCorrelation(id=title, match=None),
        ]
    )

    return Product(
        id=db_entry["id"],
        title=title,
        description=Description(plain=db_entry["description"]),
        price_range=price_range,
        media=[Media(type="image", url=db_entry["image_url"])],
        variants=[variant],
        metadata={"stock": "in_stock" if db_entry["stock"] > 0 else "out_of_stock"},
    )

async def search_products_across_merchants(query: str) -> list[Product]:
    """Search all products across all merchants."""
    results = []
    query_lower = query.lower()

    for merchant_id, merchant_data in MERCHANTS_PRODUCTS.items():
        for product in merchant_data["products"].values():
            if (query_lower in product["title"].lower() or
                    query_lower in product["description"].lower()):
                # Add merchant_id to track which merchant has this product
                product_with_merchant = {**product, "merchant_id": merchant_id}
                results.append(build_product_from_db(product_with_merchant))

    return results

def get_required_capability(endpoint: str) -> str | None:
    if endpoint in ENDPOINT_TO_CAPABILITY:
        return ENDPOINT_TO_CAPABILITY[endpoint]
    return None