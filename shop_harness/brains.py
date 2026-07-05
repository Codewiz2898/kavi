"""Planners ("brains").

A brain turns a user message into a plan + a sequence of tool calls, using the
harness to actually run those tools. Two interchangeable implementations:

    MockBrain   — deterministic state machine. Zero setup, always runs, used for
                  tests and offline demos. Simulates an LLM's tool selection.
    ClaudeBrain — real Anthropic tool-calling loop (LIVE mode).

Both go through the *same* execution engine and decision gate, which is the
whole point: the harness's guarantees don't depend on which brain is driving.
"""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING

from . import config, data, money
from .models import Offer, TurnResult

if TYPE_CHECKING:
    from .harness import Harness


_BUY_WORDS = ("buy", "purchase", "order", "checkout", "get it", "take the")
_SEARCH_HINTS = ("find", "search", "cheapest", "compare", "looking for",
                 "show", "recommend", "best", "price")
_FILLER = {"find", "me", "the", "a", "an", "cheapest", "please", "get", "search",
           "for", "looking", "want", "need", "show", "top", "3", "three", "and",
           "read", "reviews", "review", "check", "delivery", "compare", "prices",
           "price", "some", "my", "best", "recommend", "options", "option",
           "buy", "purchase", "i", "you", "can", "to"}


