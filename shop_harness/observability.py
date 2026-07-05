"""Observability — a structured trace of everything the harness does.

Records planner prompts, tool calls, latency, retries, cost, policy events and
failures so a run can be replayed and debugged. This is the `/trace` command's
data source and maps to step 8 of the reference architecture.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class TraceEvent:
    kind: str  # "plan" | "tool" | "policy" | "safeguard" | "llm" | "error"
    label: str
    ok: bool = True
    latency_ms: Optional[float] = None
    cost_usd: float = 0.0
    detail: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)


class Tracer:
    """Collects events for the current turn (and keeps a running total cost)."""

    def __init__(self) -> None:
        self._current: list[TraceEvent] = []
        self._last: list[TraceEvent] = []
        self.session_cost_usd: float = 0.0

    def start_turn(self) -> None:
        if self._current:
            self._last = self._current
        self._current = []

    def record(self, event: TraceEvent) -> TraceEvent:
        self.session_cost_usd += event.cost_usd
        self._current.append(event)
        return event

    # Convenience constructors ------------------------------------------------
    def tool(self, name: str, ok: bool, latency_ms: float, cost_usd: float = 0.0,
             **detail: Any) -> TraceEvent:
        return self.record(TraceEvent("tool", name, ok, latency_ms, cost_usd, detail))

    def policy(self, label: str, **detail: Any) -> TraceEvent:
        return self.record(TraceEvent("policy", label, detail=detail))

    def safeguard(self, label: str, **detail: Any) -> TraceEvent:
        return self.record(TraceEvent("safeguard", label, detail=detail))

    def llm(self, label: str, latency_ms: float, cost_usd: float, **detail: Any) -> TraceEvent:
        return self.record(TraceEvent("llm", label, True, latency_ms, cost_usd, detail))

    def error(self, label: str, **detail: Any) -> TraceEvent:
        return self.record(TraceEvent("error", label, ok=False, detail=detail))

    # Access ------------------------------------------------------------------
    @property
    def current(self) -> list[TraceEvent]:
        return self._current

    @property
    def last(self) -> list[TraceEvent]:
        """The most recently completed turn's events (for `/trace`)."""
        return self._current or self._last
