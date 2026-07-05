"""Entry point: ``python -m shop_harness``.

Flags:
    --demo      run a scripted end-to-end session (non-interactive)
    --mock      force the deterministic planner
    --live      force the Claude planner (needs ANTHROPIC_API_KEY)
    --no-color  disable ANSI color
"""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