class MockBrain:
    """Deterministic planner that mimics an LLM's tool-use decisions."""

    def process(self, harness: "Harness", text: str) -> TurnResult:
        low = text.lower().strip()

        if self._is_preference(low):
            return self._handle_preference(harness, low)
        if self._is_buy(low):
            return self._handle_buy(harness, low)
        # Default: treat as a product search / shopping request.
        return self._handle_search(harness, text)

    # --- Intent detection ----------------------------------------------------
    def _is_buy(self, low: str) -> bool:
        return any(w in low for w in _BUY_WORDS)

    def _is_preference(self, low: str) -> bool:
        return bool(re.search(r"\b(i (prefer|like|love)|set (my )?budget)\b", low))

    # --- Handlers ------------------------------------------------------------
    def _handle_preference(self, harness: "Harness", low: str):
        m = re.search(r"set (?:my )?budget (?:to )?\$?([\d,]+)", low)
        if m:
            amount = float(m.group(1).replace(",", ""))
            harness.memory.set_budget(amount)
            return TurnResult(message=f"Updated budget to ${amount:,.0f}.")
        m = re.search(r"(?:prefer|like|love)\s+([a-z0-9 ]+)", low)
        if m:
            brand = m.group(1).strip().split()[0].title()
            harness.memory.add_preferred_brand(brand)
            return TurnResult(
                message=f"Noted — I'll prioritize {brand} in future searches.")
        return TurnResult(message="Got it.")

    def _handle_search(self, harness: "Harness", text: str) -> TurnResult:
        query = self._extract_query(text)
        plan = [
            f"goal: shop for \"{query}\", review-checked, best options",
            "1. search Amazon · Best Buy · Walmart · Flipkart · Myntra",
            "2. compare_prices across all offers (normalized to USD)",
            "3. search_reviews on the top candidate",
            "4. present top 3 -> await approval before any purchase",
        ]

        offers: list[dict] = []
        for tool in ("search_amazon", "search_best_buy", "search_walmart",
                     "search_flipkart", "search_myntra"):
            res = harness.execute_tool(tool, {"product": query})
            if res.ok and res.value:
                offers.extend(res.value)

        if not offers:
            return TurnResult(
                message=f"I couldn't find any offers for \"{query}\". "
                        "Try a different product name.",
                plan=plan)

        cmp_res = harness.execute_tool("compare_prices", {"offers": offers})
        ranked = cmp_res.value if cmp_res.ok else offers
        ranked = self._apply_preferences(harness, ranked)

        # Reviews for the top candidate.
        top_title = ranked[0]["title"]
        rev = harness.execute_tool("search_reviews", {"product": top_title})

        top3 = [data.find_offer(o["id"]) for o in ranked[:3]]
        top3 = [o for o in top3 if o]
        harness.memory.last_offers = top3

        # Record a policy note about the cheapest option.
        cheapest = top3[0]
        harness.tracer.policy(
            "pre-check",
            cheapest=f"{money.fmt(cheapest.price, cheapest.currency)} "
                     f"@ {cheapest.seller}",
            auto_buy_limit=money.fmt(harness.memory.auto_buy_limit))

        msg = self._render_results(harness, top3, rev)
        return TurnResult(message=msg, plan=plan)

    def _handle_buy(self, harness: "Harness", low: str) -> TurnResult:
        offer = self._resolve_reference(harness, low)
        if not offer:
            return TurnResult(
                message="I'm not sure which item you mean. Search for a product "
                        "first, then say e.g. \"buy the first one\".")
        return harness.propose_purchase(offer)

    # --- Helpers -------------------------------------------------------------
    def _extract_query(self, text: str) -> str:
        # Prefer an explicit URL if present.
        url = re.search(r"https?://\S+", text)
        if url:
            return url.group(0)
        words = re.findall(r"[A-Za-z0-9\"']+", text)
        kept = [w for w in words if w.lower() not in _FILLER]
        return " ".join(kept).strip(" \"'") or text

    def _apply_preferences(self, harness: "Harness", ranked: list[dict]) -> list[dict]:
        """Stable-boost preferred brands/sellers without ignoring price."""
        brands = [b.lower() for b in harness.memory.preferred_brands]
        sellers = [s.lower() for s in harness.memory.preferred_sellers]

        def score(o: dict) -> tuple:
            pref = 0
            title = o["title"].lower()
            if any(b in title for b in brands):
                pref -= 1
            if o["seller"].lower() in sellers:
                pref -= 0  # sellers are a weaker signal than price here
            # Normalize to a base currency so cross-currency offers compare.
            usd = money.to_usd(o["price"], o.get("currency", "USD"))
            # Primary key: price; preference only breaks near-ties.
            return (round(usd / 25), pref, usd)

        return sorted(ranked, key=score)

    def _resolve_reference(self, harness: "Harness", low: str) -> Offer | None:
        offers = harness.memory.last_offers
        if not offers:
            return None
        ordinals = {"first": 0, "1st": 0, "1": 0, "one": 0, "cheapest": 0,
                    "second": 1, "2nd": 1, "2": 1,
                    "third": 2, "3rd": 2, "3": 2}
        for word, idx in ordinals.items():
            if re.search(rf"\b{re.escape(word)}\b", low) and idx < len(offers):
                return offers[idx]
        for o in offers:  # seller mention, e.g. "buy the amazon one"
            if o.seller.lower() in low:
                return o
        return offers[0]  # default to the top recommendation

    def _render_results(self, harness, offers: list[Offer], rev) -> str:
        lines = [f"Here are the top {len(offers)} for "
                 f"\"{offers[0].title}\":", ""]
        for i, o in enumerate(offers, 1):
            tag = "  <- best value" if i == 1 else ""
            price = money.fmt(o.price, o.currency)
            lines.append(
                f"  {i}. {price:>12}  {o.seller:<11} {o.rating}star  "
                f"{o.shipping} / {o.delivery_days}-day{tag}")
        if rev.ok and rev.value.get("found"):
            v = rev.value
            lines += ["", f"  Reviews ({v['rating']}star, {v['count']}): {v['summary']}"]
        cheapest = offers[0]
        cheapest_price = money.fmt_with_usd(cheapest.price, cheapest.currency)
        lines.append("")
        if money.to_usd(cheapest.price, cheapest.currency) > harness.memory.auto_buy_limit:
            lines.append(
                f"Cheapest is {cheapest_price} at {cheapest.seller}. "
                f"That's above your {money.fmt(harness.memory.auto_buy_limit)} "
                "auto-buy limit, so I'll need your OK before purchasing.")
        else:
            lines.append(
                f"Cheapest is {cheapest_price} at {cheapest.seller} — "
                "within your auto-buy limit.")
        return "\n".join(lines)


