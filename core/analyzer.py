"""Turns raw offers into scored, ranked opportunities via the RateEngine.

The parser layer (sources/) only answers "what's being sold and for how
much"; this is the only place that decides "is this worth it" — on purpose,
so a parser bug can no longer manufacture a fake profitable deal.

Order of operations matters:

1. **Liquidity is assessed first, and it FLAGS rather than deletes.** Illiquid
   lots are kept out of the median (a dead listing with 12 KZT in stock is not
   a price anyone can transact at, so it must not drag the reference rate),
   but they are still scored and still land in the output. Deleting them
   conflated two different questions — "is this price strange?" and "can I
   actually fill this?" — and answered the second by discarding the evidence
   for the first. Low stock is now a flag on the result, and the anomaly
   score never sees it (see core/anomaly.py).

2. **Then medians, per product kind, self-excluded, seller-capped** (see
   core/rate_engine.py).

3. **Then anomaly scoring**, which is purely about price.

4. **Then ranking**, which is where "worth the effort" and "strange price"
   get weighed against each other.
"""
import math
import logging
from typing import Dict, List

from models import Offer, Opportunity, MarketMove, RATE_QUOTE
from config import Config
from core.rate_engine import RateEngine, CONFIDENCE_BANDS
from core.anomaly import score_opportunity

logger = logging.getLogger(__name__)

# Ordered weakest -> strongest, for MIN_MARKET_CONFIDENCE comparisons.
CONFIDENCE_ORDER = [label for _, label in sorted(CONFIDENCE_BANDS, key=lambda b: b[0])]

# Ranking weights. Rationale for each, since the mix is the whole point:
#   edge    — absolute RUB is what you actually take home, but on a LOG scale:
#             a lot 10x bigger is better, not 10x better, and without the log
#             one large boring lot buries every interesting small one.
#   anomaly — how unexplainable the price is; this is what finds mistakes.
#   roi     — efficiency, so a cheap-to-enter position isn't punished for
#             being small.
#   conf    — how much the comparison behind it can be trusted at all.
W_EDGE, W_ANOMALY, W_ROI, W_CONFIDENCE = 0.40, 0.30, 0.20, 0.10
EDGE_REFERENCE_RUB = 1000.0   # edge that scores ~full marks on the log curve
ROI_REFERENCE_PCT = 40.0      # ROI that scores full marks
ILLIQUID_RANK_MULTIPLIER = 0.5   # kept, but never above a fillable equivalent

CONFIDENCE_WEIGHT = {"высокая": 1.0, "средняя": 0.6, "низкая": 0.2, "": 0.4}


def _confidence_rank(label: str) -> int:
    try:
        return CONFIDENCE_ORDER.index(label)
    except ValueError:
        return -1


def rank_score(opp: Opportunity) -> float:
    """Composite ordering score in roughly 0..1.

    Any single metric ranks badly on its own: absolute edge lets a huge lot
    with a boring 5% sit on top, ROI alone lets a dust lot win, and anomaly
    alone ignores whether the trade is worth opening the browser for. An
    illiquid lot is multiplied down rather than removed — it stays visible,
    but never outranks something you could actually fill."""
    primary = opp.primary
    edge = max(primary.gross_edge_rub, 0.0)
    edge_component = min(math.log1p(edge) / math.log1p(EDGE_REFERENCE_RUB), 1.0)
    roi_component = min(max(primary.roi_pct, 0.0) / ROI_REFERENCE_PCT, 1.0)
    anomaly_component = (opp.anomaly.score if opp.anomaly else 0) / 100.0
    market = opp.market
    confidence_component = CONFIDENCE_WEIGHT.get(market.confidence if market else "", 0.4)

    score = (
        W_EDGE * edge_component
        + W_ANOMALY * anomaly_component
        + W_ROI * roi_component
        + W_CONFIDENCE * confidence_component
    )
    if opp.illiquid:
        score *= ILLIQUID_RANK_MULTIPLIER
    return round(score, 4)


