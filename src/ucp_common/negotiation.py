"""Capability negotiation rules from the UCP overview specification."""

import ipaddress
from urllib.parse import urlsplit


def schema_matches_namespace(name: str, schema_url: str | None) -> bool:
    """Authority Binding: a capability's schema must be served by its namespace owner.

    The schema host's labels, reversed, must equal the name or be a
    label-aligned prefix of it: host ucp.dev -> "dev.ucp", which binds
    "dev.ucp.shopping.catalog.search" but not "dev.ucpx.*".
    """
    if not schema_url:
        return False
    try:
        parts = urlsplit(schema_url)
        host = (parts.hostname or "").rstrip(".").lower()
    except ValueError:
        return False
    if parts.scheme != "https" or "@" in parts.netloc or not host:
        return False
    try:
        ipaddress.ip_address(host)
        return False  # IP literals are not valid authorities
    except ValueError:
        pass
    labels = host.split(".")
    if len(labels) < 2:
        return False
    authority = ".".join(reversed(labels))
    return name == authority or name.startswith(f"{authority}.")


def bound_capabilities(capabilities: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """Drop capability entries whose schema URL fails the authority binding."""
    result = {}
    for name, entries in capabilities.items():
        kept = [e for e in entries if schema_matches_namespace(name, e.get("schema"))]
        if kept:
            result[name] = kept
    return result


def intersect_capabilities(
    business: dict[str, list[dict]], platform: dict[str, list[dict]]
) -> dict[str, dict]:
    """Intersection Algorithm.

    1. Keep business capabilities the platform also declares.
    2. Select the latest version both sides list; drop the capability if none.
    3. Repeatedly prune extensions whose parents are no longer present.

    Returns the selected business entry for each active capability.
    """
    active: dict[str, dict] = {}
    for name, entries in business.items():
        if name not in platform:
            continue
        shared = {e["version"] for e in entries} & {e["version"] for e in platform[name]}
        if not shared:
            continue
        latest = max(shared)
        active[name] = next(e for e in entries if e["version"] == latest)

    pruned = True
    while pruned:
        pruned = False
        for name, entry in list(active.items()):
            parents = entry.get("extends")
            if parents is None:
                continue
            if isinstance(parents, str):
                parents = [parents]
            if not any(parent in active for parent in parents):
                del active[name]
                pruned = True
    return active
