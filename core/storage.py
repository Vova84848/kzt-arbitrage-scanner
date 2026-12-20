"""File storage for opportunities and scan state.

scan_history.json holds four things, all keyed the same way:
  - seen_ids     : unique_id -> when we last NOTIFIED about it (drives cooldown)
  - price_state  : unique_id -> rate + rolling history (PriceTracker)
  - market_state : currency|kind|scope -> median + history (MarketTracker)
  - source_health: source    -> rolling baseline / failure counters

seen_ids storing the last *notification* time rather than the last *sighting*
is what makes the cooldown work: the gate asks "how long since I spoke about
this", and a lot that keeps being seen but stays quiet must not keep pushing
its own cooldown forward.
"""
import os
import json
import csv
import logging
from datetime import datetime, timedelta
from dataclasses import asdict
from typing import List, Dict

from models import Opportunity
from config import Config

logger = logging.getLogger(__name__)


def _opportunity_row(o: Opportunity) -> dict:
    """One flat row per lot (not per mode), with both verdicts inlined as
    `fixed_*` / `market_*` columns so the CSV stays one-line-per-lot."""
    row = asdict(o.offer)
    row["rate"] = o.offer.rate
    row["kind"] = o.offer.kind
    primary = o.primary
    row.update({
        "modes": "+".join(o.modes),
        "events": "+".join(o.event_types),
        "flags": "+".join(o.flags),
        "primary_mode": primary.mode,
        "basis_units": primary.basis_units,
        "actual_rub": primary.actual_rub,
        "gross_edge_rub": primary.gross_edge_rub,
        "roi_pct": primary.roi_pct,
        "deviation_pct": primary.deviation_pct,
        "severity": primary.severity,
        "anomaly_score": o.anomaly.score if o.anomaly else 0,
        "anomaly_label": o.anomaly.label if o.anomaly else "",
        "rank_score": o.rank_score,
    })
    for mode in ("fixed", "market"):
        v = o.verdict(mode)
        row.update({
            f"{mode}_reference_rate": v.reference_rate if v else None,
            f"{mode}_expected_rub": v.expected_rub if v else None,
            f"{mode}_gross_edge_rub": v.gross_edge_rub if v else None,
            f"{mode}_roi_pct": v.roi_pct if v else None,
            f"{mode}_deviation_pct": v.deviation_pct if v else None,
            f"{mode}_passed": v.passed if v else None,
            f"{mode}_blocked_reason": v.blocked_reason if v else None,
        })
        if mode == "market":
            row.update({
                "market_scope": v.scope if v else None,
                "market_sample_size": v.sample_size if v else None,
                "market_seller_count": v.seller_count if v else None,
                "market_spread_pct": v.spread_pct if v else None,
                "market_confidence": v.confidence if v else None,
            })

    pc = o.price_change
    row.update({
        "price_prev_rate": pc.previous_rate if pc else None,
        "price_change_pct": pc.change_pct if pc else None,
        "price_direction": pc.direction if pc else None,
        "price_total_change_pct": pc.total_change_pct if pc else None,
        "price_history": ";".join(f"{v:.6f}" for v in pc.history) if pc else None,
    })

    mm = o.market_move
    row.update({
        "market_move_scope": mm.scope if mm else None,
        "market_move_pct": mm.change_pct if mm else None,
        "market_prev_median": mm.previous_median if mm else None,
    })
    return row


class Storage:
    def __init__(self, cfg: Config = None):
        self.cfg = cfg or Config()

    def save_json(self, opportunities: List[Opportunity], path: str = None):
        path = path or self.cfg.OUTPUT_JSON
        data = [_opportunity_row(o) for o in opportunities]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        print(f"    💾 JSON: {path} ({len(opportunities)} записей)")

    def save_csv(self, opportunities: List[Opportunity], path: str = None):
        path = path or self.cfg.OUTPUT_CSV
        if not opportunities:
            if os.path.exists(path):
                with open(path, "w", newline="", encoding="utf-8-sig") as f:
                    f.write("")
            return
        rows = [_opportunity_row(o) for o in opportunities]
        # Union of keys, not just the first row's: a row without a market
        # verdict has fewer keys, and DictWriter would raise on the extras.
        fieldnames = list(rows[0].keys())
        for row in rows[1:]:
            for key in row:
                if key not in fieldnames:
                    fieldnames.append(key)
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
        print(f"    💾 CSV: {path} ({len(opportunities)} записей)")

    # ---------- combined scan state ----------

    def _load_raw(self, path: str = None) -> dict:
        path = path or self.cfg.HISTORY_FILE
        if not os.path.exists(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            logger.warning("storage: failed to load state from %s", path, exc_info=True)
            return {}

    def load_history(self, path: str = None) -> Dict[str, str]:
        """seen_ids maps unique_id -> ISO timestamp of the last notification,
        so it can be trimmed by age instead of growing forever."""
        data = self._load_raw(path)
        seen = data.get("seen_ids", {})
        if isinstance(seen, list):
            # migrate from the old set-as-list format
            now = datetime.now().isoformat()
            return {uid: now for uid in seen}
        return seen

    def _load_section(self, section: str, path: str = None) -> Dict[str, dict]:
        state = self._load_raw(path).get(section, {})
        return state if isinstance(state, dict) else {}

    def load_price_state(self, path: str = None) -> Dict[str, dict]:
        return self._load_section("price_state", path)

    def load_market_state(self, path: str = None) -> Dict[str, dict]:
        return self._load_section("market_state", path)

    def load_source_health(self, path: str = None) -> Dict[str, dict]:
        return self._load_section("source_health", path)

    def save_history(self, seen_ids: Dict[str, str], path: str = None,
                     price_state: Dict[str, dict] = None,
                     market_state: Dict[str, dict] = None,
                     source_health: Dict[str, dict] = None):
        path = path or self.cfg.HISTORY_FILE
        cutoff = datetime.now() - timedelta(days=self.cfg.HISTORY_RETENTION_DAYS)
        trimmed = {}
        for uid, seen_at in seen_ids.items():
            try:
                if datetime.fromisoformat(seen_at) >= cutoff:
                    trimmed[uid] = seen_at
            except ValueError:
                trimmed[uid] = seen_at  # unparseable timestamp: keep rather than lose data

        existing = self._load_raw(path)

        def pick(new, section):
            return new if new is not None else existing.get(section, {})

        payload = {
            "seen_ids": trimmed,
            "price_state": pick(price_state, "price_state"),
            "market_state": pick(market_state, "market_state"),
            "source_health": pick(source_health, "source_health"),
            "updated": datetime.now().isoformat(),
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
