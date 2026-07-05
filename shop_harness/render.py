"""Terminal rendering helpers — light ANSI color + box drawing.

Everything degrades to plain ASCII/no-color when the output isn't a TTY or the
user disables color. Kept dependency-free (no curses/colorama).
"""

from __future__ import annotations

import os
import sys

_ENABLED = True


def init(color: bool = True) -> bool:
    """Enable ANSI. On Windows, turn on virtual-terminal processing."""
    global _ENABLED
    # We emit box-drawing/Unicode regardless of color, so ensure the stream can
    # encode it (Windows consoles often default to cp1252).
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    _ENABLED = color and sys.stdout.isatty()
    if _ENABLED and os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
        except Exception:
            pass
    return _ENABLED


# --- Colors ------------------------------------------------------------------
_CODES = {
    "reset": "0", "bold": "1", "dim": "2",
    "red": "31", "green": "32", "yellow": "33", "blue": "34",
    "magenta": "35", "cyan": "36", "gray": "90",
}


def c(text: str, *styles: str) -> str:
    if not _ENABLED or not styles:
        return text
    prefix = "".join(f"\033[{_CODES[s]}m" for s in styles if s in _CODES)
    return f"{prefix}{text}\033[0m"


# --- Boxes -------------------------------------------------------------------
def box(title: str, lines: list[str], width: int = 70,
        color: str = "cyan") -> str:
    top = c(f"┌ {title} " + "─" * max(0, width - len(title) - 3) + "┐", color)
    bot = c("└" + "─" * (width - 1) + "┘", color)
    body = []
    for ln in lines:
        clipped = ln[: width - 4]
        pad = " " * (width - 4 - _visible_len(clipped))
        body.append(c("│ ", color) + clipped + pad + c(" │", color))
    return "\n".join([top, *body, bot])


def _visible_len(text: str) -> int:
    """Length ignoring ANSI escape sequences."""
    out, i = 0, 0
    while i < len(text):
        if text[i] == "\033":
            while i < len(text) and text[i] != "m":
                i += 1
            i += 1
            continue
        out += 1
        i += 1
    return out
