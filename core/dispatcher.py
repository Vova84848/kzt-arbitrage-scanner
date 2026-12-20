"""Decides what actually earns a message.

Notification is driven by **events**, not by "is this row new". The old
`uid not in seen_ids` check could only express one reason to speak, so
everything else had to be bolted on beside it, and anything it didn't cover
was silently dropped.

Event types and how they're treated:

    NEW_OFFER     trigger — first time this lot passed
    PRICE_DROP    trigger — a lot we already reported got meaningfully cheaper
    ANOMALY       trigger — the price is hard to explain by its market
    MARKET_SHIFT  context — the whole median moved

MARKET_SHIFT is deliberately **not** a trigger for a per-lot message. When a
market repriced 4%, every lot in it suddenly looks 4% better against a stale
reference; treating that as a per-lot reason to speak would send one message
per lot for a single piece of news. It rides along as context on messages
sent for other reasons, and gets exactly one market-level message of its own.

Cooldown exists because PRICE_DROP is easy to retrigger: a lot oscillating
either side of RENOTIFY_ON_DROP_PCT would otherwise report every scan. One
message per lot per NOTIFY_COOLDOWN_MINUTES, whatever fires in between.
"""
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from models import (
    Opportunity, Event, MarketMove,
    NEW_OFFER, PRICE_DROP, MARKET_SHIFT, ANOMALY,
)

logger = logging.getLogger(__name__)

TRIGGER_EVENTS = (NEW_OFFER, PRICE_DROP, ANOMALY)


def _parse(ts: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None


class NotificationGate:
    """Turns scored opportunities into "these ones, for these reasons"."""

    def __init__(self, seen: Dict[str, str], cooldown_minutes: int = 180,
                 market_cooldown_minutes: int = 60, max_per_scan: int = 15,
                 renotify_on_drop_pct: float = 3.0, anomaly_alert_score: int = 60,
                 notify_illiquid: bool = False, anomaly_only: bool = False):
        self.seen = seen
        self.cooldown = timedelta(minutes=max(cooldown_minutes, 0))
        self.market_cooldown = timedelta(minutes=max(market_cooldown_minutes, 0))
        self.max_per_scan = max_per_scan
        self.renotify_on_drop_pct = renotify_on_drop_pct
        self.anomaly_alert_score = anomaly_alert_score
        self.notify_illiquid = notify_illiquid
        self.anomaly_only = anomaly_only

    # ---------- events ----------

    def build_events(self, opp: Opportunity,
                     move: Optional[MarketMove] = None) -> List[Event]:
        events: List[Event] = []
        uid = opp.offer.unique_id

        if uid not in self.seen:
            events.append(Event(NEW_OFFER, detail="впервые прошёл фильтры"))

        pc = opp.price_change
        if pc and pc.change_pct <= -self.renotify_on_drop_pct:
            events.append(Event(
                PRICE_DROP,
                detail=f"{pc.previous_rate:.4f} → {pc.current_rate:.4f} ₽/"
                       f"{opp.offer.currency}",
                value=pc.change_pct,
            ))

        if opp.anomaly and opp.anomaly.score >= self.anomaly_alert_score:
            events.append(Event(
                ANOMALY,
                detail=f"{opp.anomaly.label} ({opp.anomaly.score}/100)",
                value=float(opp.anomaly.score),
            ))

        if move:
            events.append(Event(
                MARKET_SHIFT,
                detail=f"медиана {move.previous_median:.4f} → {move.current_median:.4f} "
                       f"({move.change_pct:+.1f}%)",
                value=move.change_pct,
            ))

        return events

    # ---------- gating ----------

    def _cooling_down(self, uid: str, now: datetime) -> bool:
        last = _parse(self.seen.get(uid, ""))
        if last is None:
            return False
        return now - last < self.cooldown

    def mark_seen(self, opp: Opportunity, now: Optional[datetime] = None) -> None:
        """Record that a notification for `opp` was actually delivered."""
        now = now or datetime.now()
        self.seen[opp.offer.unique_id] = now.isoformat()

    def select(self, opportunities: List[Opportunity],
               now: Optional[datetime] = None,
               mark_seen: bool = True) -> List[Opportunity]:
        """Which opportunities to message about. Events must already be
        attached (see build_events). Marks the chosen ones as seen unless
        `mark_seen=False` (used when callers want to commit after delivery)."""
        now = now or datetime.now()
        chosen: List[Opportunity] = []
        suppressed = {"cooldown": 0, "illiquid": 0, "no_trigger": 0, "not_anomaly": 0, "capped": 0}

        for opp in opportunities:
            uid = opp.offer.unique_id

            if not any(e.type in TRIGGER_EVENTS for e in opp.events):
                suppressed["no_trigger"] += 1
                continue
            if self.anomaly_only and not opp.has_event(ANOMALY):
                suppressed["not_anomaly"] += 1
                continue
            if opp.illiquid and not self.notify_illiquid:
                # Still in the JSON/CSV output — just not worth a ping,
                # because you couldn't fill a meaningful order anyway.
                suppressed["illiquid"] += 1
                continue
            if self._cooling_down(uid, now):
                suppressed["cooldown"] += 1
                continue
            if self.max_per_scan and len(chosen) >= self.max_per_scan:
                suppressed["capped"] += 1
                continue

            chosen.append(opp)
            if mark_seen:
                self.seen[uid] = now.isoformat()

        noise = {k: v for k, v in suppressed.items() if v}
        if noise:
            logger.info("gate: suppressed %s", noise)
        return chosen

    def market_alerts(self, moves: Dict[str, MarketMove], tracker,
                      now: Optional[datetime] = None) -> List[MarketMove]:
        """Market-level moves worth one message, respecting their own
        cooldown. Alert timestamps live in the tracker's own per-scope state,
        which is already persisted — no second bookkeeping map to keep in
        sync."""
        now = now or datetime.now()
        out: List[MarketMove] = []
        for key, move in moves.items():
            entry = tracker.state.get(key)
            if entry is None:
                continue
            last = _parse(entry.get("last_alert", ""))
            if last is not None and now - last < self.market_cooldown:
                continue
            entry["last_alert"] = now.isoformat()
            out.append(move)
        return out
