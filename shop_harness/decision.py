"""Decision / policy engine — business rules that live OUTSIDE the LLM.

The model may *propose* a purchase, but whether it happens is decided here, from
explicit, auditable rules (steps 6 & 9). The harness enforces the outcome
regardless of what the model suggested.

Policy summary:
    price <= auto_buy_limit  & known seller & rating ok  -> auto_buy
    price >  auto_buy_limit                               -> ask (approval)
    unknown / untrusted seller                           -> blocked (never buy)
    price would exceed remaining budget                  -> blocked (spend limit)
    rating < min_rating                                  -> warn (still ask)
"""

from __future__ import annotations

from . import money
from .data import KNOWN_SELLERS
from .memory import Memory
from .models import DecisionResult, Offer


class DecisionEngine:
    def evaluate(self, offer: Offer, memory: Memory) -> DecisionResult:
        reasons: list[str] = []
        warnings: list[str] = []

        # Policy thresholds are in the base currency (USD); an offer may be
        # priced in another currency, so compare on a normalized value while
        # showing the user the native price.
        price = money.fmt_with_usd(offer.price, offer.currency)
        price_usd = money.to_usd(offer.price, offer.currency)

        # --- Hard blocks (safeguards) ---------------------------------------
        if offer.seller not in KNOWN_SELLERS:
            reasons.append(f"seller '{offer.seller}' is not a trusted seller")
            return DecisionResult("blocked", reasons, warnings)

        if price_usd > memory.remaining_budget:
            reasons.append(
                f"price {price} exceeds remaining budget "
                f"{money.fmt(memory.remaining_budget)}")
            return DecisionResult("blocked", reasons, warnings)

        if not memory.profile.get("payment_on_file"):
            reasons.append("no verified payment method on file")
            return DecisionResult("blocked", reasons, warnings)

        # --- Soft signal: low rating warns but does not block ---------------
        if offer.rating and offer.rating < memory.min_rating:
            warnings.append(
                f"rating {offer.rating}★ is below your minimum "
                f"{memory.min_rating}★")

        # --- Auto-buy vs. ask ------------------------------------------------
        if price_usd <= memory.auto_buy_limit and not warnings:
            reasons.append(
                f"price {price} <= auto-buy limit "
                f"{money.fmt(memory.auto_buy_limit)}; seller trusted")
            return DecisionResult("auto_buy", reasons, warnings)

        if price_usd > memory.auto_buy_limit:
            reasons.append(
                f"price {price} > auto-buy limit "
                f"{money.fmt(memory.auto_buy_limit)}")
        return DecisionResult("ask", reasons, warnings)
