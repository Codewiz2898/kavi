"""Seeded mock catalog.

Stands in for real retailer / search / review APIs so the whole harness runs
offline and deterministically. Real integrations would replace this module
behind the same tool interfaces (see tools.py).
"""

from __future__ import annotations

from .models import Offer, Review

# Sellers the business trusts. Anything else is treated as an "unknown seller"
# by the decision engine and can never be auto-purchased.
KNOWN_SELLERS = {"Amazon", "Best Buy", "Walmart", "Apple Store", "Dell",
                 "Flipkart", "Myntra",
                 # Sanctioned automation-practice site used by the browser adapter.
                 "AutomationExercise"}


# --- Offers, grouped loosely by the query terms that should surface them ------
# Each product has listings across several sellers at different prices so the
# compare/decision layers have something real to chew on.

_OFFERS: list[Offer] = [
    # MacBook Air M4 — the headline demo item (all known sellers, well rated)
    Offer("amz_mba_m4", "Apple MacBook Air 13\" M4 256GB", "Amazon",
          1049.00, rating=4.6, review_count=1214, shipping="Prime", delivery_days=2),
    Offer("bby_mba_m4", "Apple MacBook Air 13\" M4 256GB", "Best Buy",
          1079.00, rating=4.7, review_count=880, shipping="free", delivery_days=3),
    Offer("wmt_mba_m4", "Apple MacBook Air 13\" M4 256GB", "Walmart",
          1099.00, rating=4.5, review_count=402, shipping="free", delivery_days=4),
    Offer("apl_mba_m4", "Apple MacBook Air 13\" M4 256GB", "Apple Store",
          1099.00, rating=4.8, review_count=3120, shipping="free", delivery_days=5),

    # Dell XPS 13 — user prefers Dell, so this should get a preference boost
    Offer("dll_xps13", "Dell XPS 13 9350 Core Ultra 512GB", "Dell",
          1199.00, rating=4.4, review_count=640, shipping="free", delivery_days=4),
    Offer("amz_xps13", "Dell XPS 13 9350 Core Ultra 512GB", "Amazon",
          1249.00, rating=4.3, review_count=510, shipping="Prime", delivery_days=2),

    # A cheap accessory to demonstrate the auto-buy path (price < $50)
    Offer("amz_usbc", "Anker USB-C to USB-C Cable 6ft", "Amazon",
          9.99, rating=4.7, review_count=8800, shipping="Prime", delivery_days=2),
    Offer("wmt_usbc", "Anker USB-C to USB-C Cable 6ft", "Walmart",
          11.49, rating=4.5, review_count=1200, shipping="free", delivery_days=5),

    # A listing from an untrusted marketplace — decision engine must block it
    Offer("xyz_mba_m4", "Apple MacBook Air 13\" M4 256GB (import)", "MarketplaceXYZ",
          989.00, rating=4.1, review_count=27, shipping="unknown", delivery_days=14),

    # A poorly rated item to demonstrate the low-rating warning
    Offer("amz_buds", "GenericBrand Wireless Earbuds", "Amazon",
          24.99, rating=3.4, review_count=210, shipping="Prime", delivery_days=2),

    # --- Indian retailers (priced in INR) -----------------------------------
    # Flipkart also carries electronics, so it shows up alongside Amazon.
    Offer("flp_mba_m4", "Apple MacBook Air 13\" M4 256GB", "Flipkart",
          99900.00, currency="INR", rating=4.5, review_count=560,
          shipping="free", delivery_days=4),
    Offer("flp_usbc", "Anker USB-C to USB-C Cable 6ft", "Flipkart",
          799.00, currency="INR", rating=4.4, review_count=2100,
          shipping="free", delivery_days=5),
    # Fashion — where Flipkart and Myntra actually compete.
    Offer("flp_shoes", "Nike Revolution 7 Running Shoes", "Flipkart",
          3299.00, currency="INR", rating=4.3, review_count=980,
          shipping="free", delivery_days=5),
    Offer("myn_shoes", "Nike Revolution 7 Running Shoes", "Myntra",
          3495.00, currency="INR", rating=4.4, review_count=1540,
          shipping="free", delivery_days=4),
    Offer("myn_jeans", "Levi's 511 Slim Fit Jeans", "Myntra",
          2799.00, currency="INR", rating=4.4, review_count=3200,
          shipping="free", delivery_days=4),
]


_REVIEWS: dict[str, Review] = {
    "MacBook Air 13\" M4 256GB": Review(
        product_id="mba_m4", rating=4.6, count=1214,
        summary="Excellent battery life and performance; fanless and silent.",
        pros=["16h battery", "silent/fanless", "great display"],
        cons=["256GB base is small", "only 2 USB-C ports"],
    ),
    "Dell XPS 13 9350 Core Ultra 512GB": Review(
        product_id="xps13", rating=4.4, count=640,
        summary="Premium build and screen; runs warm under sustained load.",
        pros=["stunning OLED option", "compact", "512GB storage"],
        cons=["runs warm", "webcam average"],
    ),
    "Anker USB-C to USB-C Cable 6ft": Review(
        product_id="usbc", rating=4.7, count=8800,
        summary="Reliable, durable braided cable; supports fast charging.",
        pros=["durable braid", "fast charge", "cheap"],
        cons=["no data-speed spec on box"],
    ),
    "GenericBrand Wireless Earbuds": Review(
        product_id="buds", rating=3.4, count=210,
        summary="Cheap but inconsistent — connection drops and weak bass.",
        pros=["low price"],
        cons=["connection drops", "weak bass", "short battery"],
    ),
    "Nike Revolution 7 Running Shoes": Review(
        product_id="nike_rev7", rating=4.4, count=2520,
        summary="Comfortable, lightweight daily trainer; true to size.",
        pros=["soft cushioning", "lightweight", "good value"],
        cons=["not for serious running", "narrow toe box"],
    ),
    "Levi's 511 Slim Fit Jeans": Review(
        product_id="levis_511", rating=4.4, count=3200,
        summary="Classic slim fit with a bit of stretch; holds up well.",
        pros=["comfortable stretch", "durable", "true to size"],
        cons=["color fades slightly"],
    ),
}


def offers_for_seller(query: str, seller: str) -> list[Offer]:
    """Return in-stock offers from `seller` whose title loosely matches query."""
    terms = [t for t in query.lower().split() if len(t) > 1]
    out = []
    for o in _OFFERS:
        if o.seller != seller or not o.in_stock:
            continue
        title = o.title.lower()
        if all(t in title for t in terms) or _fuzzy(terms, title):
            out.append(o)
    return out


def all_offers(query: str) -> list[Offer]:
    terms = [t for t in query.lower().split() if len(t) > 1]
    return [o for o in _OFFERS
            if o.in_stock and (all(t in o.title.lower() for t in terms)
                               or _fuzzy(terms, o.title.lower()))]


def find_offer(offer_id: str) -> Offer | None:
    for o in _OFFERS:
        if o.id == offer_id:
            return o
    return None


def review_for_title(title: str) -> Review | None:
    # Match on a normalized substring so seller-suffixed titles still resolve.
    for key, rev in _REVIEWS.items():
        if key.lower() in title.lower() or title.lower() in key.lower():
            return rev
    return None


def _fuzzy(terms: list[str], title: str) -> bool:
    """Loose match: most query terms appear, tolerating brand/model shorthand."""
    if not terms:
        return False
    hits = sum(1 for t in terms if t in title)
    return hits >= max(1, len(terms) - 1)