class ClaudeBrain:
    """Real Anthropic tool-calling planner (LIVE mode)."""

    def __init__(self, cfg: config.Config) -> None:
        self.cfg = cfg

    def process(self, harness: "Harness", text: str) -> TurnResult:
        import anthropic

        client = anthropic.Anthropic()
        tools = [t.anthropic_schema() for t in harness.registry.all()
                 if t.name != "buy_product" or True]
        system = self._system_prompt(harness)

        messages = [{"role": "user", "content": text}]
        plan = self._make_plan(client, system, text, harness)

        final_text = ""
        for _ in range(8):  # cap tool-loop iterations
            resp = client.messages.create(
                model=self.cfg.model, max_tokens=1024,
                system=system, tools=tools, messages=messages)
            harness.tracer.llm("planner.turn",
                               latency_ms=0.0,
                               cost_usd=_cost(resp.usage),
                               stop=resp.stop_reason)
            messages.append({"role": "assistant", "content": resp.content})

            tool_uses = [b for b in resp.content if b.type == "tool_use"]
            texts = [b.text for b in resp.content if b.type == "text"]
            if texts:
                final_text = "\n".join(texts)
            if not tool_uses:
                break

            results = []
            for tu in tool_uses:
                res = harness.execute_tool(tu.name, dict(tu.input))
                results.append({
                    "type": "tool_result", "tool_use_id": tu.id,
                    "content": _tool_result_text(res),
                })
            messages.append({"role": "user", "content": results})

        return TurnResult(message=final_text or "(no response)", plan=plan,
                          pending_approval=harness.pending_approval)

    def _make_plan(self, client, system, text, harness) -> list[str]:
        try:
            resp = client.messages.create(
                model=self.cfg.model, max_tokens=400, system=system,
                messages=[{"role": "user", "content":
                           f"Draft a short numbered plan (max 7 steps) to handle "
                           f"this request. Only the plan.\n\nRequest: {text}"}])
            harness.tracer.llm("planner.plan", latency_ms=0.0,
                               cost_usd=_cost(resp.usage))
            body = "".join(b.text for b in resp.content if b.type == "text")
            return [ln.strip() for ln in body.splitlines() if ln.strip()]
        except Exception:
            return ["(planner produced no explicit plan)"]

    def _system_prompt(self, harness) -> str:
        m = harness.memory
        return (
            "You are a shopping assistant operating inside a harness. You reason "
            "and choose tools; deterministic code executes them. Never claim a "
            "purchase succeeded unless a buy_product tool result confirms it. "
            "buy_product is gated by a policy engine: it may return "
            "'awaiting_approval' or 'blocked' — respect that.\n"
            f"User preferences: brands={m.preferred_brands}, "
            f"budget=${m.remaining_budget:,.0f} remaining, "
            f"auto-buy limit=${m.auto_buy_limit:,.0f}.")


class LangChainBrain:
    """Planner built on LangChain's tool-calling agent.

    LangChain owns only the *reasoning + tool loop*. Our tools are wrapped so
    they still run through ``harness.execute_tool`` — meaning validation,
    ret/cache, permissions and the purchase decision-gate are unchanged. The
    framework never sees the raw tool functions or the policy engine.
    """

    def __init__(self, cfg: config.Config) -> None:
        self.cfg = cfg

    def process(self, harness: "Harness", text: str) -> TurnResult:
        try:
            from langchain.agents import AgentExecutor, create_tool_calling_agent
            from langchain_anthropic import ChatAnthropic
            from langchain_core.prompts import ChatPromptTemplate
        except ImportError as exc:
            raise RuntimeError(
                "LangChain not installed; run "
                "`pip install \"shop-harness[langchain]\"` (needs Python "
                "3.11–3.13 for prebuilt wheels), or use /mock or /live.") from exc

        tools = _langchain_tools(harness)
        llm = ChatAnthropic(model=self.cfg.model, max_tokens=1024)
        prompt = ChatPromptTemplate.from_messages([
            ("system", self._system_prompt(harness)),
            ("human", "{input}"),
            ("placeholder", "{agent_scratchpad}"),
        ])
        agent = create_tool_calling_agent(llm, tools, prompt)
        executor = AgentExecutor(agent=agent, tools=tools, max_iterations=8,
                                 handle_parsing_errors=True)

        # Tool calls are already traced (they run through harness.execute_tool).
        # A callback handler adds the LLM-side observability LangChain hides:
        # token usage, cost and per-call latency, fed into the same Tracer.
        callback = _tracer_callback(harness.tracer)
        result = executor.invoke({"input": text}, config={"callbacks": [callback]})
        return TurnResult(message=result.get("output", "(no response)"),
                          pending_approval=harness.pending_approval)

    def _system_prompt(self, harness) -> str:
        m = harness.memory
        return (
            "You are a shopping assistant operating inside a harness. You reason "
            "and choose tools; deterministic code executes them. Never claim a "
            "purchase succeeded unless a buy_product tool result confirms it. "
            "buy_product is gated by a policy engine: it may return "
            "'awaiting_approval' or 'blocked' — respect that.\n"
            f"User preferences: brands={m.preferred_brands}, "
            f"budget=${m.remaining_budget:,.0f} remaining, "
            f"auto-buy limit=${m.auto_buy_limit:,.0f}.")


