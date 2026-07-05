# shop-harness

An **AI agent harness** for a shopping assistant — an "operating system" for an
agent. The LLM *reasons and chooses tools*; deterministic code *executes,
enforces policy, and remembers*. The harness's guarantees hold no matter which
planner ("brain") is driving.

This is a runnable, offline reference implementation of the architecture:

```
        User
          │
   Chat Interface (cli.py)
          │
   Conversation Manager ──────── Memory Store (memory.py)
          │
   Planner / brain (brains.py)   ← MockBrain (offline) | ClaudeBrain (live)
          │
   Execution Engine (execution.py)  ← validate · permissions · retry · cache · trace
          │
   Tools (tools.py)  →  mock Retail/Search/Review APIs (data.py)
          │
   Decision Engine (decision.py)  ← business rules, outside the LLM
          │
   Ask User  /  Purchase
```

## Quick start

```bash
cd shop-harness
python -m shop_harness            # interactive REPL (offline MOCK planner)
python -m shop_harness --demo     # scripted end-to-end walkthrough
```

Optional install so it's on your PATH anywhere:

```bash
pip install -e .
shop-harness
```

### Real Claude planner (LIVE mode)

The reasoning layer can be a real model. Retailer APIs and payments stay mocked
either way — it's a safe demo.

```bash
pip install -e ".[live]"
export ANTHROPIC_API_KEY=...       # LIVE is auto-selected when a key is present
python -m shop_harness             # or toggle at runtime with /live and /mock
```

### LangChain planner (alternative brain)

The planner is pluggable: `MockBrain` (offline) → `ClaudeBrain` (Anthropic SDK)
→ **`LangChainBrain`** (LangChain tool-calling agent). LangChain owns only the
reasoning/tool loop; our tools are wrapped so every call still goes through
`harness.execute_tool` — validation, retry, cache, permissions and the purchase
**decision-gate are unchanged**. The framework never touches the policy engine.

```bash
pip install -e ".[langchain]"      # prefer Python 3.11–3.13 for prebuilt wheels
export ANTHROPIC_API_KEY=...
python -m shop_harness --langchain # or toggle at runtime with /langchain
```

Design point: "use LangChain" means swap the *brain*, not the harness. The
deterministic safeguards live outside the LLM regardless of framework — that's
the whole thesis.

**Observability still works.** Because the wrapped tools dispatch through
`harness.execute_tool`, every tool call lands in the same Tracer, so `/trace`
works in LangChain mode too. LLM-side metrics (token usage, cost, per-call
latency) that `AgentExecutor` hides are captured by a callback handler
(`_tracer_callback`) fed into the same Tracer — not by exposing the tracer as a
tool.

## What the CLI shows (mapped to the architecture)

| In the transcript          | Layer                    | Module            |
|----------------------------|--------------------------|-------------------|
| `PLAN` box                 | Planner                  | `brains.py`       |
| `> tool …  ok/FAIL/retry`  | Execution engine         | `execution.py`    |
| `policy …`                 | Decision rules           | `decision.py`     |
| `SAFEGUARD …`              | Safeguards (approval, spend limit, unknown seller) | `harness.py` + `decision.py` |
| `/memory`                  | Memory store             | `memory.py`       |
| `/trace`                   | Observability            | `observability.py`|

### Commands

```
/memory     preferences, budget, purchase history
/trace      last turn's tool calls, latency, cost, policy events
/policy     the decision rules in effect
/tools      registered tools and their input schemas
/budget N   set the spending budget
/prefer X   add a preferred brand
/mock|/live switch planner between offline and Claude
/reset      clear conversation (persistent memory kept)
/quit
```

## Real Amazon search (PA-API 5.0)

`search_amazon` uses Amazon's official Product Advertising API when credentials
are present, and mock data otherwise — same tool schema, caching and retries
either way (only the tool *body* changes). See
[integrations/amazon.py](shop-harness/shop_harness/integrations/amazon.py).

