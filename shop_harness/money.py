"""Currency handling.

Offers can come from retailers in different currencies (Amazon US in USD,
Flipkart/Myntra in INR). Prices are shown to the user in their *native*
currency, but the decision engine's thresholds (budget, auto-buy limit) are in
one base currency, so we normalize to USD before applying any policy.

The FX table here is a static stub — replace `_FX_TO_USD` with a live rate
feed (e.g. an FX API refreshed hourly) for production.
"""

from __future__ import annotations

BASE_CURRENCY = "USD"

# Static, illustrative rates -> USD. Replace with a real FX source.
_FX_TO_USD = {
    "USD": 1.0,
    "INR": 0.012,
    "GBP": 1.27,
    "EUR": 1.08,
}

_SYMBOLS = {"USD": "$", "INR": "₹", "GBP": "£", "EUR": "€"}


def to_usd(amount: float, currency: str = "USD") -> float:
    """Convert an amount to USD. Unknown currencies pass through 1:1."""
    return amount * _FX_TO_USD.get((currency or "USD").upper(), 1.0)


def fmt(amount: float, currency: str = "USD") -> str:
    """Format money in its native currency, e.g. '$1,049.00' or '₹99,900.00'."""
    cur = (currency or "USD").upper()
    sym = _SYMBOLS.get(cur, cur + " ")
    return f"{sym}{amount:,.2f}"


def fmt_with_usd(amount: float, currency: str = "USD") -> str:
    """Native amount, plus an approximate USD value when not already USD."""
    cur = (currency or "USD").upper()
    if cur == "USD":
        return fmt(amount, cur)
    return f"{fmt(amount, cur)} (~{fmt(to_usd(amount, cur), 'USD')})"
