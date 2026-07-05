"""Core data types shared across the harness.

Plain dataclasses so the whole system is easy to inspect, serialize, and test.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Optional


@dataclass
class Product:
    """A product concept, independent of any particular seller."""

    id: str
    title: str
    category: str
    specs: dict[str, str] = field(default_factory=dict)


@dataclass
class Offer:
    """A specific purchasable listing of a product from one seller."""

    id: str
    title: str
    seller: str
    price: float
    currency: str = "USD"
    rating: float = 0.0
    review_count: int = 0
    shipping: str = "standard"
    delivery_days: int = 5
    in_stock: bool = True

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Review:
    product_id: str
    rating: float
    count: int
    summary: str
    pros: list[str] = field(default_factory=list)
    cons: list[str] = field(default_factory=list)


@dataclass
class Order:
    id: str
    offer_id: str
    title: str
    seller: str
    price: float
    delivery_days: int
    placed_at: str
    currency: str = "USD"


@dataclass
class DecisionResult:
    """Output of the decision/policy engine for a proposed purchase."""

    action: str  # "auto_buy" | "ask" | "blocked"
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return self.action == "blocked"


@dataclass
class ApprovalRequest:
    """A purchase paused by the harness, awaiting explicit user approval."""

    offer: Offer
    decision: DecisionResult


@dataclass
class TurnResult:
    """What the harness hands back to the interface after one user turn."""

    message: str
    plan: Optional[list[str]] = None
    pending_approval: Optional[ApprovalRequest] = None
