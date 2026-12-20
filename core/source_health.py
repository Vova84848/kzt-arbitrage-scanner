"""Per-source health, so a site that quietly stops parsing is visible.

The failure mode this exists for: a selector goes stale, `fetch()` starts
returning 0 offers, the scanner keeps running and looks fine for a month.
A raw "0 offers" is not enough by itself — a site can legitimately have an
empty catalog — so we compare against what that source usually returns.

Three things here are load-bearing and each fixes a way the alert used to
never fire:

1. **The baseline counts USABLE offers, not cards.** "Usable" means the offer
   has a computable rate — the only kind that reaches the engine. A source
   can keep returning 40 perfectly-parsed cards while the price field silently
   becomes unreadable; card count says healthy, usable count says dead.
   Counting cards measures whether HTML arrived, which is not the job.

2. **DEGRADED counts as a bad scan.** It used to reset the failure counter to
   0, so a source stuck at 10% of normal was never "failing" for two scans in
   a row and never alerted. Half-broken is the most common breakage and was
   the one case that couldn't raise an alarm.

3. **The baseline only moves on healthy scans.** If a degraded scan updated
   the rolling average, a source returning a tenth of normal would spend a few
   scans "degraded" and then quietly redefine a tenth of normal as normal —
   the alert cures itself while the source stays broken.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

OK = "ok"
DEGRADED = "degraded"          # returned far fewer usable offers than usual
EMPTY = "empty"                # returned nothing usable, but used to
FAILED = "failed"              # fetch() raised
UNKNOWN = "unknown"            # never seen a successful scan yet

STATUS_EMOJI = {
    OK: "✅", DEGRADED: "⚠️", EMPTY: "🚫", FAILED: "❌", UNKNOWN: "❔",
}


@dataclass
class SourceReport:
    name: str
    status: str
    offers: int = 0            # raw cards/rows the parser saw
    usable_offers: int = 0     # of those, ones with a computable rate
    baseline: float = 0.0      # rolling average of usable offers on healthy scans
    fails: int = 0             # consecutive bad scans, including degraded ones
    error: str = ""
    detail: str = ""

    @property
    def alarming(self) -> bool:
        return self.status in (EMPTY, FAILED, DEGRADED) or (
            self.status == UNKNOWN and self.fails >= 2
        )


@dataclass
class SourceHealth:
    """State shape (JSON-serialisable):

        {"funpay": {"baseline": 42.0, "last_ok": "...", "fails": 0,
                    "last_status": "ok"}}
    """
    state: Dict[str, dict] = field(default_factory=dict)
    degraded_ratio: float = 0.5    # < 50% of baseline usable counts as degraded
    baseline_weight: float = 0.3   # EMA weight for the newest healthy scan

    def _entry(self, name: str) -> dict:
        return self.state.setdefault(name, {"baseline": 0.0, "fails": 0})

    def record(self, name: str, offers: int, usable: int,
               error: Optional[BaseException] = None) -> SourceReport:
        entry = self._entry(name)
        baseline = float(entry.get("baseline") or 0.0)
        fails = int(entry.get("fails", 0))

        def bad(status: str, detail: str = "", err: str = "") -> SourceReport:
            entry["fails"] = fails + 1
            entry["last_status"] = status
            # baseline deliberately untouched: a broken source must not
            # renormalise its own idea of "normal" (see module docstring)
            return SourceReport(
                name=name, status=status, offers=offers, usable_offers=usable,
                baseline=baseline, fails=entry["fails"], detail=detail, error=err,
            )

        if error is not None:
            report = bad(FAILED, err=f"{type(error).__name__}: {error}")
        elif usable == 0:
            if baseline > 0:
                status = EMPTY
            else:
                status = UNKNOWN
            # Cards present but none usable is the interesting case: the page
            # loaded and parsed, and the price/rate extraction is what broke.
            if offers > 0:
                detail = f"{offers} карточек, но ни одной с курсом"
            else:
                detail = "0 предложений"
            if baseline:
                detail += f" (обычно ~{baseline:.0f})"
            report = bad(status, detail=detail)
        elif baseline and usable < baseline * self.degraded_ratio:
            report = bad(DEGRADED, detail=f"{usable} с курсом вместо обычных ~{baseline:.0f}")
        else:
            entry["fails"] = 0
            entry["last_ok"] = datetime.now().isoformat()
            entry["last_status"] = OK
            entry.pop("last_alert", None)
            entry["baseline"] = (
                usable if not baseline
                else baseline * (1 - self.baseline_weight) + usable * self.baseline_weight
            )
            report = SourceReport(
                name=name, status=OK, offers=offers, usable_offers=usable,
                baseline=baseline, fails=0,
            )

        entry["last_seen"] = datetime.now().isoformat()
        if report.alarming:
            logger.warning("health: %s -> %s (подряд: %d) %s%s", name, report.status,
                           report.fails, report.detail, report.error)
        return report

    def consecutive_fails(self, name: str) -> int:
        return int((self.state.get(name) or {}).get("fails", 0))

    def select_alerts(
        self,
        reports: List[SourceReport],
        after_fails: int = 2,
        cooldown_minutes: int = 180,
        now: Optional[datetime] = None,
    ) -> List[SourceReport]:
        """Return alarming reports that crossed `after_fails` and are not
        cooling down, recording `last_alert` to prevent every-scan spam."""
        now = now or datetime.now()
        cooldown = timedelta(minutes=max(cooldown_minutes, 0))
        out: List[SourceReport] = []
        for r in reports:
            if not r.alarming or self.consecutive_fails(r.name) < after_fails:
                continue
            entry = self._entry(r.name)
            last_raw = entry.get("last_alert", "")
            if last_raw:
                try:
                    last = datetime.fromisoformat(last_raw)
                    if now - last < cooldown:
                        continue
                except ValueError:
                    pass
            entry["last_alert"] = now.isoformat()
            out.append(r)
        return out

    def summary(self, reports: List[SourceReport]) -> str:
        parts = []
        for r in reports:
            mark = STATUS_EMOJI.get(r.status, "❔")
            extra = r.detail or r.error
            body = f"{mark} {r.name}: {r.usable_offers}/{r.offers}"
            parts.append(body + (f" ({extra})" if extra else ""))
        return " | ".join(parts)
