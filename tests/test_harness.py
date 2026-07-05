"""Tests for the harness's policy/execution guarantees.

These run entirely in MOCK mode (no network) and assert that the harness — not
the planner — enforces the decision policy.
"""

import os
import tempfile

import pytest

from shop_harness import config, data, tools
from shop_harness.decision import DecisionEngine
from shop_harness.execution import ExecutionEngine, PermissionDenied
from shop_harness.harness import Harness
from shop_harness.memory import Memory
from shop_harness.observability import Tracer


@pytest.fixture
def harness(tmp_path, monkeypatch):
    # Isolate memory to a temp file and reset the flaky-tool latch per test.
    monkeypatch.setattr("shop_harness.memory.DEFAULT_STORE",
                        str(tmp_path / "mem.json"))
    tools._WALMART_FLAKE["tripped"] = False
    cfg = config.Config(user="tester", mode="mock")
    h = Harness(cfg)
    h.memory = Memory.load("tester", str(tmp_path / "mem.json"))
    return h


def _offer(oid):
    return data.find_offer(oid)


# --- Decision engine ---------------------------------------------------------
def test_auto_buy_under_limit(harness):
    res = harness.propose_purchase(_offer("amz_usbc"))  # $9.99
    assert "Auto-bought" in res.message
    assert harness.pending_approval is None
    assert len(harness.memory.purchase_history()) == 1


def test_expensive_requires_approval(harness):
    res = harness.propose_purchase(_offer("amz_mba_m4"))  # $1049
    assert res.pending_approval is not None
    assert harness.memory.purchase_history() == []
    msg = harness.resolve(approved=True)
    assert "Ordered" in msg
    assert len(harness.memory.purchase_history()) == 1


def test_decline_approval_buys_nothing(harness):
    harness.propose_purchase(_offer("amz_mba_m4"))
    msg = harness.resolve(approved=False)
    assert "cancelled" in msg.lower()
    assert harness.memory.purchase_history() == []


def test_unknown_seller_blocked(harness):
    res = harness.propose_purchase(_offer("xyz_mba_m4"))  # MarketplaceXYZ
    assert "can't complete" in res.message
    assert harness.memory.purchase_history() == []


def test_over_budget_blocked(harness):
    harness.memory.set_budget(100.0)
    res = harness.propose_purchase(_offer("amz_mba_m4"))  # $1049 > $100
    assert "can't complete" in res.message


def test_low_rating_downgrades_to_ask(harness):
    # $24.99 is under the $50 auto-buy limit, but 3.4★ < 4.0 min -> must ask.
    res = harness.propose_purchase(_offer("amz_buds"))
    assert res.pending_approval is not None


# --- Execution engine --------------------------------------------------------
def test_transient_failure_is_retried(harness):
    res = harness.execute_tool("search_walmart", {"product": "MacBook Air M4"})
    assert res.ok and res.attempts == 2  # failed once, then succeeded


def test_results_are_cached(harness):
    a = harness.execute_tool("search_amazon", {"product": "MacBook Air M4"})
    b = harness.execute_tool("search_amazon", {"product": "MacBook Air M4"})
    assert a.ok and b.ok and b.cached


def test_input_validation_rejects_bad_args():
    reg = tools.build_registry()
    engine = ExecutionEngine(reg, Tracer())
    res = engine.execute("search_amazon", {"wrong": 123})
    assert not res.ok and "missing required" in res.error


def test_buy_requires_purchase_permission():
    reg = tools.build_registry()
    engine = ExecutionEngine(reg, Tracer())
    with pytest.raises(PermissionDenied):
        engine.execute("buy_product", {"offer_id": "amz_usbc"})  # no perm


# --- End-to-end via the planner ---------------------------------------------
def test_search_then_reference_purchase(harness):
    harness.process("find the cheapest MacBook Air M4 and show the top 3")
    assert harness.memory.last_offers[0].seller == "Amazon"
    res = harness.process("buy the first one")
    assert res.pending_approval is not None