def _tracer_callback(tracer):
    """A LangChain callback handler that records LLM calls into our Tracer.

    Captures per-call latency and token usage (→ cost) for every model call the
    agent makes — the observability AgentExecutor otherwise hides. Tool calls
    are NOT recorded here (they're already traced via harness.execute_tool), so
    /trace shows both layers without double-counting.
    """
    from langchain_core.callbacks import BaseCallbackHandler

    class _HarnessTracerCallback(BaseCallbackHandler):
        def __init__(self) -> None:
            self._start: dict = {}

        def on_chat_model_start(self, serialized, messages, *, run_id=None, **kw):
            self._start[run_id] = time.perf_counter()

        def on_llm_start(self, serialized, prompts, *, run_id=None, **kw):
            self._start[run_id] = time.perf_counter()

        def on_llm_end(self, response, *, run_id=None, **kw):
            start = self._start.pop(run_id, None)
            latency = (time.perf_counter() - start) * 1000 if start else 0.0
            in_tok, out_tok = _usage_from_response(response)
            cost = (in_tok / 1_000_000 * config.PRICE_PER_MTOK_IN
                    + out_tok / 1_000_000 * config.PRICE_PER_MTOK_OUT)
            tracer.llm("langchain.llm", latency_ms=latency, cost_usd=cost,
                       in_tok=in_tok, out_tok=out_tok)

    return _HarnessTracerCallback()


def _usage_from_response(response) -> tuple[int, int]:
    """Extract (input_tokens, output_tokens) from a LangChain LLMResult,
    tolerating the several shapes providers use."""
    out = getattr(response, "llm_output", None) or {}
    usage = out.get("usage") or out.get("token_usage") or {}
    in_tok = usage.get("input_tokens") or usage.get("prompt_tokens")
    out_tok = usage.get("output_tokens") or usage.get("completion_tokens")
    if in_tok is None:  # newer LangChain puts it on the message
        try:
            meta = response.generations[0][0].message.usage_metadata or {}
            in_tok, out_tok = meta.get("input_tokens"), meta.get("output_tokens")
        except (AttributeError, IndexError, TypeError):
            pass
    return int(in_tok or 0), int(out_tok or 0)


def _langchain_tools(harness: "Harness") -> list:
    """Wrap each registry tool as a LangChain StructuredTool that dispatches
    through harness.execute_tool (so all harness guarantees still apply)."""
    from langchain_core.tools import StructuredTool
    from pydantic import create_model

    _pytypes = {"str": str, "int": int, "float": float, "bool": bool, "list": list}
    tools = []
    for tool in harness.registry.all():
        fields = {}
        for pname, spec in tool.params.items():
            pytype = _pytypes.get(spec["type"], str)
            default = ... if spec.get("required") else None
            fields[pname] = (pytype, default)
        args_model = create_model(f"{tool.name}_args", **fields)

        def _make_runner(tool_name: str):
            def _run(**kwargs):
                res = harness.execute_tool(tool_name, kwargs)
                return res.value if res.ok else f"ERROR: {res.error}"
            return _run

        tools.append(StructuredTool.from_function(
            func=_make_runner(tool.name), name=tool.name,
            description=tool.description, args_schema=args_model))
    return tools


def _tool_result_text(res) -> str:
    import json
    if not res.ok:
        return f"ERROR: {res.error}"
    return json.dumps(res.value, default=str)[:4000]


def _cost(usage) -> float:
    return (usage.input_tokens / 1_000_000 * config.PRICE_PER_MTOK_IN +
            usage.output_tokens / 1_000_000 * config.PRICE_PER_MTOK_OUT)
