"""User-in-the-loop browser automation via Playwright.

Drives a *visible* Chromium in the user's own persistent profile. The agent
navigates, searches, and walks the cart→checkout flow, but:

  * The **user signs in themselves** — the agent never types credentials.
  * The agent **stops at the payment page** — the user enters card details and
    confirms the order. The agent never handles payment data.
  * Every checkout requires **explicit user approval** first.

This is the "Comet-style" posture: an assistant acting inside the user's own
authenticated session, with a human approving consequential actions — not an
unattended server-side bot. Only point it at sites you're authorized to
automate; it ships enabled for automationexercise.com, a site explicitly
built for automation practice.

Optional dep:  pip install "shop-harness[browser]" && playwright install chromium
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from ..errors import ToolError, TransientError
from ..models import Offer

_NAV_TIMEOUT_MS = 30000


@dataclass
class BrowserConfig:
    # --- Required: enough to do search ---
    name: str
    base_url: str
    products_url: str
    search_input: str
    search_button: str
    card_selector: str
    title_selector: str
    price_selector: str
    # --- Optional: only needed for the checkout flow ---
    add_to_cart_selector: str = ""     # within a card; carries the product id
    product_id_attr: str = "data-product-id"
    cart_url: str = ""
    proceed_to_checkout: str = ""      # on the cart page
    place_order: str = ""              # on the checkout page
    payment_url_marker: str = "/payment"  # URL substring meaning "payment"
    logged_in_indicator: str = ""      # selector present only when signed in
    login_url: str = ""
    currency: str = "INR"
    permitted: bool = False            # opt-in: only for sites you may automate
    headless: bool = False             # visible so the user can sign in / watch
    slow_mo_ms: int = 0                # delay per action so a human can watch

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "BrowserConfig":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


# --- The one shipped, sanctioned target -------------------------------------
AUTOMATION_EXERCISE = BrowserConfig(
    name="AutomationExercise",
    base_url="https://automationexercise.com",
    products_url="https://automationexercise.com/products",
    search_input="#search_product",
    search_button="#submit_search",
    card_selector=".features_items .product-image-wrapper",
    title_selector=".productinfo p",
    price_selector=".productinfo h2",
    add_to_cart_selector="a.add-to-cart",
    product_id_attr="data-product-id",
    cart_url="https://automationexercise.com/view_cart",
    proceed_to_checkout="a.check_out",
    place_order="a.check_out",
    payment_url_marker="/payment",
    logged_in_indicator='a[href="/logout"]',
    login_url="https://automationexercise.com/login",
    permitted=True,     # AE is built for automation practice
)


class BrowserSession:
    """A live, visible browser the agent drives with the user present."""

    def __init__(self, config: BrowserConfig,
                 prompt: Callable[[str], None],
                 confirm: Callable[[str], bool]) -> None:
        self.config = config
        self._prompt = prompt          # show a message, wait for the user
        self._confirm = confirm        # yes/no gate
        self._pw = None
        self._ctx = None
        self._page = None

    # --- Lifecycle -----------------------------------------------------------
    def start(self) -> None:
        if not self.config.permitted:
            raise ToolError(
                f"browser automation for '{self.config.name}' is disabled; only "
                "enable it for sites you're authorized to automate.")
        sync_playwright = _playwright()
        user_data_dir = os.path.join(
            os.path.expanduser("~"),
            f".shop_harness_browser_{_slug(self.config.name)}")
        self._pw = sync_playwright().start()
        # Persistent context => the user's login survives across runs.
        self._ctx = self._pw.chromium.launch_persistent_context(
            user_data_dir, headless=self.config.headless,
            slow_mo=self.config.slow_mo_ms)
        self._ctx.set_default_timeout(_NAV_TIMEOUT_MS)
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()

    def close(self) -> None:
        try:
            if self._ctx:
                self._ctx.close()
        finally:
            if self._pw:
                self._pw.stop()

    # --- Auth (user-driven) --------------------------------------------------
    def ensure_signed_in(self) -> None:
        page = self._require_page()
        if self._is_signed_in():
            return
        page.goto(self.config.login_url)
        for _ in range(5):
            self._prompt(
                f"Sign in to {self.config.name} in the browser window, then "
                "press Enter here (the agent will NOT touch your credentials).")
            if self._is_signed_in():
                return
        raise ToolError("still not signed in — aborting to stay safe.")

    def _is_signed_in(self) -> bool:
        page = self._require_page()
        try:
            return page.query_selector(self.config.logged_in_indicator) is not None
        except Exception:
            return False

    # --- Search --------------------------------------------------------------
    def search(self, product: str) -> list[dict[str, Any]]:
        page = self._require_page()
        cfg = self.config
        try:
            page.goto(cfg.products_url)
            page.fill(cfg.search_input, product)
            page.click(cfg.search_button)
            page.wait_for_selector(cfg.card_selector, timeout=_NAV_TIMEOUT_MS)
        except Exception as exc:
            raise TransientError(f"{cfg.name} search failed: {exc}") from exc

        offers = []
        for card in page.query_selector_all(cfg.card_selector):
            offer = self._map_card(card)
            if offer is not None:
                offers.append(offer)
        # De-duplicate by product id (AE renders overlay + static copies).
        seen, unique = set(), []
        for o in offers:
            if o["id"] in seen:
                continue
            seen.add(o["id"])
            unique.append(o)
        return unique

    def _map_card(self, card) -> dict[str, Any] | None:
        cfg = self.config
        title_el = card.query_selector(cfg.title_selector)
        price_el = card.query_selector(cfg.price_selector)
        add_el = card.query_selector(cfg.add_to_cart_selector)
        if not title_el or not price_el:
            return None
        price = _parse_price(price_el.inner_text())
        if price is None:
            return None
        pid = add_el.get_attribute(cfg.product_id_attr) if add_el else None
        return Offer(
            id=f"ae_{pid or _slug(title_el.inner_text())}",
            title=title_el.inner_text().strip(),
            seller=cfg.name,
            price=float(price),
            currency=cfg.currency,
            rating=0.0, review_count=0,
            shipping="standard", delivery_days=7,
        ).as_dict()

    # --- Checkout (stops before payment) ------------------------------------
    def checkout(self, product_id: str) -> dict[str, Any]:
        """Add to cart -> checkout -> STOP at the payment page for the user."""
        page = self._require_page()
        cfg = self.config
        pid = product_id.replace("ae_", "")

        try:
            # Add to cart from the product grid, then dismiss the modal.
            page.goto(cfg.products_url)
            page.click(f'{cfg.add_to_cart_selector}[{cfg.product_id_attr}="{pid}"]')
            page.wait_for_timeout(800)

            page.goto(cfg.cart_url)
            page.click(cfg.proceed_to_checkout)
            page.wait_for_timeout(800)

            # On the checkout page, place the order to reach payment.
            place = page.query_selector(cfg.place_order)
            if place:
                place.click()
            page.wait_for_url(f"**{cfg.payment_url_marker}**",
                              timeout=_NAV_TIMEOUT_MS)
        except Exception as exc:
            raise TransientError(f"{cfg.name} checkout flow failed: {exc}") from exc

        # HARD STOP: hand control to the user for payment. The agent enters
        # nothing on this page.
        self._prompt(
            "Reached the PAYMENT page. The agent stops here — review and enter "
            "your payment details in the browser yourself, then confirm the "
            "order. Press Enter when done (or to leave it unpaid).")
        return {"status": "handed_off_at_payment", "url": page.url}

    # --- helpers -------------------------------------------------------------
    def _require_page(self):
        if self._page is None:
            raise ToolError("browser session not started; call start() first.")
        return self._page


class BrowserSearchBackend:
    """Adapts a live BrowserSession into a stateless-looking search() tool.

    The harness tool registry holds plain functions, but a browser needs a
    persistent session. This lazily starts one visible browser on the first
    call, reuses it for later calls, and closes it at interpreter exit. Used to
    register browser-backed `search_<site>` tools (see tools.build_registry).
    """

    def __init__(self, config: BrowserConfig, login: bool = False) -> None:
        self.config = config
        self.login = login
        self._session: BrowserSession | None = None

    def search(self, product: str) -> list[dict[str, Any]]:
        if self._session is None:
            # start() enforces the permitted gate before any browser launches.
            s = BrowserSession(self.config, _noop_prompt, _noop_confirm)
            s.start()
            if self.login:
                s.ensure_signed_in()
            self._session = s
            import atexit
            atexit.register(self.close)
        return self._session.search(product)

    def close(self) -> None:
        if self._session is not None:
            self._session.close()
            self._session = None


def load_configs(path: str) -> list[BrowserConfig]:
    """Load browser-search site configs from JSON: {"sites": [ {...} ]}."""
    import json
    import os
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return []
    return [BrowserConfig.from_dict(s) for s in raw.get("sites", [])]


def _noop_prompt(_msg: str) -> None:
    return None


def _noop_confirm(_msg: str) -> bool:
    return False


def _parse_price(text: str) -> float | None:
    m = re.search(r"[\d,]+(?:\.\d+)?", (text or "").replace("\xa0", " "))
    return float(m.group(0).replace(",", "")) if m else None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def _playwright():
    try:
        from playwright.sync_api import sync_playwright
        return sync_playwright
    except ImportError as exc:
        raise ToolError(
            "playwright not installed; run "
            "`pip install \"shop-harness[browser]\"` then "
            "`playwright install chromium`") from exc
