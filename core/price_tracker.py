"""Per-lot price history.

`Offer.unique_id` is stable across repricing, which is what makes this
possible at all: we can say "funpay:12345 dropped 6% since 14:02" instead
of treating a repriced lot as a brand-new listing.

Kept separate from the seen_ids dedup map on purpose — seen_ids answers
"did I already tell you about this?", this answers "how has this lot moved?".
A rolling window of rates is kept per lot so the notification can show the
shape of the move, not just the last step.
"""
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from models import Offer, PriceChange

logger = logging.getLogger(__name__)


class PriceTracker:
    """State shape (JSON-serialisable, stored by Storage):

        {"funpay:12345": {"rate": 0.1712, "seen_at": "...", "scans": 4,
                          "first_rate": 0.1810,
                          "history": [0.1810, 0.1798, 0.1712]}}
    """

    def __init__(self, state: Dict[str, dict] = None, min_change_pct: float = 1.0,
                 retention_days: int = 30, history_points: int = 20):
        self.state: Dict[str, dict] = state or {}
        self.min_change_pct = min_change_pct
        self.retention_days = retention_days
        self.history_points = history_points

    def history(self, unique_id: str) -> List[float]:
        entry = self.state.get(unique_id) or {}
        hist = entry.get("history")
        return [float(v) for v in hist] if isinstance(hist, list) else []

    def diff(self, offer: Offer) -> Optional[PriceChange]:
        """What changed for this lot since last scan (or since last notified
        rate, so a drop that happened during notification cooldown is not lost
        once the cooldown expires), without recording it."""
        rate = offer.rate
        if rate is None or rate <= 0:
            return None
        prev = self.state.get(offer.unique_id)
        if not prev:
            return None
        prev_rate = prev.get("rate")
        if not prev_rate or prev_rate <= 0:
            return None

        step_pct = (rate - prev_rate) / prev_rate * 100
        ref_rate = prev_rate
        change_pct = step_pct

        # If the step change is below threshold (e.g. price already dropped on
        # an earlier scan while cooling down), fall back to comparing against
        # the rate at the last delivered notification.
        notified_rate = prev.get("notified_rate")
        if abs(step_pct) < self.min_change_pct and notified_rate and notified_rate > 0:
            vs_notified = (rate - notified_rate) / notified_rate * 100
            if abs(vs_notified) >= self.min_change_pct:
                ref_rate = notified_rate
                change_pct = vs_notified

        if abs(change_pct) < self.min_change_pct:
            return None

        history = self.history(offer.unique_id) + [rate]
        return PriceChange(
            previous_rate=ref_rate,
            current_rate=rate,
            change_pct=round(change_pct, 2),
            previous_seen_at=prev.get("seen_at", ""),
            scans_tracked=int(prev.get("scans", 1)),
            first_rate=prev.get("first_rate"),
            history=history[-self.history_points:],
        )

    def mark_notified(self, offer: Offer) -> None:
        """Record the rate at which the user was actually notified about this lot."""
        rate = offer.rate
        if rate is None or rate <= 0:
            return
        entry = self.state.get(offer.unique_id)
        if entry is None:
            self.record(offer)
            entry = self.state[offer.unique_id]
        entry["notified_rate"] = rate

    def record(self, offer: Offer) -> None:
        rate = offer.rate
        if rate is None or rate <= 0:
            return
        prev = self.state.get(offer.unique_id) or {}
        history = self.history(offer.unique_id)
        history.append(round(rate, 6))
        entry = {
            "rate": rate,
            "seen_at": datetime.now().isoformat(),
            "scans": int(prev.get("scans", 0)) + 1,
            "first_rate": prev.get("first_rate", rate),
            "source": offer.source,
            "currency": offer.currency,
            "history": history[-self.history_points:],
        }
        if prev.get("notified_rate") is not None:
            entry["notified_rate"] = prev["notified_rate"]
        self.state[offer.unique_id] = entry

    def apply(self, offers: List[Offer]) -> Dict[str, PriceChange]:
        """Compute every change for this scan, then record the new rates.
        Returns unique_id -> PriceChange for the lots that actually moved."""
        changes: Dict[str, PriceChange] = {}
        for offer in offers:
            change = self.diff(offer)
            if change:
                changes[offer.unique_id] = change
                logger.info(
                    "price: %s %s %.4f -> %.4f (%+.2f%%)",
                    offer.unique_id, change.direction,
                    change.previous_rate, change.current_rate, change.change_pct,
                )
            self.record(offer)
        return changes

    def prune(self) -> None:
        cutoff = datetime.now() - timedelta(days=self.retention_days)
        for uid in list(self.state):
            seen_at = self.state[uid].get("seen_at", "")
            try:
                if datetime.fromisoformat(seen_at) < cutoff:
                    del self.state[uid]
            except (TypeError, ValueError):
                continue   # unparseable timestamp: keep rather than lose data
