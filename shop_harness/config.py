"""Configuration & mode selection.

The same harness runs with a real Claude planner (LIVE) or a deterministic
fallback planner (MOCK). LIVE is chosen automatically when an API key and the
anthropic SDK are both available; otherwise MOCK. Toggle at runtime with
/live and /mock.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

# Default planning model. See the claude-api reference for current model ids.
DEFAULT_MODEL = "claude-sonnet-5"

# Approximate USD per-token pricing for the default model, used only to
# estimate planner cost in the trace. Adjust to match current pricing.
PRICE_PER_MTOK_IN = 3.0
PRICE_PER_MTOK_OUT = 15.0


def amazon_paapi_available() -> bool:
    """True when Amazon PA-API credentials are configured in the environment."""
    return all(os.environ.get(k) for k in
               ("AMZ_ACCESS_KEY", "AMZ_SECRET_KEY", "AMZ_PARTNER_TAG"))


def flipkart_affiliate_available() -> bool:
    """True when Flipkart Affiliate API credentials are configured."""
    return all(os.environ.get(k) for k in
               ("FLIPKART_AFFILIATE_ID", "FLIPKART_AFFILIATE_TOKEN"))


def myntra_api_available() -> bool:
    """True when a Myntra product endpoint is configured (see integrations)."""
    return bool(os.environ.get("MYNTRA_API_URL"))


def anthropic_available() -> bool:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return False
    try:
        import anthropic  # noqa: F401
        return True
    except ImportError:
        return False


def langchain_available() -> bool:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return False
    try:
        import langchain_anthropic  # noqa: F401
        return True
    except ImportError:
        return False


@dataclass
class Config:
    user: str = "bharat"
    model: str = DEFAULT_MODEL
    mode: str = "mock"          # "live" | "mock"
    color: bool = True

    @classmethod
    def detect(cls, user: str = "bharat") -> "Config":
        return cls(user=user, mode="live" if anthropic_available() else "mock")
