"""The Harness — the operating system for the agent.

Wires together the planner (brain), tool registry, execution engine, memory,
decision engine and tracer, and exposes a small, stable surface to the
interface layer:

    process(text)          -> run one user turn
    execute_tool(name,arg) -> mediated tool call (used by brains)
    propose_purchase(offer)-> gate a purchase through policy
    resolve(approved)      -> settle a pending approval

Crucially, *all* purchases funnel through the decision engine here, so the
policy is enforced no matter what the brain decides (steps 6 & 9).
"""

from __future__ import annotations

import datetime as _dt
import uuid

from . import config, data, money
from .brains import ClaudeBrain, LangChainBrain, MockBrain
from .decision import DecisionEngine
from .execution import ExecutionEngine, ToolCallResult
from .memory import Memory
from .models import ApprovalRequest, DecisionResult, Offer, Order, TurnResult
from .observability import Tracer
from .tools import build_registry


class Harness:
    def __init__(self, cfg: config.Config) -> None:
        self.cfg = cfg
        self.registry = build_registry()
        self.tracer = Tracer()
        self.engine = ExecutionEngine(self.registry, self.tracer)
        self.memory = Memory.load(cfg.user)
        self.decision = DecisionEngine()
        self.pending_approval: ApprovalRequest | None = None
        self.brain = self._make_brain()

    def _make_brain(self):
        if self.cfg.mode == "live":
            return ClaudeBrain(self.cfg)
        if self.cfg.mode == "langchain":
            return LangChainBrain(self.cfg)
        return MockBrain()

    def set_mode(self, mode: str) -> None:
        self.cfg.mode = mode
        self.brain = self._make_brain()

    # --- One user turn -------------------------------------------------------
    def process(self, text: str) -> TurnResult:
        self.tracer.start_turn()
        self.memory.remember("user", text)
        result = self.brain.process(self, text)
        self.memory.remember("assistant", result.message)
        return result

    # --- Mediated tool call (used by both brains) ---------------------------
    def execute_tool(self, name: str, args: dict) -> ToolCallResult:
        if name == "buy_product":
            return self._buy_via_gate(args)
        return self.engine.execute(name, args)

    # --- Purchase gating -----------------------------------------------------
    def propose_purchase(self, offer: Offer) -> TurnResult:
        """MockBrain path: returns a user-facing TurnResult."""
        decision, order = self._evaluate_and_maybe_buy(offer)
        if decision.blocked:
            return TurnResult(
                message="I can't complete that purchase: "
                        + "; ".join(decision.reasons) + ".")
        if order is not None:
            return TurnResult(message=self._order_confirmation(order, decision))
        # Needs approval.
        return TurnResult(
            message=self._approval_prompt(offer, decision),
            pending_approval=self.pending_approval)

    def _buy_via_gate(self, args: dict) -> ToolCallResult:
        """ClaudeBrain path: returns a ToolCallResult for the tool loop."""
        offer = data.find_offer(args.get("offer_id", ""))
        if not offer:
            return ToolCallResult(ok=False,
                                  error=f"unknown offer: {args.get('offer_id')}")
        decision, order = self._evaluate_and_maybe_buy(offer)
        if decision.blocked:
            return ToolCallResult(
                ok=False, error="blocked: " + "; ".join(decision.reasons),
                value={"status": "blocked", "reasons": decision.reasons})
        if order is not None:
            return ToolCallResult(ok=True, value={
                "status": "ordered", "order_id": order.id,
                "price": order.price, "seller": order.seller})
        return ToolCallResult(ok=True, value={
            "status": "awaiting_approval", "reasons": decision.reasons,
            "note": "Do not tell the user this is purchased."})

    def _evaluate_and_maybe_buy(self, offer: Offer):
        decision = self.decision.evaluate(offer, self.memory)
        for r in decision.reasons:
            self.tracer.policy("rule", detail=r)
        for w in decision.warnings:
            self.tracer.policy("warning", detail=w)

        if decision.blocked:
            self.tracer.safeguard("purchase blocked", offer=offer.id,
                                  reason="; ".join(decision.reasons))
            return decision, None
        if decision.action == "auto_buy":
            self.tracer.safeguard("auto-buy within limit", offer=offer.id,
                                  price=money.fmt(offer.price, offer.currency))
            return decision, self._execute_buy(offer)
        # ask
        self.tracer.safeguard(
            "approval required", offer=offer.id,
            price=money.fmt(offer.price, offer.currency),
            limit=money.fmt(self.memory.auto_buy_limit),
            seller=offer.seller)
        self.pending_approval = ApprovalRequest(offer, decision)
        return decision, None

    def _execute_buy(self, offer: Offer) -> Order | None:
        # The engine enforces that a 'purchase' permission is granted — proof
        # that the harness, not the model, authorizes real-world actions.
        res = self.engine.execute("buy_product", {"offer_id": offer.id},
                                  permissions={"purchase"})
        if not res.ok:
            return None
        placed = _dt.date.today()
        order = Order(
            id="A" + uuid.uuid4().hex[:8].upper(),
            offer_id=offer.id, title=offer.title, seller=offer.seller,
            price=offer.price, delivery_days=offer.delivery_days,
            placed_at=placed.isoformat(), currency=offer.currency)
        self.memory.record_purchase(order)
        return order

    # --- Approval resolution -------------------------------------------------
    def resolve(self, approved: bool) -> str:
        req = self.pending_approval
        self.pending_approval = None
        if req is None:
            return "Nothing was awaiting approval."
        if not approved:
            return "Okay — cancelled. Nothing was purchased."
        order = self._execute_buy(req.offer)
        if order is None:
            return "Purchase failed at checkout; no charge was made."
        return self._order_confirmation(order, req.decision)

    # --- Message builders ----------------------------------------------------
    def _order_confirmation(self, order: Order, decision: DecisionResult) -> str:
        eta = (_dt.date.today()
               + _dt.timedelta(days=order.delivery_days)).strftime("%a %b %-d"
               if _supports_dash() else "%a %b %d")
        prefix = ("Auto-bought (within your limit). "
                  if decision.action == "auto_buy" else "Ordered. ")
        return (f"{prefix}Order #{order.id} — \"{order.title}\" from "
                f"{order.seller} for {money.fmt(order.price, order.currency)}. "
                f"Est. delivery {eta}. Saved to purchase history.")

    def _approval_prompt(self, offer: Offer, decision: DecisionResult) -> str:
        warn = ("  ! " + "; ".join(decision.warnings) + "\n"
                if decision.warnings else "")
        return (f"{warn}Confirm purchase of \"{offer.title}\" from "
                f"{offer.seller} for "
                f"{money.fmt_with_usd(offer.price, offer.currency)}? This is "
                "above your auto-buy limit, so I need explicit approval.")


def _supports_dash() -> bool:
    import platform
    return platform.system() != "Windows"
