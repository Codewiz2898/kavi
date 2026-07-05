"""Tool error taxonomy, shared by tools and integrations.

The execution engine treats these differently:
    TransientError -> retried with backoff (timeouts, 429, 5xx, network blips)
    ToolError      -> permanent, not retried (bad input, 4xx, unusable data)
"""

from __future__ import annotations


class TransientError(RuntimeError):
    """A retryable failure. The execution engine will retry these."""


class ToolError(RuntimeError):
    """A permanent failure — do not retry."""
