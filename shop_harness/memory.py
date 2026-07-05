"""Memory store — persistent + working memory for the agent.

Holds long-lived facts (preferences, budget, addresses, purchase history) and
short-lived conversational state (recent messages, last presented offers).
Persisted to a local JSON file so it survives restarts. Maps to step 5.

Note: in a real system, sensitive fields (payment, addresses) would live in a
secrets vault, not plain JSON. Here they're clearly fake and local-only.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any

from .models import Offer, Order

DEFAULT_STORE = os.path.join(os.path.expanduser("~"), ".shop_harness_memory.json")


def _default_profile(user: str) -> dict[str, Any]:
    return {
        "user": user,
        "preferences": {
            "preferred_brands": ["Dell", "Apple"],
            "preferred_sellers": ["Amazon", "Best Buy"],
        },
        "budget_usd": 1500.0,
        "spent_usd": 0.0,
        # Policy knobs the decision engine reads (see decision.py).
        "auto_buy_limit_usd": 50.0,
        "min_rating": 4.0,
        "payment_on_file": True,           # fake, for the demo
        "shipping_address": "REDACTED (stored securely)",
        "purchase_history": [],            # list[Order-as-dict]
    }


@dataclass
class Memory:
    """Wraps the persisted profile plus volatile per-session working memory."""

    user: str
    path: str = DEFAULT_STORE
    profile: dict[str, Any] = field(default_factory=dict)
    # Volatile working memory (not persisted):
    conversation: list[dict[str, str]] = field(default_factory=list)
    last_offers: list[Offer] = field(default_factory=list)

    @classmethod
    def load(cls, user: str, path: str = DEFAULT_STORE) -> "Memory":
        m = cls(user=user, path=path)
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    store = json.load(fh)
                m.profile = store.get(user) or _default_profile(user)
            except (json.JSONDecodeError, OSError):
                m.profile = _default_profile(user)
        else:
            m.profile = _default_profile(user)
        return m

    def save(self) -> None:
        store = {}
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as fh:
                    store = json.load(fh)
            except (json.JSONDecodeError, OSError):
                store = {}
        store[self.user] = self.profile
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(store, fh, indent=2)

    # --- Typed accessors -----------------------------------------------------
    @property
    def budget(self) -> float:
        return float(self.profile.get("budget_usd", 0.0))

    @property
    def spent(self) -> float:
        return float(self.profile.get("spent_usd", 0.0))

    @property
    def remaining_budget(self) -> float:
        return self.budget - self.spent

    @property
    def auto_buy_limit(self) -> float:
        return float(self.profile.get("auto_buy_limit_usd", 0.0))

    @property
    def min_rating(self) -> float:
        return float(self.profile.get("min_rating", 0.0))

    @property
    def preferred_brands(self) -> list[str]:
        return self.profile.get("preferences", {}).get("preferred_brands", [])

    @property
    def preferred_sellers(self) -> list[str]:
        return self.profile.get("preferences", {}).get("preferred_sellers", [])

    # --- Mutations -----------------------------------------------------------
    def add_preferred_brand(self, brand: str) -> None:
        brands = self.profile.setdefault("preferences", {}).setdefault(
            "preferred_brands", [])
        if brand not in brands:
            brands.insert(0, brand)
        self.save()

    def set_budget(self, amount: float) -> None:
        self.profile["budget_usd"] = float(amount)
        self.save()

    def record_purchase(self, order: Order) -> None:
        from dataclasses import asdict
        from . import money
        self.profile.setdefault("purchase_history", []).append(asdict(order))
        # Budget is tracked in the base currency (USD), so normalize.
        self.profile["spent_usd"] = self.spent + money.to_usd(
            order.price, order.currency)
        self.save()

    def purchase_history(self) -> list[dict[str, Any]]:
        return self.profile.get("purchase_history", [])

    def remember(self, role: str, content: str) -> None:
        self.conversation.append({"role": role, "content": content})