```bash
pip install -e ".[amazon]"
export AMZ_ACCESS_KEY=...      # Associate account with qualifying sales
export AMZ_SECRET_KEY=...
export AMZ_PARTNER_TAG=yourtag-20
# optional: AMZ_HOST / AMZ_REGION for non-US marketplaces
python -m shop_harness         # search_amazon now hits PA-API SearchItems
```

The integration maps PA-API responses to `Offer` dicts and translates errors
into the harness's taxonomy: 429/5xx/timeouts → `TransientError` (retried with
backoff), 4xx/unusable data → `ToolError` (not retried), `NoResults` → `[]`.
Best Buy and Walmart remain mocked; add them as sibling modules under
`integrations/` the same way.

## Flipkart & Myntra (India) + multi-currency

Same pattern as Amazon — live API when configured, mock otherwise — but the
API reality differs, so read this:

| Retailer | Source | Enable with |
|----------|--------|-------------|
| **Flipkart** | Flipkart **Affiliate API** (`search.json`). Program is invite-only/restricted now. | `FLIPKART_AFFILIATE_ID`, `FLIPKART_AFFILIATE_TOKEN` + `pip install -e ".[flipkart]"` |
| **Myntra** | **No official API.** Generic JSON adapter — point it at an affiliate-network feed or your own service and edit `_map`. | `MYNTRA_API_URL` (+ optional `MYNTRA_API_KEY`) + `pip install -e ".[myntra]"` |

See [integrations/flipkart.py](shop-harness/shop_harness/integrations/flipkart.py)
and [integrations/myntra.py](shop-harness/shop_harness/integrations/myntra.py).

**Currency.** These retailers price in ₹ (INR) while the policy thresholds
(budget, auto-buy limit) are in $ (USD). [money.py](shop-harness/shop_harness/money.py)
handles this: prices are **shown natively** (`₹3,299.00 (~$39.59)`) but
**normalized to USD** for every comparison — `compare_prices` ranking, the
auto-buy/budget checks, and the spent-budget total. Swap the static
`_FX_TO_USD` stub for a live FX feed in production.

```
> find Nike Revolution 7 running shoes and compare
  1. ₹3,299.00  Flipkart  4.3★   ← best value (≈ $39.59, under $50 → auto-buy)
  2. ₹3,495.00  Myntra    4.4★
```

## Generic scraper (compliance-first)

For sites without an API, a config-driven scraper lets you add a retailer with
CSS selectors instead of code — see
[integrations/scraper.py](shop-harness/shop_harness/integrations/scraper.py).
Copy [scrapers.example.json](shop-harness/scrapers.example.json) to
`scrapers.json` (or point `SHOP_HARNESS_SCRAPERS` at it); each entry registers a
`search_<store>` tool.

It is built so responsible use is the default:

- **Opt-in per site** — a scraper refuses to run unless its config sets
  `permitted: true`, i.e. *you* assert you're authorized to scrape that source
  (your own site, a source that permits it, or written permission).
