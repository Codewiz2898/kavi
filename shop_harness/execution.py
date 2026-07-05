"""Execution engine — the mediator between the LLM and the outside world.

Every tool call passes through here so we can, in one place (step 4):
    * validate inputs against the tool's schema
    * enforce permissions
    * retry transient failures with backoff
    * cache read-only results within a session
    * record latency / cost / outcome to the tracer

The LLM never calls a tool function directly; it asks the engine to.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from .observability import Tracer
from .tools import Tool, ToolError, ToolRegistry, TransientError


@dataclass
class ToolCallResult:
    ok: bool
    value: Any = None
    error: str | None = None
    cached: bool = False
    attempts: int = 1


class PermissionDenied(RuntimeError):
    pass


class ExecutionEngine:
    def __init__(self, registry: ToolRegistry, tracer: Tracer,
                 max_retries: int = 2) -> None:
        self.registry = registry
        self.tracer = tracer
        self.max_retries = max_retries
        self._cache: dict[str, Any] = {}

    def execute(self, name: str, args: dict[str, Any],
                permissions: set[str] | None = None) -> ToolCallResult:
        permissions = permissions or set()
        tool = self.registry.get(name)

        # 1. Validate inputs before doing anything.
        try:
            tool.validate(args)
        except ToolError as exc:
            self.tracer.tool(name, ok=False, latency_ms=0.0, error=str(exc))
            return ToolCallResult(ok=False, error=str(exc))

        # 2. Enforce permissions (safeguard).
        if tool.requires_permission and tool.requires_permission not in permissions:
            msg = f"permission '{tool.requires_permission}' required for {name}"
            self.tracer.tool(name, ok=False, latency_ms=0.0, error=msg)
            raise PermissionDenied(msg)

        # 3. Serve from cache if this idempotent call was seen this session.
        key = self._cache_key(name, args)
        if tool.cacheable and key in self._cache:
            self.tracer.tool(name, ok=True, latency_ms=0.0, cached=True,
                             args=args)
            return ToolCallResult(ok=True, value=self._cache[key], cached=True)

        # 4. Run with retry/backoff on transient errors.
        return self._run_with_retry(tool, name, args, key)

    def _run_with_retry(self, tool: Tool, name: str, args: dict[str, Any],
                        key: str) -> ToolCallResult:
        attempt = 0
        while True:
            attempt += 1
            start = time.perf_counter()
            try:
                value = tool.func(**args)
                latency = (time.perf_counter() - start) * 1000
                if tool.cacheable:
                    self._cache[key] = value
                self.tracer.tool(name, ok=True, latency_ms=latency,
                                 attempts=attempt, args=args)
                return ToolCallResult(ok=True, value=value, attempts=attempt)
            except TransientError as exc:
                latency = (time.perf_counter() - start) * 1000
                if attempt > self.max_retries:
                    self.tracer.tool(name, ok=False, latency_ms=latency,
                                     attempts=attempt, error=str(exc))
                    return ToolCallResult(ok=False, error=str(exc),
                                          attempts=attempt)
                self.tracer.tool(name, ok=False, latency_ms=latency,
                                 attempts=attempt, retrying=True, error=str(exc),
                                 args=args)
                time.sleep(0.05 * attempt)  # tiny backoff
            except ToolError as exc:
                latency = (time.perf_counter() - start) * 1000
                self.tracer.tool(name, ok=False, latency_ms=latency,
                                 attempts=attempt, error=str(exc))
                return ToolCallResult(ok=False, error=str(exc), attempts=attempt)

    @staticmethod
    def _cache_key(name: str, args: dict[str, Any]) -> str:
        import json
        return name + ":" + json.dumps(args, sort_keys=True, default=str)