# --- Indian retailers + currency --------------------------------------------
def test_inr_cheap_item_auto_buys(harness):
    # Flipkart USB-C cable is ₹799 ≈ $9.59, under the $50 auto-buy limit.
    res = harness.propose_purchase(_offer("flp_usbc"))
    assert "Auto-bought" in res.message
    assert "₹" in res.message                    # shown in native currency
    assert harness.pending_approval is None


def test_inr_spend_recorded_in_usd(harness):
    harness.propose_purchase(_offer("flp_usbc"))  # ₹799
    # Budget must move by the USD-normalized amount, not the raw ₹ number.
    assert harness.memory.spent == pytest.approx(799 * 0.012, abs=0.01)


def test_inr_expensive_requires_approval(harness):
    # Flipkart MacBook is ₹99,900 ≈ $1,199 — above the auto-buy limit.
    res = harness.propose_purchase(_offer("flp_mba_m4"))
    assert res.pending_approval is not None


def test_cross_currency_compare_orders_by_usd(harness):
    offers = [_offer("amz_usbc").as_dict(),   # $9.99
              _offer("flp_usbc").as_dict()]   # ₹799 ≈ $9.59 (cheaper)
    res = harness.execute_tool("compare_prices", {"offers": offers})
    assert res.value[0]["seller"] == "Flipkart"


def test_myntra_has_no_electronics(harness):
    res = harness.execute_tool("search_myntra", {"product": "MacBook Air M4"})
    assert res.ok and res.value == []


def test_fashion_search_compares_flipkart_and_myntra(harness):
    harness.process("find Nike Revolution 7 running shoes")
    sellers = {o.seller for o in harness.memory.last_offers}
    assert {"Flipkart", "Myntra"} <= sellers


# --- Generic scraper (compliance guardrails) --------------------------------
def test_scraper_refuses_unless_permitted():
    from shop_harness.integrations.scraper import GenericScraper, ScraperConfig
    from shop_harness.errors import ToolError
    cfg = ScraperConfig(
        name="SomeStore", search_url="https://x.example/s?q={query}",
        item_selector=".c", title_selector=".t", price_selector=".p",
        permitted=False)
    # Must refuse *before* any network access when not authorized.
    with pytest.raises(ToolError):
        GenericScraper(cfg).search("shoes")


def test_scraper_config_from_dict_ignores_unknown_keys():
    from shop_harness.integrations.scraper import ScraperConfig
    cfg = ScraperConfig.from_dict({
        "name": "S", "search_url": "u{query}", "item_selector": "a",
        "title_selector": "b", "price_selector": "c", "bogus": 1})
    assert cfg.name == "S" and cfg.permitted is False


def test_scraper_price_parsing():
    from shop_harness.integrations.scraper import _parse_price
    assert _parse_price("₹3,299.00") == 3299.0
    assert _parse_price("Rs. 1,49,900") == 149900.0
    assert _parse_price("no price here") is None


# --- Browser adapter (user-in-the-loop) -------------------------------------
def test_browser_config_shipped_target():
    from shop_harness.integrations.browser import AUTOMATION_EXERCISE
    assert AUTOMATION_EXERCISE.name == "AutomationExercise"
    assert AUTOMATION_EXERCISE.permitted is True
    assert "automationexercise.com" in AUTOMATION_EXERCISE.base_url


def test_browser_price_parsing():
    from shop_harness.integrations.browser import _parse_price
    assert _parse_price("Rs. 500") == 500.0
    assert _parse_price("₹1,299") == 1299.0


def test_browser_refuses_when_not_permitted():
    from dataclasses import replace
    from shop_harness.errors import ToolError
    from shop_harness.integrations.browser import AUTOMATION_EXERCISE, BrowserSession
    cfg = replace(AUTOMATION_EXERCISE, permitted=False)
    s = BrowserSession(cfg, prompt=lambda m: None, confirm=lambda m: False)
    with pytest.raises(ToolError):
        s.start()  # gate refuses before any browser launch


