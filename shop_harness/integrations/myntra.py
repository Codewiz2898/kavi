"""Live Myntra search via a configurable JSON adapter.

Myntra has **no official public product API**. Realistic sources are affiliate
networks (Cuelinks, EarnKaro, INRDeals, Admitad) that expose deeplinks/feeds,
or your own scraper microservice. So this integration is deliberately generic:
you point it at whatever endpoint you actually have access to, and adapt the
field mapping in ``_map`` to that endpoint's JSON.

Enabled when MYNTRA_API_URL is set (optionally MYNTRA_API_KEY). Falls back to
mock data otherwise. Returns plain ``Offer`` dicts like every other tool.

Expected (adaptable) response shape — a list of products under "results":

    {"results": [
        {"id": "123", "name": "...", "price": 3495, "currency": "INR",
         "rating": 4.4, "ratingCount": 1540, "inStock": true}
    ]}

Requires the optional dependency:  pip install "shop-harness[myntra]"
"""

from __future__ import annotations

import os
from typing import Any

from ..errors import ToolError, TransientError
from ..models import Offer

_RETRYABLE = {429, 500, 502, 503, 504}


def search_myntra(product: str) -> list[dict[str, Any]]:
    requests = _requests()
    url = os.environ["MYNTRA_API_URL"]
    headers = {}
    if os.environ.get("MYNTRA_API_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['MYNTRA_API_KEY']}"

    try:
        resp = requests.get(url, headers=headers,
                            params={"q": product, "count": 10}, timeout=10)
    except requests.exceptions.RequestException as exc:
        raise TransientError(f"Myntra request failed: {exc}") from exc

    if resp.status_code in _RETRYABLE:
        raise TransientError(f"Myntra unavailable ({resp.status_code})")
    if resp.status_code in (401, 403):
        raise ToolError("Myntra auth failed — check MYNTRA_API_KEY")
    if resp.status_code >= 400:
        raise ToolError(f"Myntra error {resp.status_code}")

    results = (resp.json() or {}).get("results", [])
    return [o for o in (_map(r) for r in results) if o is not None]


def _map(item: dict[str, Any]) -> dict[str, Any] | None:
    """Adapt this to your endpoint's field names."""
    pid = item.get("id")
    title = item.get("name") or item.get("title")
    price = item.get("price")
    if not pid or not title or price is None:
        return None
    if item.get("inStock") is False:
        return None
    return Offer(
        id=f"myn_{pid}",
        title=str(title),
        seller="Myntra",
        price=float(price),
        currency=str(item.get("currency", "INR")),
        rating=float(item.get("rating") or 0.0),
        review_count=int(item.get("ratingCount") or 0),
        shipping="free",
        delivery_days=int(item.get("deliveryDays") or 4),
    ).as_dict()


def _requests():
    try:
        import requests
        return requests
    except ImportError as exc:
        raise ToolError(
            "requests not installed; run "
            "`pip install \"shop-harness[myntra]\"`") from exc
