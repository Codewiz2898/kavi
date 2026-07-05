"""Live Flipkart search via the Flipkart Affiliate API.

Used automatically when FLIPKART_AFFILIATE_ID / FLIPKART_AFFILIATE_TOKEN are
set (see ``tools.build_registry``); otherwise the harness falls back to mock
data. Returns plain ``Offer`` dicts so nothing downstream changes.

Requires the optional dependency:  pip install "shop-harness[flipkart]"

Reality check: Flipkart's affiliate program has been heavily restricted in
recent years, so API access is invite-only/limited. This module targets the
documented Affiliate API shape:

    GET https://affiliate-api.flipkart.net/affiliate/1.0/search.json
        ?query=<q>&resultCount=<n>
    Headers: Fk-Affiliate-Id, Fk-Affiliate-Token
    Response: {"products": [{"productBaseInfoV1": {...}}]}
"""

from __future__ import annotations

import os
from typing import Any

from ..errors import ToolError, TransientError
from ..models import Offer

_SEARCH_URL = "https://affiliate-api.flipkart.net/affiliate/1.0/search.json"
_RETRYABLE = {429, 500, 502, 503, 504}


def search_flipkart(product: str) -> list[dict[str, Any]]:
    requests = _requests()
    headers = {
        "Fk-Affiliate-Id": os.environ["FLIPKART_AFFILIATE_ID"],
        "Fk-Affiliate-Token": os.environ["FLIPKART_AFFILIATE_TOKEN"],
    }
    try:
        resp = requests.get(
            _SEARCH_URL, headers=headers,
            params={"query": product, "resultCount": 10}, timeout=10)
    except requests.exceptions.RequestException as exc:
        raise TransientError(f"Flipkart request failed: {exc}") from exc

    if resp.status_code in _RETRYABLE:
        raise TransientError(f"Flipkart unavailable ({resp.status_code})")
    if resp.status_code == 401 or resp.status_code == 403:
        raise ToolError("Flipkart auth failed — check affiliate id/token")
    if resp.status_code >= 400:
        raise ToolError(f"Flipkart error {resp.status_code}")

    products = (resp.json() or {}).get("products", [])
    offers = [o for o in (_map(p) for p in products) if o is not None]
    return offers


def _map(product: dict[str, Any]) -> dict[str, Any] | None:
    info = product.get("productBaseInfoV1") or {}
    pid = info.get("productId")
    title = info.get("title")
    selling = (info.get("flipkartSellingPrice") or {}).get("amount")
    if not pid or not title or selling is None:
        return None
    if info.get("inStock") is False:
        return None
    return Offer(
        id=f"flp_{pid}",
        title=str(title),
        seller="Flipkart",
        price=float(selling),
        currency=str((info.get("flipkartSellingPrice") or {}).get(
            "currency", "INR")),
        rating=0.0,                        # not provided by the affiliate feed
        review_count=0,
        shipping="free",
        delivery_days=5,
    ).as_dict()


def _requests():
    try:
        import requests
        return requests
    except ImportError as exc:
        raise ToolError(
            "requests not installed; run "
            "`pip install \"shop-harness[flipkart]\"`") from exc
