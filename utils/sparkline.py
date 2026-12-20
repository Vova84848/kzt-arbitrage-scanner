"""Tiny text chart for rate history.

A Telegram message can't hold a real plot, and the question a price history
answers here is coarse anyway: "is this lot drifting down, spiking, or flat?"
Eight block characters answer that in one line, and they survive copy-paste
into a terminal or a note.

Scaling is min-max over the window shown, not zero-based: these rates move by
fractions of a kopeck around a value like 0.18, so a zero-based axis would
render every history as a flat line.
"""
from typing import List, Optional, Sequence

BLOCKS = "▁▂▃▄▅▆▇█"


def sparkline(values: Sequence[float], width: int = 20) -> str:
    """Render up to `width` most recent values. Returns "" for anything with
    nothing to show (0 or 1 points, or an all-equal series where a chart
    would imply movement that isn't there)."""
    points: List[float] = [v for v in values if isinstance(v, (int, float))]
    if len(points) < 2:
        return ""
    points = points[-width:]
    lo, hi = min(points), max(points)
    if hi <= lo:
        return ""
    span = hi - lo
    return "".join(BLOCKS[min(int((v - lo) / span * (len(BLOCKS) - 1) + 0.5), len(BLOCKS) - 1)]
                   for v in points)


def describe_history(values: Sequence[float], unit: str = "") -> Optional[str]:
    """One-line "0.1810 ▁▃▂▇ 0.1700 (-6.1%)" summary, or None when there's
    no meaningful history yet."""
    points = [v for v in values if isinstance(v, (int, float))]
    if len(points) < 2:
        return None
    chart = sparkline(points)
    first, last = points[0], points[-1]
    change = (last - first) / first * 100 if first else 0.0
    suffix = f" {unit}" if unit else ""
    body = f"{first:.4f} → {last:.4f}{suffix} ({change:+.1f}%)"
    return f"{chart} {body}" if chart else body
