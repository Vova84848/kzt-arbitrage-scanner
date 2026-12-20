"""Data models.

Offer is deliberately dumb: it only answers "what's being sold and for how
much" — that's the parser layer's job. Opportunity is what the rate engine
produces once it compares an Offer against reference rates. Keeping these
separate is the point: a parser bug can no longer masquerade as a profitable
deal, because the parser never decides what's profitable.

Naming note: everything the engine computes is `gross_edge_rub`, not
"profit". No fees, payment costs or FX spread are modelled anywhere in this
codebase yet, so calling it profit would be a lie. Gross edge = the raw gap
between the reference valuation and the asking price.
"""
from dataclasses import dataclass, field
from typing import Optional, List, Dict
from datetime import datetime

# --- product kinds -------------------------------------------------------
# The two things sold on these marketplaces are NOT the same product, and
# mixing them into one median was a real bug (see RateEngine).
#
#   RATE_QUOTE — the seller quotes a price per 1 unit of currency and will
#                fill any volume up to their stock (FunPay, GGsel).
#   FIXED_LOT  — the seller sells one specific denomination for one specific
#                RUB price, take it or leave it (Plati).
#
# Different delivery risk, different liquidity, different price formation.
RATE_QUOTE = "rate_quote"
FIXED_LOT = "fixed_lot"

KIND_LABEL = {
    RATE_QUOTE: "курсовая котировка",
    FIXED_LOT: "лот с номиналом",
}


@dataclass
class Offer:
    source: str                     # "funpay", "ggsel", "playerok", "plati"
    item_id: str                    # the marketplace's own id for this listing
    url: str
    seller: str
    currency: str                   # "KZT", "USD", ...
    price_rub: float                # what a buyer pays, in RUB
    denomination: Optional[float] = None   # units of `currency` this offer represents,
                                            # for a fixed-size lot (Plati). Left as None
                                            # when the source already gives a per-unit
                                            # rate directly (FunPay, GGsel, Playerok) —
                                            # see the `rate` property below.
    effective_rate: Optional[float] = None  # RUB per 1 unit of `currency`, when the
                                             # source states it directly instead of us
                                             # having to divide price by denomination
    region: str = ""
    stock: Optional[float] = None
    description: str = ""
    scraped_at: str = field(default_factory=lambda: datetime.now().isoformat())

    @property
    def unique_id(self) -> str:
        """Stable identity for dedup/history. Uses the marketplace's own item
        id when we have one; a price or description change must NOT change
        this value (that was the old bug)."""
        if self.item_id:
            return f"{self.source}:{self.item_id}"
        return f"{self.source}:{self.url or self.description[:50]}"

    @property
    def rate(self) -> Optional[float]:
        """RUB per 1 unit of currency, however the source expressed it."""
        if self.effective_rate is not None:
            return self.effective_rate
        if self.denomination and self.denomination > 0:
            return self.price_rub / self.denomination
        return None

    @property
    def kind(self) -> str:
        """Which of the two products this is. Derived, not declared, so a
        parser can't get it out of sync with the fields it actually filled."""
        return FIXED_LOT if self.denomination else RATE_QUOTE

    @property
    def seller_key(self) -> str:
        """Identity used to stop one seller dominating a median. Sellers
        that a source doesn't name fall back to the listing itself, so they
        stay individually counted instead of collapsing into one giant
        anonymous 'seller' that would then get capped as if it were one
        person."""
        if self.seller:
            return f"{self.source}:{self.seller.strip().lower()}"
        return f"{self.source}:anon:{self.item_id or self.url}"


@dataclass
class PriceChange:
    """How this specific lot's rate moved since we last saw it. `unique_id`
    is stable across price changes, which is exactly what makes this
    possible: we can now say "lot 12345 got 6% cheaper since 14:02" instead
    of treating a repriced lot as a brand-new listing."""
    previous_rate: float
    current_rate: float
    change_pct: float               # negative = got cheaper (good for us)
    previous_seen_at: str
    scans_tracked: int = 1
    first_rate: Optional[float] = None      # rate the first time we ever saw this lot
    history: List[float] = field(default_factory=list)   # oldest -> newest, for the sparkline

    @property
    def direction(self) -> str:
        if self.change_pct < 0:
            return "down"
        if self.change_pct > 0:
            return "up"
        return "flat"

    @property
    def total_change_pct(self) -> Optional[float]:
        """Move since the very first sighting, not just since last scan."""
        if not self.first_rate or self.first_rate <= 0:
            return None
        return round((self.current_rate - self.first_rate) / self.first_rate * 100, 2)


@dataclass
class MarketMove:
    """How the median itself moved for one (currency, kind, scope). A market
    that shifted 4% is context for every verdict in that scope, and it's the
    difference between "this lot got cheap" and "everything got cheap"."""
    currency: str
    kind: str
    scope: str
    previous_median: float
    current_median: float
    change_pct: float
    previous_seen_at: str = ""
    sample_size: int = 0
    history: List[float] = field(default_factory=list)

    @property
    def direction(self) -> str:
        if self.change_pct < 0:
            return "down"
        if self.change_pct > 0:
            return "up"
        return "flat"


