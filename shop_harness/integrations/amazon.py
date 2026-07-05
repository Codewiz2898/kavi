"""Live Amazon search via the Product Advertising API 5.0 (``SearchItems``).

Used automatically when AMZ_ACCESS_KEY / AMZ_SECRET_KEY / AMZ_PARTNER_TAG are
set (see ``tools.build_registry``); otherwise the harness falls back to mock
data. Only this module knows anything about PA-API — it returns plain
``Offer`` dicts so nothing downstream changes.

Requires the optional dependency:  pip install "shop-harness[amazon]"

Notes / caveats:
* PA-API is an *affiliate* API — you need an Associate account with qualifying
  sales, plus credentials and a partner tag.
* Its review data is limited; we still expose ``search_reviews`` as a separate
  tool for richer review analysis.
* An Amazon search can include third-party marketplace listings. We report
  ``seller="Amazon"`` here for parity with the mock; capturing the real
  merchant (``Offers.Listings.MerchantInfo``) and routing it through the
  decision engine's unknown-seller rule is the natural next step.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from ..errors import ToolError, TransientError
from ..models import Offer

# HTTP statuses that are worth retrying vs. giving up on.
_RETRYABLE = {429, 500, 502, 503, 504}


@dataclass
class AmazonConfig:
    access_key: str
    secret_key: str
    partner_tag: str
    host: str = "webservices.amazon.com"   # US marketplace endpoint
    region: str = "us-east-1"

    @classmethod
    def from_env(cls) -> "AmazonConfig":
        try:
            return cls(
                access_key=os.environ["AMZ_ACCESS_KEY"],
                secret_key=os.environ["AMZ_SECRET_KEY"],
                partner_tag=os.environ["AMZ_PARTNER_TAG"],
                host=os.environ.get("AMZ_HOST", "webservices.amazon.com"),
                region=os.environ.get("AMZ_REGION", "us-east-1"),
            )
        except KeyError as exc:
            raise ToolError(f"missing Amazon PA-API env var: {exc}") from exc


def search_amazon(product: str) -> list[dict[str, Any]]:
    """Tool body: search Amazon and return a list of Offer dicts."""
    cfg = AmazonConfig.from_env()
    api, request_cls, resources, partner_type, api_exception = _load_sdk(cfg)

    request = request_cls(
        partner_tag=cfg.partner_tag,
        partner_type=partner_type.ASSOCIATES,
        keywords=product,
        search_index="All",
        item_count=10,
        resources=resources,
    )

    try:
        response = api.search_items(request)
    except api_exception as exc:
        status = getattr(exc, "status", None)
        if status in _RETRYABLE:
            raise TransientError(f"PA-API unavailable ({status})") from exc
        raise ToolError(
            f"PA-API error {status}: {getattr(exc, 'reason', '')}") from exc
    except Exception as exc:  # DNS / connection / read timeout -> retry
        raise TransientError(f"PA-API request failed: {exc}") from exc

    # PA-API reports "no matches" as an error code rather than an empty list.
    errors = getattr(response, "errors", None)
    if errors:
        codes = {getattr(e, "code", "") for e in errors}
        if "NoResults" in codes:
            return []
        raise ToolError("PA-API: " + "; ".join(
            f"{getattr(e, 'code', '?')}:{getattr(e, 'message', '')}"
            for e in errors))

    result = getattr(response, "search_result", None)
    items = getattr(result, "items", None) if result else None
    if not items:
        return []

    offers = [o for o in (_map_item(i) for i in items) if o is not None]
    return offers


# --- SDK loading & response mapping -----------------------------------------
def _load_sdk(cfg: AmazonConfig):
    try:
        from paapi5_python_sdk.api.default_api import DefaultApi
        from paapi5_python_sdk.models.partner_type import PartnerType
        from paapi5_python_sdk.models.search_items_request import SearchItemsRequest
        from paapi5_python_sdk.models.search_items_resource import SearchItemsResource
        from paapi5_python_sdk.rest import ApiException
    except ImportError as exc:
        raise ToolError(
            "paapi5-python-sdk not installed; run "
            "`pip install \"shop-harness[amazon]\"`") from exc

    api = DefaultApi(access_key=cfg.access_key, secret_key=cfg.secret_key,
                     host=cfg.host, region=cfg.region)

    # Only request members this SDK version actually defines (be version-safe).
    wanted = ["ITEMINFO_TITLE", "OFFERS_LISTINGS_PRICE",
              "OFFERS_LISTINGS_DELIVERYINFO_ISPRIMEELIGIBLE",
              "CUSTOMERREVIEWS_COUNT", "CUSTOMERREVIEWS_STARRATING"]
    resources = [getattr(SearchItemsResource, name)
                 for name in wanted if hasattr(SearchItemsResource, name)]
    return api, SearchItemsRequest, resources, PartnerType, ApiException


def _map_item(item: Any) -> dict[str, Any] | None:
    asin = getattr(item, "asin", None)
    title = _dig(item, "item_info.title.display_value")
    price = _dig(item, "offers.listings.0.price.amount")
    if not asin or not title or price is None:
        return None  # unbuyable / incomplete listing — skip it

    is_prime = bool(_dig(item, "offers.listings.0.delivery_info.is_prime_eligible"))
    rating = _dig(item, "customer_reviews.star_rating.value")
    review_count = _dig(item, "customer_reviews.count")

    return Offer(
        id=f"amz_{asin}",
        title=str(title),
        seller="Amazon",
        price=float(price),
        currency=str(_dig(item, "offers.listings.0.price.currency") or "USD"),
        rating=float(rating) if rating else 0.0,
        review_count=int(review_count) if review_count else 0,
        shipping="Prime" if is_prime else "standard",
        delivery_days=2 if is_prime else 5,
    ).as_dict()


def _dig(obj: Any, path: str) -> Any:
    """Walk a dotted attr/index path, returning None on any missing hop.

    Segments that are integers index into lists (e.g. 'listings.0.price').
    PA-API responses have many optional fields, so this keeps mapping robust.
    """
    cur = obj
    for seg in path.split("."):
        if cur is None:
            return None
        try:
            if seg.isdigit():
                cur = cur[int(seg)]
            else:
                cur = getattr(cur, seg, None)
        except (IndexError, TypeError, KeyError):
            return None
    return cur
