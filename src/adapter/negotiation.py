"""Business-side negotiation, run for every catalog request.

1. Read the platform profile URI (UCP-Agent header for REST, meta["ucp-agent"] for MCP).
2. Fetch and validate the platform profile.
3. Check the platform's protocol version against ours.
4. Intersect capabilities and confirm the one the operation needs is active.
"""

import re
from dataclasses import dataclass

from pydantic import ValidationError
from ucp_sdk.models.schemas.profile import PlatformSchema as PlatformProfile

from ucp_common.negotiation import bound_capabilities, intersect_capabilities
from ucp_common.profiles import ProfileCache, ProfileFetchError
from ucp_common.protocol import UCP_VERSION, catalog_capabilities

# HTTP status for each discovery / version failure (overview: Error Codes).
HTTP_STATUS = {
    "invalid_profile_url": 400,
    "profile_unreachable": 424,
    "profile_malformed": 422,
    "version_unsupported": 422,
}
MCP_ERROR_CODE = -32001

# RFC 8941 dictionary member: profile="https://..."
_PROFILE_MEMBER = re.compile(r'(?:^|,)\s*profile\s*=\s*"((?:[^"\\]|\\.)*)"')


class NegotiationError(Exception):
    """Discovery or version failure; reported as a transport error."""

    def __init__(self, code: str, content: str):
        super().__init__(content)
        self.code = code
        self.content = content

    @property
    def http_status(self) -> int:
        return HTTP_STATUS[self.code]


@dataclass(frozen=True)
class Negotiated:
    version: str
    capabilities: dict[str, dict]
    """Active capabilities: name -> selected business entry."""


def profile_from_header(header: str | None) -> str:
    """Extract the profile URI from a UCP-Agent header value."""
    match = _PROFILE_MEMBER.search(header or "")
    if not match:
        raise NegotiationError(
            "invalid_profile_url", 'Missing UCP-Agent header of the form profile="<platform profile URI>".'
        )
    return match.group(1).replace('\\"', '"').replace("\\\\", "\\")


def profile_from_meta(meta: object) -> str:
    """Extract the profile URI from an MCP request's meta object."""
    agent = meta.get("ucp-agent") if isinstance(meta, dict) else None
    profile = agent.get("profile") if isinstance(agent, dict) else None
    if not isinstance(profile, str) or not profile:
        raise NegotiationError("invalid_profile_url", 'Missing meta["ucp-agent"].profile.')
    return profile


class Negotiator:
    def __init__(self, profiles: ProfileCache):
        self._profiles = profiles
        self._business_capabilities = catalog_capabilities()

    async def negotiate(self, profile_url: str) -> Negotiated:
        try:
            document = await self._profiles.get(profile_url)
        except ProfileFetchError as exc:
            raise NegotiationError(exc.code, exc.content) from exc

        try:
            platform = PlatformProfile.model_validate(document)
        except ValidationError as exc:
            raise NegotiationError(
                "profile_malformed", f"Platform profile violates the UCP schema: {exc.error_count()} error(s)."
            ) from exc

        if platform.ucp.version != UCP_VERSION:
            raise NegotiationError(
                "version_unsupported",
                f"Protocol version {platform.ucp.version} is not supported. "
                f"This business supports version {UCP_VERSION}.",
            )

        declared = {
            name: [entry.model_dump(mode="json", by_alias=True, exclude_none=True) for entry in entries]
            for name, entries in (platform.ucp.capabilities or {}).items()
        }
        active = intersect_capabilities(self._business_capabilities, bound_capabilities(declared))
        return Negotiated(version=UCP_VERSION, capabilities=active)
