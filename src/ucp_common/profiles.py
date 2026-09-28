"""Fetching and caching UCP profile documents.

Implements the "Profile Requirements > Fetching" rules of the UCP overview:

* only HTTPS URLs (plain HTTP is accepted for loopback hosts, i.e. local development)
* URLs resolving to special-use addresses (private, link-local, reserved...) are
  rejected, both at resolution time and for the address actually connected to
* redirects are never followed
* timeouts (including an overall deadline) and a bounded response size
* a cache with a 60 second TTL floor, honouring Cache-Control max-age
"""

import asyncio
import ipaddress
import json
import re
import time
from collections import OrderedDict
from urllib.parse import urlsplit

import httpx

MIN_TTL_SECONDS = 60
DEFAULT_TTL_SECONDS = 300
MAX_PROFILE_BYTES = 256 * 1024
MAX_CACHED_PROFILES = 256
FETCH_DEADLINE_SECONDS = 10

_MAX_AGE = re.compile(r"max-age=(\d+)")


class ProfileFetchError(Exception):
    """A profile could not be retrieved; `code` is a UCP negotiation error code."""

    def __init__(self, code: str, content: str):
        super().__init__(content)
        self.code = code
        self.content = content


def _check_addresses(url: str, scheme: str, addresses: set[str]) -> None:
    ips = {ipaddress.ip_address(address.split("%")[0]) for address in addresses}
    loopback = all(ip.is_loopback for ip in ips)
    if not loopback and not all(ip.is_global for ip in ips):
        raise ProfileFetchError("invalid_profile_url", f"{url} resolves to a special-use address")
    if scheme != "https" and not loopback:
        raise ProfileFetchError("invalid_profile_url", f"Profile URL must use HTTPS: {url}")


async def _check_url(url: str) -> None:
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ProfileFetchError("invalid_profile_url", f"Not a valid profile URL: {url}") from None
    if parts.scheme not in ("https", "http") or not host:
        raise ProfileFetchError("invalid_profile_url", f"Not a valid profile URL: {url}")

    try:
        infos = await asyncio.get_running_loop().getaddrinfo(host, port or 443)
    except (OSError, UnicodeError) as exc:
        raise ProfileFetchError("invalid_profile_url", f"Cannot resolve {host}: {exc}") from exc
    _check_addresses(url, parts.scheme, {info[4][0] for info in infos})


def _ttl(response: httpx.Response) -> int:
    match = _MAX_AGE.search(response.headers.get("cache-control", ""))
    ttl = int(match.group(1)) if match else DEFAULT_TTL_SECONDS
    return max(ttl, MIN_TTL_SECONDS)


class ProfileCache:
    """Fixed-size LRU cache of profile documents keyed by URL."""

    def __init__(self, http: httpx.AsyncClient):
        self._http = http
        self._entries: OrderedDict[str, tuple[float, dict]] = OrderedDict()

    def is_fresh(self, url: str) -> bool:
        """True when `get(url)` would be answered from the cache."""
        cached = self._entries.get(url)
        return bool(cached and cached[0] > time.monotonic())

    async def get(self, url: str) -> dict:
        cached = self._entries.get(url)
        if cached and cached[0] > time.monotonic():
            self._entries.move_to_end(url)
            return cached[1]

        document, ttl = await self._fetch(url)
        self._entries[url] = (time.monotonic() + ttl, document)
        self._entries.move_to_end(url)
        while len(self._entries) > MAX_CACHED_PROFILES:
            self._entries.popitem(last=False)
        return document

    async def _fetch(self, url: str) -> tuple[dict, int]:
        await _check_url(url)
        try:
            async with asyncio.timeout(FETCH_DEADLINE_SECONDS):
                return await self._download(url)
        except TimeoutError:
            raise ProfileFetchError("profile_unreachable", f"Fetching {url} took too long") from None

    async def _download(self, url: str) -> tuple[dict, int]:
        try:
            async with self._http.stream(
                "GET", url, headers={"Accept": "application/json"}, follow_redirects=False
            ) as response:
                # Re-check the address actually connected to (guards against DNS rebinding).
                stream = response.extensions.get("network_stream")
                peer = stream.get_extra_info("server_addr") if stream else None
                if peer:
                    _check_addresses(url, urlsplit(url).scheme, {peer[0]})
                if response.status_code != 200:
                    raise ProfileFetchError(
                        "profile_unreachable", f"{url} answered HTTP {response.status_code}"
                    )
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_PROFILE_BYTES:
                        raise ProfileFetchError("profile_malformed", f"{url} is larger than allowed")
                ttl = _ttl(response)
        except httpx.HTTPError as exc:
            raise ProfileFetchError("profile_unreachable", f"Unable to fetch {url}: {exc}") from exc

        try:
            document = json.loads(body)
        except ValueError:
            raise ProfileFetchError("profile_malformed", f"{url} did not return valid JSON") from None
        if not isinstance(document, dict):
            raise ProfileFetchError("profile_malformed", f"{url} is not a JSON object")
        return document, ttl