class OfferAnalyzer:
    def __init__(self, cfg: Config = None):
        self.cfg = cfg or Config()
        self.engine = RateEngine(
            rate_profiles=self.cfg.RATE_PROFILES,
            min_roi_pct=self.cfg.MIN_ROI_PERCENT,
            min_gross_edge_rub=self.cfg.MIN_PROFIT_RUB,
            market_scope=self.cfg.MARKET_SCOPE,
            min_market_sample=self.cfg.MIN_MARKET_SAMPLE,
            min_market_sellers=self.cfg.MIN_MARKET_SELLERS,
            max_lots_per_seller=self.cfg.MAX_LOTS_PER_SELLER,
            allow_pooled_fallback=self.cfg.ALLOW_POOLED_FALLBACK,
            unit_basis=self.cfg.UNIT_BASIS,
            anomaly_override_roi_pct=self.cfg.ANOMALY_OVERRIDE_ROI_PERCENT,
            anomaly_override_deviation_pct=self.cfg.ANOMALY_OVERRIDE_DEVIATION_PCT,
        )

    # ---------- liquidity ----------

    def liquidity_flags(self, offers: List[Offer]) -> Dict[str, List[str]]:
        """unique_id -> flags. A source that doesn't report stock gets
        `unknown_stock`, not `illiquid`: absence of data isn't evidence of
        illiquidity, and Plati's fixed lots are their own stock."""
        min_stock = self.cfg.MIN_STOCK_UNITS or {}
        flags: Dict[str, List[str]] = {}
        for o in offers:
            threshold = min_stock.get(o.currency)
            if o.stock is None:
                if o.kind == RATE_QUOTE and threshold:
                    flags.setdefault(o.unique_id, []).append("unknown_stock")
                continue
            if threshold and o.stock < threshold:
                flags.setdefault(o.unique_id, []).append("illiquid")
        illiquid = sum(1 for f in flags.values() if "illiquid" in f)
        if illiquid:
            logger.info(
                "liquidity: %d offers below MIN_STOCK_UNITS — excluded from medians, "
                "still scored", illiquid,
            )
        return flags

    def _market_population(self, offers: List[Offer],
                           flags: Dict[str, List[str]]) -> List[Offer]:
        if not self.cfg.EXCLUDE_ILLIQUID_FROM_MEDIAN:
            return offers
        return [o for o in offers if "illiquid" not in flags.get(o.unique_id, [])]

    # ---------- verdict gating ----------

    def _drop_weak_market_verdicts(self, opportunities: List[Opportunity]) -> List[Opportunity]:
        """A market verdict backed by two sellers isn't a market signal.
        Mark those as not-passed rather than deleting them, so the
        notification can still show the number with a caveat."""
        floor = _confidence_rank(self.cfg.MIN_MARKET_CONFIDENCE)
        if floor <= 0:
            return opportunities
        kept = []
        for opp in opportunities:
            market = opp.market
            if market and market.passed and _confidence_rank(market.confidence) < floor:
                market.passed = False
                market.blocked_reason = (
                    f"достоверность '{market.confidence}' ниже требуемой "
                    f"'{self.cfg.MIN_MARKET_CONFIDENCE}'"
                )
            if opp.passing:
                kept.append(opp)
        return kept

    # ---------- entry point ----------

    def analyze(self, offers: List[Offer]) -> List[Opportunity]:
        flags = self.liquidity_flags(offers)
        market_pool = self._market_population(offers, flags)

        opportunities = self.engine.scan(
            offers, mode=self.cfg.RATE_MODE, market_offers=market_pool,
        )
        opportunities = self._drop_weak_market_verdicts(opportunities)
        if getattr(self.cfg, "REQUIRE_POSITIVE_FIXED_EDGE", False):
            opportunities = [
                opp for opp in opportunities
                if opp.fixed is None or (opp.fixed.passed and opp.fixed.gross_edge_rub > 0)
            ]

        for opp in opportunities:
            opp.flags = list(flags.get(opp.offer.unique_id, []))
            opp.anomaly = score_opportunity(
                opp, deviation_cap_pct=self.cfg.ANOMALY_DEVIATION_CAP_PCT,
            )
            opp.rank_score = rank_score(opp)

        return self.rank(opportunities)

    def attach_market_moves(self, opportunities: List[Opportunity],
                            moves: Dict[str, MarketMove], tracker) -> None:
        """Annotate each result with how its own market moved.

        Separate from analyze() because of ordering: the medians only exist
        once analyze() has run, and the market's movement is computed from
        those medians — so moves can't be known before the thing they
        annotate."""
        if not moves:
            return
        for opp in opportunities:
            market = opp.market
            scope = market.scope if market else opp.offer.source
            opp.market_move = tracker.move_for(
                opp.offer.currency, opp.offer.kind, scope, moves,
            )

    def rank(self, opportunities: List[Opportunity]) -> List[Opportunity]:
        opportunities.sort(
            key=lambda o: (o.rank_score, o.primary.gross_edge_rub),
            reverse=True,
        )
        return opportunities

    def snapshot(self) -> Dict[str, object]:
        """Full-sample market stats for this scan, for MarketTracker."""
        return self.engine.market_stat_snapshot()
