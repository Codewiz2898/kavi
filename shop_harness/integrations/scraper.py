"""Generic, compliance-first HTML scraper adapter.

Lets you plug *any* site into the harness by describing it with CSS selectors,
without writing a new module. It is deliberately built to make responsible use
the default and the abusive path hard:

  * Opt-in per site: a config must set ``permitted=True``, i.e. the operator
    asserts they are authorized to scrape that source (their own site, a source
    that permits it, or one where they have written permission).
  * robots.txt is honored (``respect_robots=True``). Disallowed path -> refuse.
  * Requests are rate-limited per domain and sent with an honest, identifying
    User-Agent. There is NO proxy rotation, header spoofing, or CAPTCHA
    solving — this tool does not defeat bot protection.

Sites whose Terms of Use forbid automated access (e.g. Myntra) should NOT be
enabled here; use their affiliate feed / official API instead. See README.

Optional deps:  pip install "shop-harness[scrape]"   (requests + beautifulsoup4)
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote_plus, urljoin, urlparse
from urllib.robotparser import RobotFileParser

from ..errors import ToolError, TransientError
from ..models import Offer

_RETRYABLE = {429, 500, 502, 503, 504}
_DEFAULT_UA = "shop-harness-bot/0.1 (+set a real contact URL)"

# Per-domain timestamp of the last request, for polite rate limiting.
_last_request: dict[str, float] = {}


@dataclass
class ScraperConfig:
    name: str                       # seller/store name shown on offers
    search_url: str                 # template containing '{query}'
    item_selector: str              # CSS selecting each product card
    title_selector: str             # CSS (within a card) for the title
    price_selector: str             # CSS (within a card) for the price
    currency: str = "INR"
    permitted: bool = False         # operator asserts they may scrape this site
    respect_robots: bool = True
    min_interval_s: float = 2.0     # minimum gap between requests to a domain
    user_agent: str = _DEFAULT_UA
    rating_selector: str | None = None
    link_selector: str | None = None  # CSS for the product <a href> (for ids)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ScraperConfig":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in d.items() if k in known})


def load_configs(path: str) -> list[ScraperConfig]:
    """Load scraper site configs from a JSON file: {"stores": [ {...}, ... ]}."""
    import json
    import os
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return []
    return [ScraperConfig.from_dict(s) for s in raw.get("stores", [])]


class GenericScraper:
    def __init__(self, config: ScraperConfig) -> None:
        self.config = config

    def search(self, product: str) -> list[dict[str, Any]]:
        cfg = self.config

        # 1. Hard opt-in gate — refuse unless the operator declared authorization.
        if not cfg.permitted:
            raise ToolError(
                f"scraping '{cfg.name}' is disabled. Set permitted=true only for "
                "sources you are authorized to scrape (your own site, a "
                "ToS/robots-permitted source, or written permission). For sites "
                "like Myntra, use their affiliate feed / official API instead.")

        requests = _requests()
        bs4 = _bs4()
        url = cfg.search_url.format(query=quote_plus(product))

        # 2. Honor robots.txt.
        if cfg.respect_robots and not _robots_allows(url, cfg.user_agent):
            raise ToolError(
                f"robots.txt for {cfg.name} disallows this path — not scraping.")

        # 3. Polite, identifiable, rate-limited fetch.
        self._rate_limit(url)
        try:
            resp = requests.get(url, headers={"User-Agent": cfg.user_agent},
                                timeout=15)
        except requests.exceptions.RequestException as exc:
            raise TransientError(f"{cfg.name} request failed: {exc}") from exc

        if resp.status_code in _RETRYABLE:
            raise TransientError(f"{cfg.name} unavailable ({resp.status_code})")
        if resp.status_code >= 400:
            raise ToolError(f"{cfg.name} returned {resp.status_code}")

        # 4. Parse via the configured selectors.
        soup = bs4.BeautifulSoup(resp.text, "html.parser")
        offers = []
        for i, card in enumerate(soup.select(cfg.item_selector)[:20]):
            offer = self._map(card, i, url)
            if offer is not None:
                offers.append(offer)
        return offers

    def _map(self, card, index: int, page_url: str) -> dict[str, Any] | None:
        cfg = self.config
        title_el = card.select_one(cfg.title_selector)
        price_el = card.select_one(cfg.price_selector)
        if not title_el or not price_el:
            return None
        price = _parse_price(price_el.get_text(" ", strip=True))
        if price is None:
            return None

        rating = 0.0
        if cfg.rating_selector:
            rel = card.select_one(cfg.rating_selector)
            rating = _parse_price(rel.get_text(strip=True)) if rel else 0.0
            rating = float(rating or 0.0)

        oid = f"scrape_{_slug(cfg.name)}_{index}"
        if cfg.link_selector:
            link = card.select_one(cfg.link_selector)
            href = link.get("href") if link else None
            if href:
                oid = "scrape_" + _slug(cfg.name) + "_" + _slug(
                    urlparse(urljoin(page_url, href)).path)[-40:]

        return Offer(
            id=oid,
            title=title_el.get_text(" ", strip=True),
            seller=cfg.name,
            price=float(price),
            currency=cfg.currency,
            rating=rating,
            review_count=0,
            shipping="unknown",
            delivery_days=7,
        ).as_dict()

    def _rate_limit(self, url: str) -> None:
        domain = urlparse(url).netloc
        now = time.monotonic()
        last = _last_request.get(domain)
        if last is not None:
            wait = self.config.min_interval_s - (now - last)
            if wait > 0:
                time.sleep(wait)
        _last_request[domain] = time.monotonic()


# --- Helpers -----------------------------------------------------------------
def _parse_price(text: str) -> float | None:
    m = re.search(r"[\d,]+(?:\.\d+)?", (text or "").replace("\xa0", " "))
    return float(m.group(0).replace(",", "")) if m else None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def _robots_allows(url: str, user_agent: str) -> bool:
    parts = urlparse(url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    rp = RobotFileParser()
    rp.set_url(robots_url)
    try:
        rp.read()  # 404 -> allow all; 401/403 -> disallow all
    except Exception:
        return False  # fail closed: if we can't verify, we don't scrape
    return rp.can_fetch(user_agent, url)


def _requests():
    try:
        import requests
        return requests
    except ImportError as exc:
        raise ToolError(
            "requests not installed; run `pip install \"shop-harness[scrape]\"`"
        ) from exc


def _bs4():
    try:
        import bs4
        return bs4
    except ImportError as exc:
        raise ToolError(
            "beautifulsoup4 not installed; run "
            "`pip install \"shop-harness[scrape]\"`") from exc
