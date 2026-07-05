"""Tool registry + the shopping tools the LLM is allowed to call.

The LLM never touches an API directly — it only *chooses* a tool and arguments.
Each Tool declares a JSON-schema-ish signature so the execution engine can
validate inputs before running anything (steps 2 & 4).

Tools here operate on the seeded mock catalog (data.py). Swapping in real
retailer APIs means reimplementing the tool bodies; nothing else changes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from . import config, data, money
from .errors import ToolError, TransientError  # noqa: F401  (re-exported)
from .integrations.amazon import search_amazon as _amazon_live
from .integrations.flipkart import search_flipkart as _flipkart_live
from .integrations.myntra import search_myntra as _myntra_live
from .models import Offer


@dataclass
class Tool:
    name: str
    description: str
    params: dict[str, dict[str, Any]]   # name -> {type, required, description}
    func: Callable[..., Any]
    # If set, the caller must hold this permission for the engine to run it.
    requires_permission: str | None = None
    # Read-only & idempotent tools are safe to cache within a session.
    cacheable: bool = False

    def validate(self, args: dict[str, Any]) -> None:
        for pname, spec in self.params.items():
            if spec.get("required") and pname not in args:
                raise ToolError(f"{self.name}: missing required arg '{pname}'")
        for pname, value in args.items():
            if pname not in self.params:
                raise ToolError(f"{self.name}: unexpected arg '{pname}'")
            expected = self.params[pname]["type"]
            if not _type_ok(value, expected):
                raise ToolError(
                    f"{self.name}: arg '{pname}' should be {expected}, "
                    f"got {type(value).__name__}")

    def anthropic_schema(self) -> dict[str, Any]:
        """Render this tool as an Anthropic tool-use definition (live mode)."""
        props, required = {}, []
        json_type = {"str": "string", "int": "integer", "float": "number",
                     "bool": "boolean", "list": "array"}
        for pname, spec in self.params.items():
            props[pname] = {"type": json_type.get(spec["type"], "string"),
                            "description": spec.get("description", "")}
            if spec.get("required"):
                required.append(pname)
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": {"type": "object", "properties": props,
                             "required": required},
        }


def _type_ok(value: Any, expected: str) -> bool:
    return {
        "str": isinstance(value, str),
        "int": isinstance(value, int) and not isinstance(value, bool),
        "float": isinstance(value, (int, float)) and not isinstance(value, bool),
        "bool": isinstance(value, bool),
        "list": isinstance(value, list),
    }.get(expected, True)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool:
        if name not in self._tools:
            raise ToolError(f"unknown tool '{name}'")
        return self._tools[name]

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def all(self) -> list[Tool]:
        return list(self._tools.values())


# --- Simulated flakiness -----------------------------------------------------
# search_walmart fails once per process, then succeeds, so the retry path in the
# execution engine is exercised in a fully deterministic way.
_WALMART_FLAKE = {"tripped": False}


def _seller_search(seller: str):
    def _fn(product: str) -> list[dict[str, Any]]:
        if seller == "Walmart" and not _WALMART_FLAKE["tripped"]:
            _WALMART_FLAKE["tripped"] = True
            raise TransientError("Walmart API timed out")
        return [o.as_dict() for o in data.offers_for_seller(product, seller)]
    return _fn


def _search_product(query: str) -> list[dict[str, Any]]:
    return [o.as_dict() for o in data.all_offers(query)]


def _lookup_product(url: str) -> dict[str, Any]:
    # A real tool would fetch + parse the page. Here we map a fake URL to a title.
    slug = url.rstrip("/").split("/")[-1].replace("-", " ")
    offers = data.all_offers(slug)
    if not offers:
        raise ToolError(f"could not resolve product from url: {url}")
    return {"title": offers[0].title, "category": offers[0].category}


def _search_reviews(product: str) -> dict[str, Any]:
    rev = data.review_for_title(product)
    if not rev:
        return {"found": False, "product": product}
    return {"found": True, "rating": rev.rating, "count": rev.count,
            "summary": rev.summary, "pros": rev.pros, "cons": rev.cons}


def _check_inventory(offer_id: str) -> dict[str, Any]:
    for o in data.all_offers(""):
        pass
    # Look across the whole catalog for the id.
    for o in data._OFFERS:  # noqa: SLF001 - internal demo catalog
        if o.id == offer_id:
            return {"offer_id": offer_id, "in_stock": o.in_stock,
                    "delivery_days": o.delivery_days}
    raise ToolError(f"no such offer: {offer_id}")


def _compare_prices(offers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Sort by a normalized (USD) value so mixed-currency offers rank correctly.
    return sorted(offers, key=lambda o: money.to_usd(
        o.get("price", float("inf")), o.get("currency", "USD")))


def _buy_product(offer_id: str) -> dict[str, Any]:
    for o in data._OFFERS:  # noqa: SLF001
        if o.id == offer_id:
            return {"ordered": True, "offer_id": offer_id,
                    "seller": o.seller, "price": o.price,
                    "delivery_days": o.delivery_days}
    raise ToolError(f"cannot buy unknown offer: {offer_id}")


def build_registry() -> ToolRegistry:
    reg = ToolRegistry()
    q = {"type": "str", "required": True, "description": "search query / product name"}

    reg.register(Tool("search_product", "Search all sources for a product.",
                      {"query": q}, _search_product, cacheable=True))
    reg.register(Tool("lookup_product", "Resolve product details from a URL.",
                      {"url": {"type": "str", "required": True,
                               "description": "product page URL"}},
                      _lookup_product, cacheable=True))
    # Retailer search tools. Each uses a real API when credentials are present,
    # else mock data — only the tool *body* differs; schema, caching and retries
    # are identical (that's the whole point of the tool boundary).
    def _retailer(name: str, seller: str, live_fn, live: bool):
        desc = (f"Search {seller} (live API)." if live
                else f"Search {seller} (mock).")
        fn = live_fn if live else _seller_search(seller)
        reg.register(Tool(name, desc, {"product": q}, fn, cacheable=True))

    _retailer("search_amazon", "Amazon", _amazon_live,
              config.amazon_paapi_available())
    _retailer("search_flipkart", "Flipkart", _flipkart_live,
              config.flipkart_affiliate_available())
    _retailer("search_myntra", "Myntra", _myntra_live,
              config.myntra_api_available())
    # Best Buy and Walmart stay mocked in this reference build.
    for seller, tname in [("Best Buy", "search_best_buy"),
                          ("Walmart", "search_walmart")]:
        reg.register(Tool(tname, f"Search {seller} for a product.",
                          {"product": q}, _seller_search(seller), cacheable=True))
    reg.register(Tool("search_reviews", "Fetch aggregated reviews for a product.",
                      {"product": q}, _search_reviews, cacheable=True))
    reg.register(Tool("check_inventory", "Check stock/delivery for an offer id.",
                      {"offer_id": {"type": "str", "required": True,
                                    "description": "offer id"}},
                      _check_inventory, cacheable=True))
    reg.register(Tool("compare_prices", "Sort a list of offers by price ascending.",
                      {"offers": {"type": "list", "required": True,
                                  "description": "list of offer objects"}},
                      _compare_prices))
    reg.register(Tool("buy_product",
                      "Place an order for an offer. Guarded by the decision engine.",
                      {"offer_id": {"type": "str", "required": True,
                                    "description": "offer id to purchase"}},
                      _buy_product, requires_permission="purchase"))

    _register_scrapers(reg, q)
    _register_browser_search(reg, q)
    return reg


def _register_browser_search(reg: "ToolRegistry", q: dict[str, Any]) -> None:
    """Register a browser-backed search_<site> tool for each configured site.

    Configs come from SHOP_HARNESS_BROWSERS (a JSON path) or a local
    browsers.json. Each tool drives a real, visible browser (user-in-the-loop)
    and refuses to run unless its config sets permitted=true — enable only for
    sites you are authorized to automate. For Amazon, prefer the sanctioned
    PA-API tool; browser-scraping Amazon violates its Terms of Use."""
    import os

    from .integrations.browser import BrowserSearchBackend, load_configs

    path = os.environ.get("SHOP_HARNESS_BROWSERS", "browsers.json")
    for cfg in load_configs(path):
        name = "search_" + _slugify(cfg.name)
        if name in reg:  # don't shadow an API-backed tool (e.g. search_amazon)
            name += "_browser"
        gate = "" if cfg.permitted else " [disabled: permitted=false]"
        backend = BrowserSearchBackend(cfg, login=False)
        reg.register(Tool(
            name, f"Search {cfg.name} via browser automation{gate}.",
            {"product": q}, backend.search, cacheable=True))


def _register_scrapers(reg: "ToolRegistry", q: dict[str, Any]) -> None:
    """Register a search_<store> tool for each configured, compliance-gated
    generic scraper. Configs come from SHOP_HARNESS_SCRAPERS (a JSON path) or
    a local scrapers.json. Each scraper still refuses to run unless its config
    sets permitted=true and robots.txt allows the path (see scraper.py)."""
    import os

    from .integrations.scraper import GenericScraper, load_configs

    path = os.environ.get("SHOP_HARNESS_SCRAPERS", "scrapers.json")
    for cfg in load_configs(path):
        name = "search_" + _slugify(cfg.name)
        gate = "" if cfg.permitted else " [disabled: permitted=false]"
        reg.register(Tool(
            name, f"Scrape {cfg.name} for a product (generic scraper){gate}.",
            {"product": q}, GenericScraper(cfg).search, cacheable=True))


def _slugify(text: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
