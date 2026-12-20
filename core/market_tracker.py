"""Market-level history: how each median itself moves between scans.

PriceTracker answers "how did *this lot* move". This answers "how did *the
market* move", which is a different and often more useful question: a lot
that suddenly looks 5% cheap because the whole market repriced 5% up is not
a find, it's a stale reference rate. Without this, every market-wide move
produces a burst of identical-looking "opportunities" and there is nothing
in the output that says why.

Tracked per (currency, product kind, scope), because those are the same
scopes the medians are computed in — see RateEngine on why a Plati fixed lot
and a FunPay rate quote never share a median.
"""
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from models import MarketMove

logger = logging.getLogger(__name__)


class MarketTracker:
    """State shape (JSON-serialisable, stored by Storage):

        {"KZT|rate_quote|funpay": {
            "median": 0.1782, "seen_at": "...", "scans": 12,
            "sample_size": 34, "history": [0.1791, 0.1788, 0.1782]}}
    """

    def __init__(self, state: Dict[str, dict] = None, shift_pct: float = 2.0,
                 history_points: int = 40, retention_days: int = 30):
        self.state: Dict[str, dict] = state or {}
        self.shift_pct = shift_pct
        self.history_points = history_points
        self.retention_days = retention_days

    def history(self, key: str) -> List[float]:
        entry = self.state.get(key) or {}
        hist = entry.get("history")
        return [float(v) for v in hist] if isinstance(hist, list) else []

    def diff(self, stat) -> Optional[MarketMove]:
        """How this median moved since the previous scan, without recording."""
        prev = self.state.get(stat.key)
        if not prev:
            return None
        prev_median = prev.get("median")
        if not prev_median or prev_median <= 0:
            return None
        change_pct = (stat.median - prev_median) / prev_median * 100
        if abs(change_pct) < self.shift_pct:
            return None
        return MarketMove(
            currency=stat.currency,
            kind=stat.kind,
            scope=stat.scope,
            previous_median=prev_median,
            current_median=stat.median,
            change_pct=round(change_pct, 2),
            previous_seen_at=prev.get("seen_at", ""),
            sample_size=stat.sample_size,
            history=self.history(stat.key),
        )

    def record(self, stat) -> None:
        prev = self.state.get(stat.key) or {}
        history = self.history(stat.key)
        history.append(round(stat.median, 6))
        entry = {
            "median": stat.median,
            "seen_at": datetime.now().isoformat(),
            "scans": int(prev.get("scans", 0)) + 1,
            "sample_size": stat.sample_size,
            "seller_count": stat.seller_count,
            "currency": stat.currency,
            "kind": stat.kind,
            "scope": stat.scope,
            "history": history[-self.history_points:],
        }
        # Preserve cooldown timestamp written by NotificationGate.market_alerts().
        if prev.get("last_alert"):
            entry["last_alert"] = prev["last_alert"]
        self.state[stat.key] = entry

    def apply(self, snapshot: Dict[str, object]) -> Dict[str, MarketMove]:
        """Compare every median in this scan against the stored one, then
        record. Returns key -> MarketMove for the scopes that actually moved.

        `snapshot` is RateEngine.market_stat_snapshot(): full-sample stats,
        with no lot excluded — a market-level figure shouldn't depend on
        which lot you happen to be looking at."""
        moves: Dict[str, MarketMove] = {}
        for key, stat in snapshot.items():
            move = self.diff(stat)
            if move:
                moves[key] = move
                logger.info(
                    "market shift: %s %s %.4f -> %.4f (%+.2f%%)",
                    key, move.direction, move.previous_median,
                    move.current_median, move.change_pct,
                )
            self.record(stat)
        return moves

    def move_for(self, currency: str, kind: str, scope: str,
                 moves: Dict[str, MarketMove]) -> Optional[MarketMove]:
        """The move relevant to one verdict. Falls back to the pooled scope,
        since a lot scored against the pooled median should be annotated with
        the pooled market's movement."""
        exact = moves.get(f"{currency}|{kind}|{scope}")
        if exact:
            return exact
        return moves.get(f"{currency}|{kind}|__all__")

    def prune(self) -> None:
        cutoff = datetime.now() - timedelta(days=self.retention_days)
        for key in list(self.state):
            seen_at = self.state[key].get("seen_at", "")
            try:
                if datetime.fromisoformat(seen_at) < cutoff:
                    del self.state[key]
            except (TypeError, ValueError):
                continue   # unparseable timestamp: keep rather than lose data