@dataclass
class AnomalyScore:
    """0-100 "how weird is this price" score, kept strictly separate from
    liquidity. A thin-stock lot is an execution problem, not evidence that
    the price is anomalous — conflating the two is how a 12 KZT dust lot
    ends up looking like the find of the day.

    Components (see core/anomaly.py for the weights):
      deviation     — how far below the median, on its own
      tightness     — how far below relative to the market's own spread
      confidence    — how much the median behind it can be trusted
      corroboration — whether your fixed rate agrees with the market one
    """
    score: int = 0
    components: Dict[str, float] = field(default_factory=dict)
    label: str = ""
    reasons: List[str] = field(default_factory=list)


# --- events --------------------------------------------------------------
NEW_OFFER = "NEW_OFFER"
PRICE_DROP = "PRICE_DROP"
MARKET_SHIFT = "MARKET_SHIFT"
ANOMALY = "ANOMALY"

EVENT_LABEL = {
    NEW_OFFER: "новый лот",
    PRICE_DROP: "цена упала",
    MARKET_SHIFT: "сдвиг рынка",
    ANOMALY: "аномалия",
}

EVENT_EMOJI = {
    NEW_OFFER: "🆕",
    PRICE_DROP: "🔻",
    MARKET_SHIFT: "📉",
    ANOMALY: "☢️",
}


@dataclass
class Event:
    """Why we're telling you about something. Notifications are driven by
    events rather than by "is this row new", so a repriced lot and a shifted
    market are first-class reasons instead of edge cases in the dedup."""
    type: str
    detail: str = ""
    value: Optional[float] = None


@dataclass
class RateVerdict:
    """One offer scored against one reference rate. `deviation_pct` positive
    means the offer is cheaper than the reference (i.e. a real edge);
    negative means it's more expensive.

    `basis_units` is the volume the RUB figures are computed over, so that
    `gross_edge_rub` is comparable between a fixed 10 000 KZT Plati lot and
    a FunPay per-unit rate quote (see RateEngine.basis_units_for)."""
    mode: str                       # "fixed" or "market"
    reference_rate: float           # RUB per unit of currency being compared against
    basis_units: float              # units of currency the RUB numbers below cover
    actual_rub: float               # what you actually pay for `basis_units`
    expected_rub: float             # what `basis_units` "should" cost at reference_rate
    deviation_pct: float
    gross_edge_rub: float           # expected - actual. NOT profit: no fees modelled.
    roi_pct: float
    severity: str
    passed: bool = True             # cleared MIN_ROI_PERCENT / MIN_PROFIT_RUB
    blocked_reason: str = ""        # why it didn't pass, when it's not just "too small"
    # market mode only — how much the median can be trusted
    sample_size: int = 0            # listings behind the median, after seller capping
    seller_count: int = 0           # distinct sellers behind it — the number that matters
    spread_pct: float = 0.0
    confidence: str = ""            # "", "низкая", "средняя", "высокая"
    scope: str = ""                 # source name, or "__all__" for the pooled median
    self_excluded: bool = True      # median computed without this very lot
    # Concrete-lot economics. These are intentionally explicit so normalized
    # comparison metrics cannot be mistaken for the actual deal economics.
    denomination_kzt: Optional[float] = None
    price_rub: Optional[float] = None
    effective_rate: Optional[float] = None
    fair_price_rub: Optional[float] = None
    paid_equivalent_kzt: Optional[float] = None
    edge_kzt: Optional[float] = None
    normalized_price_10000_rub: Optional[float] = None
    normalized_fair_price_10000_rub: Optional[float] = None
    normalized_edge_10000_rub: Optional[float] = None


@dataclass
class Opportunity:
    """One offer, with up to two independent verdicts attached (fixed and
    market). One Opportunity == one lot == at most one notification, which
    is the whole reason the verdicts live inside it instead of the engine
    emitting a separate Opportunity per mode."""
    offer: Offer
    verdicts: List[RateVerdict] = field(default_factory=list)
    price_change: Optional[PriceChange] = None
    market_move: Optional[MarketMove] = None
    anomaly: AnomalyScore = field(default_factory=AnomalyScore)
    events: List[Event] = field(default_factory=list)
    flags: List[str] = field(default_factory=list)   # "illiquid", "unknown_stock", ...
    rank_score: float = 0.0    # composite ordering score, see analyzer.rank_score

    def verdict(self, mode: str) -> Optional[RateVerdict]:
        for v in self.verdicts:
            if v.mode == mode:
                return v
        return None

    @property
    def fixed(self) -> Optional[RateVerdict]:
        return self.verdict("fixed")

    @property
    def market(self) -> Optional[RateVerdict]:
        return self.verdict("market")

    @property
    def passing(self) -> List[RateVerdict]:
        return [v for v in self.verdicts if v.passed]

    @property
    def primary(self) -> RateVerdict:
        """The verdict used for ranking and for the notification headline:
        whichever passing verdict shows the largest ROI. Fixed wins ties,
        since your own rate is the more deliberate benchmark."""
        pool = self.passing or self.verdicts
        return max(pool, key=lambda v: (v.roi_pct, v.mode == "fixed"))

    @property
    def modes(self) -> List[str]:
        return [v.mode for v in self.passing]

    @property
    def event_types(self) -> List[str]:
        return [e.type for e in self.events]

    def has_event(self, event_type: str) -> bool:
        return any(e.type == event_type for e in self.events)

    @property
    def illiquid(self) -> bool:
        return "illiquid" in self.flags

    # convenience passthroughs so callers don't all have to reach into .primary
    @property
    def roi_pct(self) -> float:
        return self.primary.roi_pct

    @property
    def gross_edge_rub(self) -> float:
        return self.primary.gross_edge_rub

    @property
    def severity(self) -> str:
        return self.primary.severity
