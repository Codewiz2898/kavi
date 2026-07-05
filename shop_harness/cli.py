"""Interactive CLI — the chat interface + conversation manager.

Drives the harness and makes each architectural layer visible: the PLAN box
(planner), ``> tool`` lines (execution engine), ``policy`` / ``SAFEGUARD``
events (decision engine), and the ``/memory`` & ``/trace`` commands
(memory & observability).
"""

from __future__ import annotations

import sys
from typing import Iterator, Optional

from . import config, money, render
from .harness import Harness
from .observability import TraceEvent

POLICY_TEXT = """\
Decision policy (enforced by the harness, outside the LLM):
  price <= auto-buy limit  & trusted seller & rating ok  -> auto-buy
  price >  auto-buy limit                                -> ask for approval
  untrusted / unknown seller                             -> never buy (blocked)
  price > remaining budget                               -> blocked (spend limit)
  rating < your minimum                                  -> warn, then ask
  no verified payment method                             -> blocked"""


class CLI:
    def __init__(self, cfg: config.Config) -> None:
        self.cfg = cfg
        self.harness = Harness(cfg)
        self._script: Optional[Iterator[str]] = None

    # --- Entry ---------------------------------------------------------------
    def run(self, script: Optional[list[str]] = None) -> None:
        render.init(self.cfg.color)
        if script is not None:
            self._script = iter(script)
        self._banner()
        while True:
            try:
                line = self._read(render.c("you > ", "bold", "green"))
            except (EOFError, StopIteration):
                break
            line = line.strip()
            if not line:
                continue
            if line.startswith("/"):
                if self._command(line):
                    break
                continue
            self._turn(line)
        print(render.c("\nbye.", "dim"))

    # --- I/O -----------------------------------------------------------------
    def _read(self, prompt: str) -> str:
        if self._script is not None:
            line = next(self._script)  # raises StopIteration to end the demo
            print(prompt + line)
            return line
        return input(prompt)

    # --- One turn ------------------------------------------------------------
    def _turn(self, line: str) -> None:
        try:
            res = self.harness.process(line)
        except Exception as exc:  # keep the REPL alive on any brain/API error
            print(render.c(f"  ! error: {exc}", "red"))
            if self.cfg.mode == "live":
                print(render.c("    (try /mock to use the offline planner)", "dim"))
            return

        if res.plan:
            print(render.box("PLAN", res.plan, color="cyan"))
        self._render_events(self.harness.tracer.current)
        print(render.c("\nassistant > ", "bold", "blue") + res.message + "\n")

        if res.pending_approval is not None:
            self._handle_approval()

    def _handle_approval(self) -> None:
        try:
            ans = self._read(render.c("  confirm [y/N] > ", "bold", "yellow"))
        except (EOFError, StopIteration):
            ans = "n"
        approved = ans.strip().lower() in ("y", "yes")
        msg = self.harness.resolve(approved)
        symbol = render.c("  OK ", "green") if approved else render.c("  -- ", "dim")
        print(symbol + msg + "\n")

    # --- Rendering trace events ---------------------------------------------
    def _render_events(self, events: list[TraceEvent]) -> None:
        for ev in events:
            if ev.kind == "tool":
                print(self._fmt_tool(ev))
            elif ev.kind == "policy":
                print(render.c(f"  policy   {ev.detail.get('detail', ev.label)}",
                               "dim"))
            elif ev.kind == "safeguard":
                extra = " ".join(f"{k}={v}" for k, v in ev.detail.items())
                print(render.c(f"  SAFEGUARD  {ev.label}  {extra}", "yellow"))
            elif ev.kind == "llm":
                print(render.c(
                    f"  llm      {ev.label}  ${ev.cost_usd:.4f}", "dim"))
            elif ev.kind == "error":
                print(render.c(f"  ! {ev.label}", "red"))

    def _fmt_tool(self, ev: TraceEvent) -> str:
        d = ev.detail
        arg = ""
        if "args" in d and d["args"]:
            first = next(iter(d["args"].values()))
            if isinstance(first, list):
                arg = f"[{len(first)} offers]"
            else:
                arg = str(first)[:34]
        call = f"{ev.label}({arg})"
        latency = f"{ev.latency_ms:5.0f}ms" if ev.latency_ms else "     -"
        if d.get("retrying"):
            status = render.c("retry", "yellow")
            note = render.c(f"  <- {d.get('error', '')}", "dim")
            return f"  > tool  {call:<38} {status} {latency}{note}"
        if ev.ok:
            status = render.c("ok", "green")
            flags = []
            if d.get("cached"):
                flags.append("[cache]")
            if d.get("attempts", 1) > 1:
                flags.append(f"[retry x{d['attempts']}]")
            tail = ("  " + " ".join(flags)) if flags else ""
            return f"  > tool  {call:<38} {status}  {latency}{render.c(tail, 'dim')}"
        status = render.c("FAIL", "red")
        return f"  > tool  {call:<38} {status} {latency}  {render.c(d.get('error',''),'red')}"

    # --- Slash commands ------------------------------------------------------
    def _command(self, line: str) -> bool:
        parts = line.split()
        cmd, args = parts[0].lower(), parts[1:]
        if cmd in ("/quit", "/exit", "/q"):
            return True
        if cmd == "/help":
            self._help()
        elif cmd == "/memory":
            self._show_memory()
        elif cmd == "/trace":
            self._show_trace()
        elif cmd == "/policy":
            print(render.c(POLICY_TEXT, "dim"))
        elif cmd == "/tools":
            self._show_tools()
        elif cmd == "/budget" and args:
            self.harness.memory.set_budget(float(args[0].replace(",", "")))
            print(f"  budget set to ${self.harness.memory.budget:,.0f}")
        elif cmd == "/prefer" and args:
            self.harness.memory.add_preferred_brand(args[0].title())
            print(f"  will prioritize {args[0].title()}")
        elif cmd in ("/mock", "/live", "/langchain"):
            self._switch_mode(cmd.strip("/"))
        elif cmd == "/reset":
            self.harness.memory.conversation.clear()
            self.harness.memory.last_offers.clear()
            print("  conversation cleared (memory kept)")
        else:
            print(render.c(f"  unknown command: {cmd} (try /help)", "dim"))
        return False

    def _switch_mode(self, mode: str) -> None:
        if mode == "live" and not config.anthropic_available():
            print(render.c(
                "  cannot switch to LIVE: set ANTHROPIC_API_KEY and "
                "`pip install anthropic` first.", "yellow"))
            return
        if mode == "langchain" and not config.langchain_available():
            print(render.c(
                "  cannot switch to LANGCHAIN: set ANTHROPIC_API_KEY and "
                "`pip install \"shop-harness[langchain]\"` first.", "yellow"))
            return
        self.harness.set_mode(mode)
        print(f"  planner mode -> {render.c(mode.upper(), 'bold')}")

    # --- Command bodies ------------------------------------------------------
    def _banner(self) -> None:
        m = self.harness.memory
        print()
        print(render.c("  Shopping Assistant Harness", "bold", "cyan")
              + render.c(f"   planner={self.cfg.model}  mode={self.cfg.mode.upper()}",
                         "dim"))
        print(render.c("  " + "-" * 66, "cyan"))
        print(f"  Memory for '{m.user}':")
        print(f"    budget ${m.budget:,.0f} (${m.remaining_budget:,.0f} left)   "
              f"prefers: {', '.join(m.preferred_brands)}")
        print(f"    auto-buy <= ${m.auto_buy_limit:,.0f} - confirm above - "
              f"never buy: unknown sellers")
        print(render.c("  Type a request, or /help for commands.", "dim"))
        print()

    def _help(self) -> None:
        cmds = [
            ("/memory", "preferences, budget, purchase history"),
            ("/trace", "last turn's tool calls, latency, cost, policy events"),
            ("/policy", "the decision rules in effect"),
            ("/tools", "registered tools and their input schemas"),
            ("/budget N", "set the spending budget"),
            ("/prefer X", "add a preferred brand"),
            ("/mock|/live|/langchain", "switch planner: offline · Claude · LangChain"),
            ("/reset", "clear conversation (memory persists)"),
            ("/quit", "exit"),
        ]
        print()
        for name, desc in cmds:
            print(f"  {render.c(name.ljust(16), 'cyan')}{desc}")
        print()

    def _show_memory(self) -> None:
        m = self.harness.memory
        print()
        print(render.c("  Memory", "bold"))
        print(f"    user:            {m.user}")
        print(f"    budget:          ${m.budget:,.2f}  "
              f"(spent ${m.spent:,.2f}, ${m.remaining_budget:,.2f} left)")
        print(f"    auto-buy limit:  ${m.auto_buy_limit:,.2f}")
        print(f"    min rating:      {m.min_rating}star")
        print(f"    preferred brands:{', '.join(m.preferred_brands)}")
        print(f"    preferred sellers:{', '.join(m.preferred_sellers)}")
        print(f"    payment on file: {m.profile.get('payment_on_file')}")
        hist = m.purchase_history()
        print(f"    purchases ({len(hist)}):")
        for o in hist[-5:]:
            price = money.fmt(o['price'], o.get('currency', 'USD'))
            print(f"      - #{o['id']}  {o['title']}  {price}  "
                  f"{o['seller']}  ({o['placed_at']})")
        print()

    def _show_trace(self) -> None:
        events = self.harness.tracer.last
        print()
        print(render.c(f"  Trace - {len(events)} events  "
                       f"(session cost ${self.harness.tracer.session_cost_usd:.4f})",
                       "bold"))
        if not events:
            print(render.c("    (no activity yet)", "dim"))
        for ev in events:
            flag = "ok" if ev.ok else "FAIL"
            lat = f"{ev.latency_ms:.0f}ms" if ev.latency_ms else "-"
            print(f"    [{ev.kind:9}] {ev.label:<26} {flag:<4} {lat:>7}  "
                  f"{render.c(str(ev.detail)[:60], 'dim')}")
        print()

    def _show_tools(self) -> None:
        print()
        print(render.c("  Registered tools", "bold"))
        for t in self.harness.registry.all():
            params = ", ".join(
                f"{p}:{s['type']}" for p, s in t.params.items())
            perm = render.c(f"  [requires {t.requires_permission}]", "yellow") \
                if t.requires_permission else ""
            print(f"    {render.c(t.name, 'cyan')}({params}){perm}")
            print(render.c(f"        {t.description}", "dim"))
        print()


DEMO_SCRIPT = [
    "find me the cheapest MacBook Air M4, read reviews, and show the top 3",
    "buy the first one",
    "y",
    "find a USB-C cable",
    "buy the cheapest one",
    # Fashion — where Flipkart and Myntra compete, priced in INR.
    "find Nike Revolution 7 running shoes and compare",
    "buy the cheapest one",
    "/memory",
    "/quit",
]


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cfg = config.Config.detect()
    if "--mock" in argv:
        cfg.mode = "mock"
    if "--live" in argv:
        cfg.mode = "live"
    if "--langchain" in argv:
        cfg.mode = "langchain"
    if "--no-color" in argv:
        cfg.color = False

    cli = CLI(cfg)
    cli.run(script=DEMO_SCRIPT if "--demo" in argv else None)
    return 0
