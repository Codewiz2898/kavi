"""Browser-shopping CLI — the user-in-the-loop, own-session pattern.

Run:  python -m shop_harness.browser_shop

Reuses the harness's decision engine, memory, and money/currency handling, but
executes real actions in a visible browser you control:

    1. A Chromium window opens (your persistent profile).
    2. YOU sign in — the agent never touches your credentials.
    3. Search; the agent lists results.
    4. Pick one; the decision engine screens it and asks for your approval.
    5. On approval the agent drives cart -> checkout and STOPS at payment.
    6. YOU enter payment and confirm the order.

Target: automationexercise.com (a site built for automation practice).
"""

from __future__ import annotations

from dataclasses import replace

from . import config, money, render
from .decision import DecisionEngine
from .integrations.browser import AUTOMATION_EXERCISE, BrowserConfig, BrowserSession
from .memory import Memory
from .models import Offer


def _prompt(message: str) -> None:
    input(render.c("  » ", "yellow") + message + " ")


def _confirm(message: str) -> bool:
    ans = input(render.c("  confirm [y/N] ", "bold", "yellow") + message + " ")
    return ans.strip().lower() in ("y", "yes")


class BrowserShop:
    def __init__(self, cfg: config.Config,
                 site: "BrowserConfig" = AUTOMATION_EXERCISE) -> None:
        self.cfg = cfg
        self.site = site
        self.memory = Memory.load(cfg.user)
        self.decision = DecisionEngine()
        self.session = BrowserSession(site, _prompt, _confirm)
        self._last: list[dict] = []

    # --- Watchable, login-free demo -----------------------------------------
    def smoke(self, queries: list[str] | None = None) -> None:
        """Open a VISIBLE browser and run searches so you can watch the agent
        drive the site. No login, no checkout — safe to run anytime."""
        render.init(self.cfg.color)
        queries = queries or ["blue top", "dress"]
        print()
        print(render.c(f"  Browser Smoke Test — {self.site.name}", "bold", "cyan"))
        print(render.c("  A real Chromium window will open and search live.\n",
                       "dim"))
        try:
            self.session.start()
            for q in queries:
                print(render.c(f"  › typing \"{q}\" into the search box…", "dim"))
                offers = self.session.search(q)
                print(render.c(f"    {len(offers)} results:", "green"))
                for o in offers[:5]:
                    print(f"      {money.fmt(o['price'], o['currency']):>10}  "
                          f"{o['title']}")
                print()
            input(render.c("  Watch the window, then press Enter to close… ",
                           "yellow"))
        except Exception as exc:
            print(render.c(f"  ! {exc}", "red"))
        finally:
            self.session.close()
            print(render.c("  browser closed.", "dim"))

    def run(self) -> None:
        render.init(self.cfg.color)
        site = AUTOMATION_EXERCISE
        print()
        print(render.c(f"  Browser Shop — {site.name}", "bold", "cyan")
              + render.c("   (user-in-the-loop, your session)", "dim"))
        print(render.c("  " + "-" * 60, "cyan"))
        print("  The agent drives the browser; YOU sign in and pay.")
        print(render.c("  Commands: <search terms> | buy <n> | /quit", "dim"))
        print()

        try:
            self.session.start()
            self.session.ensure_signed_in()
            print(render.c("  ✓ signed in — ready.\n", "green"))
            self._loop()
        except Exception as exc:
            print(render.c(f"  ! {exc}", "red"))
        finally:
            self.session.close()
            print(render.c("\n  browser closed. bye.", "dim"))

    def _loop(self) -> None:
        while True:
            try:
                line = input(render.c("search> ", "bold", "green")).strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not line:
                continue
            if line in ("/quit", "/exit", "/q"):
                break
            if line.lower().startswith("buy "):
                self._buy(line[4:].strip())
            else:
                self._search(line)

    def _search(self, query: str) -> None:
        print(render.c(f"  › searching {AUTOMATION_EXERCISE.name}…", "dim"))
        offers = self.session.search(query)
        self._last = offers
        if not offers:
            print("  no results.")
            return
        for i, o in enumerate(offers[:10], 1):
            print(f"  {i}. {money.fmt(o['price'], o['currency']):>10}  "
                  f"{o['title']}")
        print(render.c("  → 'buy <n>' to purchase one.\n", "dim"))

    def _buy(self, ref: str) -> None:
        if not ref.isdigit() or not (1 <= int(ref) <= len(self._last)):
            print("  usage: buy <result number>")
            return
        chosen = self._last[int(ref) - 1]
        offer = Offer(id=chosen["id"], title=chosen["title"],
                      seller=chosen["seller"], price=chosen["price"],
                      currency=chosen["currency"])

        # Same policy engine as the mock harness — real actions, real screening.
        decision = self.decision.evaluate(offer, self.memory)
        if decision.blocked:
            print(render.c("  ✗ blocked: " + "; ".join(decision.reasons), "red"))
            return
        for w in decision.warnings:
            print(render.c("  ! " + w, "yellow"))

        price = money.fmt_with_usd(offer.price, offer.currency)
        # Real-world action => always require explicit approval, regardless of
        # the auto-buy limit.
        if not _confirm(f"Drive checkout for \"{offer.title}\" at {price}? "
                        "(you'll enter payment yourself)"):
            print("  cancelled.")
            return

        result = self.session.checkout(offer.id)
        print(render.c(f"  → {result['status']} at {result['url']}", "cyan"))
        print(render.c("  (nothing was charged by the agent; complete or "
                       "abandon payment yourself.)\n", "dim"))


def main(argv: list[str] | None = None) -> int:
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    cfg = config.Config.detect()
    if "--no-color" in argv:
        cfg.color = False

    if "--smoke" in argv:
        # Visible + slowed down so the automation is easy to watch.
        site = replace(AUTOMATION_EXERCISE, headless=False, slow_mo_ms=700)
        BrowserShop(cfg, site).smoke()
    else:
        BrowserShop(cfg).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