- **robots.txt honored** — a disallowed path is refused (fails closed if
  robots can't be verified).
- **Polite & honest** — per-domain rate limiting and an identifying
  User-Agent. **No** proxy rotation, header spoofing, or CAPTCHA solving; it
  does not attempt to defeat bot protection.

### ⚠️ Myntra (and similar) — do not scrape

Myntra's Terms of Use **prohibit automated scraping and bot-driven interaction**
without written permission, its robots.txt disallows listing/search paths, and
it runs anti-bot protection. Auto-login / add-to-cart / checkout on a user's
behalf is likewise restricted and can get the account flagged. So this repo does
**not** ship an enabled Myntra scraper.

Use a sanctioned source instead: affiliate networks that resell Flipkart/Myntra
catalog access (**Cuelinks, EarnKaro, INRDeals, Admitad, vCommission**) or a
direct partnership — feed those into the `MYNTRA_API_URL` adapter
([integrations/myntra.py](shop-harness/shop_harness/integrations/myntra.py)).
The same caution applies to browser-automation of any retailer you don't own or
have permission to automate.

## Browser automation (user-in-the-loop)

A visible-browser adapter that completes a **real checkout** the "AI browser"
way (Comet/Operator-style) — but safely: the agent drives navigation while
**you** own the session. See
[integrations/browser.py](shop-harness/shop_harness/integrations/browser.py)
and [browser_shop.py](shop-harness/shop_harness/browser_shop.py).

```bash
pip install -e ".[browser]"
playwright install chromium
python -m shop_harness.browser_shop        # target: automationexercise.com
```

Flow:

1. A Chromium window opens in your **persistent profile**.
2. **You sign in** — the agent never types or stores credentials.
3. `search <terms>` → the agent lists results.
4. `buy <n>` → the **decision engine screens it** (seller/budget/rating) and
   asks for your explicit approval.
5. On approval the agent drives cart → checkout and **stops at the payment
   page**.
6. **You** enter payment and confirm the order. The agent charges nothing.

Why this posture: the agent operates inside *your* authenticated session with a
human approving consequential actions and handling all credentials/payment —
much more defensible than an unattended server-side bot, and it reuses the same
policy/approval engine as the rest of the harness. It ships enabled only for
automationexercise.com (built for automation practice); point it elsewhere only
where you're authorized (`permitted` flag + your own target).

### Watch it: the smoke demo

```bash
python -m shop_harness.browser_shop --smoke   # visible window, search only, no login
```

### Browser search as a harness *tool* (so the planner can use it)

The planner can only use capabilities that are registered tools. To let it
search a site via the browser, add a `browsers.json` (copy
[browsers.example.json](shop-harness/browsers.example.json), or point
`SHOP_HARNESS_BROWSERS` at it). Each entry registers a browser-backed
`search_<site>` tool that appears in `/tools`:

```bash
SHOP_HARNESS_BROWSERS=browsers.json python -m shop_harness   # /tools shows search_automationexercise
```

Each tool drives a real visible browser and refuses unless its config sets
`permitted: true`. If a name collides with an API-backed tool (e.g.
`search_amazon`), the browser one is suffixed `search_amazon_browser` so it
never silently shadows the sanctioned API path.

> **Amazon:** browser-scraping Amazon violates its Terms of Use — Amazon has
> actively challenged agent-driven browsing of its store. So the shipped Amazon
> tool is the **PA-API** one; the example `Amazon` browser entry is
> `permitted: false` and only documents the mechanism. Use browser search for
> sites you're authorized to automate.

## The decision policy (enforced by the harness, not the model)

```
price <= auto-buy limit & trusted seller & rating ok  → auto-buy
price >  auto-buy limit                                → ask for approval
untrusted / unknown seller                            → never buy (blocked)
price > remaining budget                              → blocked (spend limit)
rating < your minimum                                 → warn, then ask
no verified payment method                            → blocked
```

Because gating lives in `harness.py`/`decision.py` — *outside* the planner —
these rules are predictable and auditable, and a purchase only ever happens
through the execution engine after a `purchase` permission is granted.

## Design notes

- **Tools never touch APIs directly.** The LLM picks a tool + args; the
  execution engine validates, enforces permissions, retries transient failures
  (`search_walmart` deterministically fails once to exercise this), caches
  idempotent reads, and records everything to the tracer.
- **Two interchangeable brains, one harness.** `MockBrain` is a deterministic
  state machine used for tests and offline demos; `ClaudeBrain` is a real
  Anthropic tool-calling loop. Both call `harness.execute_tool(...)` and route
  purchases through the same decision gate.
- **Memory** persists to `~/.shop_harness_memory.json` (fake payment/address are
  clearly redacted; a real system would use a secrets vault).
- **Swapping in real integrations** means reimplementing the tool bodies in
  `tools.py`/`data.py` behind the same interfaces — nothing else changes. This
  is the "multiple specialized agents behind one harness" evolution path from
  the spec.

## Tests

```bash
pip install pytest
python -m pytest tests -q
```

Covers auto-buy, approval, decline, unknown-seller block, spend-limit block,
low-rating downgrade, retry, caching, input validation, and permission
enforcement.
