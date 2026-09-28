"""In-memory log of UCP exchanges between this platform and merchants.

Every discovery fetch and catalog call is recorded with its headers, request
body and response, so the frontend's protocol inspector can show exactly what
went over the wire.
"""

import time
import uuid
from collections import deque
from datetime import UTC, datetime
from typing import Any

MAX_EXCHANGES = 200


class ExchangeLog:
    def __init__(self) -> None:
        self._entries: deque[dict[str, Any]] = deque(maxlen=MAX_EXCHANGES)

    def start(self, capability: str, method: str, url: str, headers: dict, body: Any = None) -> dict[str, Any]:
        """Begin an entry; complete it with `finish`."""
        return {
            "id": str(uuid.uuid4()),
            "capability": capability,
            "method": method,
            "url": url,
            "started_at": datetime.now(UTC).isoformat(),
            "request_headers": dict(headers),
            "request_body": body,
            "_started": time.perf_counter(),
        }

    def finish(self, entry: dict[str, Any], status: int, response_body: Any = None, error: str | None = None) -> None:
        entry["duration_ms"] = round((time.perf_counter() - entry.pop("_started")) * 1000)
        entry["status"] = status
        entry["ok"] = error is None and 200 <= status < 300
        entry["response_body"] = response_body
        if error:
            entry["error"] = error
        self._entries.appendleft(entry)  # newest first

    def recent(self, limit: int) -> list[dict[str, Any]]:
        return list(self._entries)[:limit]

    def __len__(self) -> int:
        return len(self._entries)

    def clear(self) -> None:
        self._entries.clear()
