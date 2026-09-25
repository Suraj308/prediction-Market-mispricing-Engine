"""Small standard-library HTTP client with bounded retries for public APIs."""

from __future__ import annotations

import json
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class ApiError(RuntimeError):
    pass


def request_json(
    url: str,
    *,
    params: dict[str, Any] | None = None,
    payload: Any = None,
    timeout: float = 20,
    retries: int = 4,
) -> Any:
    if params:
        query = urlencode({k: v for k, v in params.items() if v is not None}, doseq=True)
        url = f"{url}{'&' if '?' in url else '?'}{query}"
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"User-Agent": "prediction-market-mispricing-engine/0.1", "Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=headers, method="POST" if body is not None else "GET")
    for attempt in range(retries + 1):
        try:
            with urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            transient = exc.code == 429 or 500 <= exc.code < 600
            if not transient or attempt >= retries:
                detail = exc.read().decode("utf-8", errors="replace")[:500]
                raise ApiError(f"HTTP {exc.code} for {url}: {detail}") from exc
            retry_after = exc.headers.get("Retry-After")
            try:
                delay = min(30.0, float(retry_after)) if retry_after else min(8.0, 0.5 * (2**attempt))
            except ValueError:
                delay = min(8.0, 0.5 * (2**attempt))
            time.sleep(delay)
        except (TimeoutError, URLError, json.JSONDecodeError) as exc:
            if attempt >= retries:
                raise ApiError(f"Request failed for {url}: {exc}") from exc
            time.sleep(min(8.0, 0.5 * (2**attempt)))
    raise ApiError(f"Request failed for {url}")