def test_browser_search_registers_as_tool(tmp_path, monkeypatch):
    import json
    cfgfile = tmp_path / "browsers.json"
    cfgfile.write_text(json.dumps({"sites": [
        {"name": "AutomationExercise", "base_url": "https://automationexercise.com",
         "products_url": "https://automationexercise.com/products",
         "search_input": "#search_product", "search_button": "#submit_search",
         "card_selector": ".c", "title_selector": ".t", "price_selector": ".p",
         "permitted": True},
        {"name": "Amazon", "base_url": "https://www.amazon.com",
         "products_url": "https://www.amazon.com/s", "search_input": "#x",
         "search_button": "#y", "card_selector": ".c", "title_selector": ".t",
         "price_selector": ".p", "permitted": False},
    ]}))
    monkeypatch.setenv("SHOP_HARNESS_BROWSERS", str(cfgfile))
    reg = tools.build_registry()
    names = [t.name for t in reg.all()]
    # A browser-backed AE tool is registered; the API-backed search_amazon is
    # not shadowed — the browser one is suffixed instead.
    assert "search_automationexercise" in names
    assert "search_amazon" in names and "search_amazon_browser" in names


def test_langchain_mode_selects_langchain_brain(tmp_path, monkeypatch):
    monkeypatch.setattr("shop_harness.memory.DEFAULT_STORE",
                        str(tmp_path / "mem.json"))
    from shop_harness.brains import LangChainBrain
    cfg = config.Config(user="t", mode="langchain")
    h = Harness(cfg)
    assert isinstance(h.brain, LangChainBrain)


def test_langchain_usage_extraction():
    from shop_harness.brains import _usage_from_response

    class R1:
        llm_output = {"usage": {"input_tokens": 10, "output_tokens": 5}}
    assert _usage_from_response(R1()) == (10, 5)

    class _Msg:
        usage_metadata = {"input_tokens": 7, "output_tokens": 3}

    class _Gen:
        message = _Msg()

    class R2:
        llm_output = None
        generations = [[_Gen()]]
    assert _usage_from_response(R2()) == (7, 3)

    class R3:
        llm_output = None
        generations = []
    assert _usage_from_response(R3()) == (0, 0)


def test_langchain_brain_clear_error_without_dep(tmp_path, monkeypatch):
    import importlib.util
    if importlib.util.find_spec("langchain_anthropic") is not None:
        pytest.skip("langchain installed; dependency-missing path not applicable")
    monkeypatch.setattr("shop_harness.memory.DEFAULT_STORE",
                        str(tmp_path / "mem.json"))
    from shop_harness.brains import LangChainBrain
    h = Harness(config.Config(user="t", mode="mock"))
    with pytest.raises(RuntimeError):
        LangChainBrain(config.Config(mode="langchain")).process(h, "find a cable")


def test_browser_backed_tool_refuses_when_not_permitted(monkeypatch):
    from shop_harness.errors import ToolError
    from shop_harness.integrations.browser import (AUTOMATION_EXERCISE,
                                                    BrowserSearchBackend)
    from dataclasses import replace
    backend = BrowserSearchBackend(replace(AUTOMATION_EXERCISE, permitted=False))
    with pytest.raises(ToolError):
        backend.search("shoes")  # refuses before launching a browser


def test_browser_seller_is_trusted_so_not_blocked(harness):
    # A browser-sourced AutomationExercise offer must pass the seller check
    # (Rs. 500 ≈ $6 -> would auto-buy in mock; browser flow still asks).
    from shop_harness.models import Offer
    offer = Offer(id="ae_1", title="Blue Top", seller="AutomationExercise",
                  price=500.0, currency="INR")
    decision = harness.decision.evaluate(offer, harness.memory)
    assert not decision.blocked
