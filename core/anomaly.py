"""Anomaly scoring, 0-100.

"Anomalous" here means one thing only: **this price is hard to explain by
the market it sits in**. That is a statement about price, so the score is
built exclusively from price evidence.

What is deliberately NOT in the score:

- **Stock / liquidity.** A lot with 12 KZT left is an execution problem, not
  a mispricing. Mixing it in is how a dust lot with a rounding-error price
  ends up top of the list looking like the find of the day. Liquidity lives
  in `Opportunity.flags` and gates whether we bother telling you; it never
  inflates the score.
- **Absolute gross edge.** A big RUB number on a big lot isn't unusual, it's
  just big. MIN_PROFIT_RUB already handles "is this worth the effort";
  ranking handles "which first". Anomaly answers a different question.

Components and weights:

    deviation      45   how far below the median, on its own
    tightness      25   how far below *relative to the market's own spread* —
                        3% under a market that normally varies by 1% is far
                        stranger than 3% under one that swings 10%
    confidence     20   how much the median behind it can be trusted, from
                        the distinct-seller count
    corroboration  10   does your own fixed rate agree that this is cheap

A score needs a market median to exist at all: without one there is nothing
for the price to be anomalous *against*, and "cheap vs my own stale target
rate" is not an anomaly.
"""
import logging
from typing import Optional

from models import Opportunity, AnomalyScore

logger = logging.getLogger(__name__)

W_DEVIATION = 45.0
W_TIGHTNESS = 25.0
W_CONFIDENCE = 20.0
W_CORROBORATION = 10.0

CONFIDENCE_POINTS = {
    "высокая": W_CONFIDENCE,
    "средняя": W_CONFIDENCE * 0.6,
    "низкая": 0.0,
}

# Floor on the spread used as the denominator for `tightness`. Without it, a
# market that happens to be perfectly uniform this scan (spread 0) makes
# every deviation look infinitely strange.
MIN_SPREAD_PCT = 0.5
# Deviation/spread ratio that earns full tightness marks.
TIGHTNESS_FULL_RATIO = 3.0

BANDS = [
    (80, "проверить вручную"),
    (60, "сильная аномалия"),
    (30, "заметно"),
    (0, "шум"),
]


def classify_score(score: int) -> str:
    for threshold, label in BANDS:
        if score >= threshold:
            return label
    return BANDS[-1][1]


def score_opportunity(opp: Opportunity, deviation_cap_pct: float = 40.0) -> AnomalyScore:
    market = opp.market
    if market is None or market.reference_rate <= 0:
        fixed = opp.fixed
        if fixed is None or fixed.reference_rate <= 0 or fixed.deviation_pct <= 0:
            return AnomalyScore(
                score=0, label="нет рынка",
                reasons=["нет рыночной медианы для сравнения — аномалию считать не от чего"],
            )
        # Separate reference anomaly: this is NOT a market anomaly. It only
        # says the concrete lot is dramatically cheaper than the user's own
        # reference. Low stock is intentionally ignored here.
        cap = max(deviation_cap_pct, 1.0)
        points = min(fixed.deviation_pct / cap, 1.0) * 80.0
        if fixed.roi_pct >= 300.0:
            points += 20.0
        score = int(round(min(points, 100.0)))
        return AnomalyScore(
            score=score,
            label="аномалия относительно эталона",
            components={"reference_deviation": round(min(fixed.deviation_pct / cap, 1.0) * 80.0, 1),
                         "reference_roi": 20.0 if fixed.roi_pct >= 300.0 else 0.0},
            reasons=[
                f"на {fixed.deviation_pct:.1f}% дешевле твоего эталона ({fixed.reference_rate:.4f})",
                f"ROI по эталону {fixed.roi_pct:.1f}%",
                "рынок недоступен — это reference anomaly, не market anomaly",
            ],
        )

    dev = market.deviation_pct
    if dev <= 0:
        return AnomalyScore(
            score=0, label="шум",
            reasons=["цена не ниже медианы"],
            components={"deviation": 0.0},
        )

    cap = max(deviation_cap_pct, 1.0)
    deviation_points = min(dev / cap, 1.0) * W_DEVIATION

    spread = max(market.spread_pct, MIN_SPREAD_PCT)
    ratio = dev / spread
    tightness_points = min(ratio / TIGHTNESS_FULL_RATIO, 1.0) * W_TIGHTNESS

    confidence_points = CONFIDENCE_POINTS.get(market.confidence, 0.0)

    fixed = opp.fixed
    corroboration_points = 0.0
    if fixed is not None and fixed.deviation_pct > 0:
        # Both an external median and your own target rate call it cheap.
        corroboration_points = W_CORROBORATION
    elif fixed is not None and fixed.deviation_pct <= 0:
        # Market says cheap, your own rate says expensive. That's a reason to
        # trust it less, not more — no points, and say so out loud.
        corroboration_points = 0.0

    components = {
        "deviation": round(deviation_points, 1),
        "tightness": round(tightness_points, 1),
        "confidence": round(confidence_points, 1),
        "corroboration": round(corroboration_points, 1),
    }
    score = int(round(min(sum(components.values()), 100.0)))

    reasons = [f"на {dev:.1f}% ниже медианы ({market.scope or 'рынок'})"]
    if ratio >= TIGHTNESS_FULL_RATIO:
        reasons.append(f"это {ratio:.1f}× разброса рынка ({spread:.1f}%) — рынок плотный")
    elif ratio < 1:
        reasons.append(f"меньше разброса рынка ({spread:.1f}%) — в пределах обычного шума")
    if market.confidence:
        reasons.append(
            f"медиана: {market.seller_count} продавц. / {market.sample_size} лот., "
            f"достоверность {market.confidence}"
        )
    if fixed is not None and fixed.deviation_pct <= 0:
        reasons.append("твой курс считает лот дорогим — расхождение с рынком")
    if opp.illiquid:
        # Stated, but explicitly outside the score.
        reasons.append("мало стока — на оценку аномалии не влияет, влияет на исполнимость")

    return AnomalyScore(
        score=score,
        components=components,
        label=classify_score(score),
        reasons=reasons,
    )
