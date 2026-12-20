"""Rate engine: turns raw offers into scored opportunities.

Pipeline, with no fees modelled anywhere (deliberately — see models.py):

    lot price -> KZT denomination -> reference rate -> expected value
    -> gross edge -> ROI -> market comparison -> anomaly -> ranking

Two independent comparisons, matching the two questions that actually
matter for arbitrage-hunting:

- "fixed"  — how does this offer compare to a rate *I* decided is fair
             (config.RATE_PROFILES)? Good when you have a target and want
             to know who's beating it.
- "market" — how does this offer compare to what everyone else is charging
             *right now*? Good for catching a seller's pricing mistake even
             if your fixed rate is stale.

Both verdicts land on the *same* Opportunity, so one lot produces at most
one notification no matter how many modes fire.

Three properties of the market median that took a bug each to learn:

1. It is scoped to ONE PRODUCT KIND. A Plati fixed-denomination lot and a
   FunPay per-unit rate quote are different products with different delivery
   risk and different price formation. The old pooled fallback let a thin
   Plati catalog be scored against a median made almost entirely of FunPay
   quotes, which is not a comparison, it's a category error. Fallback now
   only ever goes per-source -> same-kind pooled, never across kinds.

2. It EXCLUDES THE LOT BEING SCORED. Otherwise every offer is partly
   compared against itself, which drags the median toward the very lot under
   test and systematically understates how unusual it is. Worst on small
   samples, which is exactly where we care.

3. It CAPS ONE SELLER'S CONTRIBUTION. A vendor listing 30 near-identical
   lots would otherwise *be* the market, and would then be measured against
   a median they authored — so they can never look like an outlier, and
   everyone else looks like one.
"""
import bisect
import statistics
import logging
import weakref
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Tuple, Any

from models import (
    Offer, Opportunity, RateVerdict, RATE_QUOTE, FIXED_LOT, KIND_LABEL,
)

logger = logging.getLogger(__name__)

POOLED = "__all__"

# (lower bound, upper bound, label) on the absolute deviation from the
# reference rate. Mirrors the "0-5% normal ... 40%+ check manually" bands
# from the design discussion — a huge discount is a signal to look closer,
# not an auto-buy.
SEVERITY_BANDS = [
    (0.00, 0.05, "обычное"),
    (0.05, 0.10, "интересно"),
    (0.10, 0.20, "выгодно"),
    (0.20, 0.40, "очень выгодно"),
    (0.40, float("inf"), "проверить вручную"),
]

# Confidence is a function of DISTINCT SELLERS, not listing count: five lots
# from one vendor tell you about one vendor's pricing, not about a market.
CONFIDENCE_BANDS = [
    (6, "высокая"),
    (3, "средняя"),
    (0, "низкая"),
]


def classify_deviation(abs_deviation_fraction: float) -> str:
    for lo, hi, label in SEVERITY_BANDS:
        if lo <= abs_deviation_fraction < hi:
            return label
    return SEVERITY_BANDS[-1][2]


def classify_confidence(seller_count: int) -> str:
    for threshold, label in CONFIDENCE_BANDS:
        if seller_count >= threshold:
            return label
    return "низкая"


@dataclass(frozen=True)
class RateEntry:
    """One listing's contribution to a median."""
    rate: float
    seller_key: str
    uid: str


@dataclass
class MarketStat:
    """Median rate for one (currency, kind, scope) triple.

    `scope` is either POOLED (all sources of this kind) or a source name.
    `sample_size` and `seller_count` describe the sample *actually used* —
    after liquidity exclusion, after per-seller capping, and after removing
    the lot being scored."""
    currency: str
    kind: str
    scope: str
    median: float
    sample_size: int
    seller_count: int
    spread_pct: float          # (p75-p25)/median — how tight the market is
    confidence: str
    self_excluded: bool = True

    @property
    def per_source(self) -> bool:
        return self.scope != POOLED

    @property
    def key(self) -> str:
        return f"{self.currency}|{self.kind}|{self.scope}"

    @property
    def label(self) -> str:
        where = "все площадки" if self.scope == POOLED else self.scope
        return f"{where} / {KIND_LABEL.get(self.kind, self.kind)}"


_CAPPED_CACHE: Dict[int, Tuple[Any, ...]] = {}
_STAT_CACHE: Dict[int, Tuple[Any, ...]] = {}


@dataclass
class MarketSample:
    """The raw pool of rates for one (currency, kind, scope), from which a
    MarketStat is computed on demand — once for the market-wide figure, and
    once per lot with that lot removed."""
    currency: str
    kind: str
    scope: str
    entries: List[RateEntry] = field(default_factory=list)
    max_lots_per_seller: int = 3
    outlier_trim_fraction: float = 0.1

    def add(self, entry: RateEntry) -> None:
        self.entries.append(entry)

    def _capped(self, exclude_uid: Optional[str] = None) -> List[RateEntry]:
        """Per-seller cap, applied AFTER removing `exclude_uid`.

        Order matters: capping first and excluding second could drop a
        seller's entry that the cap had already kept, leaving the sample
        smaller than the cap intended. When a seller is over the cap we keep
        a centred slice of their rates rather than their cheapest — keeping
        the cheapest would drag every median down and make genuinely
        underpriced lots look normal."""
        entries = self.entries
        n = len(entries)
        cap = max(1, self.max_lots_per_seller)
        fp = (id(entries), n, cap, entries[0] if n else None, entries[-1] if n else None)

        key = id(self)
        cache = _CAPPED_CACHE.get(key)
        if cache is None or cache[0] != fp:
            by_seller: Dict[str, List[RateEntry]] = {}
            by_seller_idx: Dict[str, List[int]] = {}
            uid_sellers: Dict[str, List[str]] = {}
            for pos, e in enumerate(entries):
                sk = e.seller_key
                lst = by_seller.get(sk)
                if lst is None:
                    by_seller[sk] = [e]
                    by_seller_idx[sk] = [pos]
                else:
                    lst.append(e)
                    by_seller_idx[sk].append(pos)
                u_lst = uid_sellers.get(e.uid)
                if u_lst is None:
                    uid_sellers[e.uid] = [sk]
                elif sk not in u_lst:
                    u_lst.append(sk)

            seller_sorted: Dict[str, List[RateEntry]] = {}
            seller_kept: Dict[str, List[RateEntry]] = {}
            seller_span: Dict[str, Tuple[int, int]] = {}
            seller_first_pos: Dict[str, int] = {}
            base_kept: List[RateEntry] = []
            for sk, raw in by_seller.items():
                offset = len(base_kept)
                seller_first_pos[sk] = by_seller_idx[sk][0]
                if len(raw) <= cap:
                    kept = raw
                    seller_sorted[sk] = raw
                else:
                    ordered = sorted(raw, key=lambda e: e.rate)
                    seller_sorted[sk] = ordered
                    start = (len(ordered) - cap) // 2
                    kept = ordered[start:start + cap]
                seller_kept[sk] = kept
                base_kept.extend(kept)
                seller_span[sk] = (offset, len(base_kept))

            cache = (
                fp, by_seller, by_seller_idx, seller_first_pos,
                seller_sorted, seller_kept, seller_span, uid_sellers, base_kept,
            )
            if key not in _CAPPED_CACHE:
                weakref.finalize(self, _CAPPED_CACHE.pop, key, None)
            _CAPPED_CACHE[key] = cache

        (
            _fp, by_seller, by_seller_idx, seller_first_pos,
            seller_sorted, seller_kept, seller_span, uid_sellers, base_kept,
        ) = cache

        if exclude_uid is None:
            return list(base_kept)

        affected = uid_sellers.get(exclude_uid)
        if not affected:
            return list(base_kept)

        if len(affected) == 1:
            sk = affected[0]
            raw = by_seller[sk]
            order_unchanged = raw[0].uid != exclude_uid or len(raw) == 1
            if len(raw) <= cap:
                new_slice = [e for e in raw if e.uid != exclude_uid]
            else:
                filtered = [e for e in seller_sorted[sk] if e.uid != exclude_uid]
                if len(filtered) <= cap:
                    new_slice = [e for e in raw if e.uid != exclude_uid]
                else:
                    start = (len(filtered) - cap) // 2
                    new_slice = filtered[start:start + cap]

            if order_unchanged:
                if new_slice == seller_kept[sk]:
                    return list(base_kept)
                lo, hi = seller_span[sk]
                return base_kept[:lo] + new_slice + base_kept[hi:]

            # First entry of `sk` was excluded and `sk` still has remaining entries:
            # find its new first occurrence index and place `new_slice` at exact dict order.
            if not new_slice:
                lo, hi = seller_span[sk]
                return base_kept[:lo] + base_kept[hi:]
            new_first_pos = next(
                p for p, e in zip(by_seller_idx[sk], raw) if e.uid != exclude_uid
            )
            lo, hi = seller_span[sk]
            without_sk = base_kept[:lo] + base_kept[hi:]
            # Find where `sk` now inserts relative to remaining sellers.
            insert_at = len(without_sk)
            removed_len = hi - lo
            for other_sk, other_pos in seller_first_pos.items():
                if other_sk == sk:
                    continue
                if other_pos > new_first_pos:
                    other_lo = seller_span[other_sk][0]
                    insert_at = other_lo - removed_len if other_lo > lo else other_lo
                    break
            return without_sk[:insert_at] + new_slice + without_sk[insert_at:]

        affected_set = set(affected)
        ordered_sellers: List[Tuple[int, str, List[RateEntry]]] = []
        for sk, raw in by_seller.items():
            if sk in affected_set:
                rem = [(p, e) for p, e in zip(by_seller_idx[sk], raw) if e.uid != exclude_uid]
                if not rem:
                    continue
                first_p = rem[0][0]
                if len(rem) <= cap:
                    sl = [e for _, e in rem]
                else:
                    filtered = [e for e in seller_sorted[sk] if e.uid != exclude_uid]
                    start = (len(filtered) - cap) // 2
                    sl = filtered[start:start + cap]
                ordered_sellers.append((first_p, sk, sl))
            else:
                ordered_sellers.append((seller_first_pos[sk], sk, seller_kept[sk]))
        ordered_sellers.sort(key=lambda t: t[0])
        out: List[RateEntry] = []
        for _, _, sl in ordered_sellers:
            out.extend(sl)
        return out

    def stat(self, exclude_uid: Optional[str] = None) -> Optional[MarketStat]:
        entries = self.entries
        n = len(entries)
        if not n:
            return None
        cap = max(1, self.max_lots_per_seller)
        fp = (id(entries), n, cap, entries[0], entries[-1])

        key = id(self)
        sc = _STAT_CACHE.get(key)
        if sc is None or sc[0] != fp:
            base_entries = self._capped(None)
            cc = _CAPPED_CACHE.get(key)
            if cc is not None and cc[0] == fp:
                (
                    _cfp, by_seller, _by_seller_idx, _seller_first_pos,
                    seller_sorted, seller_kept, _seller_span, uid_sellers, _base_kept,
                ) = cc
            else:
                by_seller = {}
                uid_sellers = {}
                for e in entries:
                    by_seller.setdefault(e.seller_key, []).append(e)
                    u_lst = uid_sellers.setdefault(e.uid, [])
                    if e.seller_key not in u_lst:
                        u_lst.append(e.seller_key)
                seller_sorted = {sk: (raw if len(raw) <= cap else sorted(raw, key=lambda e: e.rate)) for sk, raw in by_seller.items()}
                seller_kept = {
                    sk: (raw if len(raw) <= cap else seller_sorted[sk][(len(raw) - cap) // 2:(len(raw) - cap) // 2 + cap])
                    for sk, raw in by_seller.items()
                }
            base_rates = sorted(e.rate for e in base_entries)
            base_seller_count = len(by_seller)
            sc = (fp, by_seller, seller_sorted, seller_kept, uid_sellers, base_rates, base_seller_count)
            if key not in _STAT_CACHE:
                weakref.finalize(self, _STAT_CACHE.pop, key, None)
            _STAT_CACHE[key] = sc

        _fp, by_seller, seller_sorted, seller_kept, uid_sellers, base_rates, base_seller_count = sc
        affected = uid_sellers.get(exclude_uid) if exclude_uid is not None else None

        if not affected:
            rates = base_rates
            seller_count = base_seller_count
        else:
            rates = None
            seller_count = base_seller_count
            for sk in affected:
                raw = by_seller[sk]
                old_slice = seller_kept[sk]
                if len(raw) <= cap:
                    new_slice = [e for e in raw if e.uid != exclude_uid]
                else:
                    filtered = [e for e in seller_sorted[sk] if e.uid != exclude_uid]
                    if len(filtered) <= cap:
                        new_slice = filtered
                    else:
                        start = (len(filtered) - cap) // 2
                        new_slice = filtered[start:start + cap]
                if not new_slice:
                    seller_count -= 1
                if new_slice == old_slice:
                    continue
                if rates is None:
                    rates = base_rates.copy()
                for e in old_slice:
                    pos = bisect.bisect_left(rates, e.rate)
                    del rates[pos]
                for e in new_slice:
                    bisect.insort(rates, e.rate)
            if rates is None:
                rates = base_rates

        n_rates = len(rates)
        if not n_rates:
            return None

        trim = max(1, int(n_rates * self.outlier_trim_fraction))
        core = rates[trim:-trim] if n_rates > 2 * trim else rates
        nc = len(core)
        mid = nc // 2
        median = core[mid] if (nc & 1) else (core[mid - 1] + core[mid]) / 2
        if median <= 0:
            return None

        if nc >= 4:
            m = nc + 1
            j1 = m // 4
            d1 = m - j1 * 4
            q1 = core[0] if j1 < 1 else (core[-1] if j1 >= nc else (core[j1 - 1] * (4 - d1) + core[j1] * d1) / 4)
            m3 = 3 * m
            j3 = m3 // 4
            d3 = m3 - j3 * 4
            q3 = core[0] if j3 < 1 else (core[-1] if j3 >= nc else (core[j3 - 1] * (4 - d3) + core[j3] * d3) / 4)
            spread_pct = (q3 - q1) / median * 100
        else:
            spread_pct = (core[-1] - core[0]) / median * 100

        return MarketStat(
            currency=self.currency,
            kind=self.kind,
            scope=self.scope,
            median=median,
            sample_size=n_rates,
            seller_count=seller_count,
            spread_pct=round(spread_pct, 2),
            confidence=classify_confidence(seller_count),
            self_excluded=exclude_uid is not None,
        )


class RateEngine:
    def __init__(self, rate_profiles: Dict[str, float], min_roi_pct: float = 5.0,
                 min_gross_edge_rub: float = 0.0, outlier_trim_fraction: float = 0.1,
                 market_scope: str = "per_source", min_market_sample: int = 5,
                 min_market_sellers: int = 3, max_lots_per_seller: int = 3,
                 allow_pooled_fallback: bool = True,
                 unit_basis: Dict[str, float] = None,
                 anomaly_override_roi_pct: float = 300.0,
                 anomaly_override_deviation_pct: float = 40.0):
        self.rate_profiles = rate_profiles
        self.min_roi_pct = min_roi_pct
        self.min_gross_edge_rub = min_gross_edge_rub
        self.outlier_trim_fraction = outlier_trim_fraction
        # "per_source" — compare a lot against other lots on the same site,
        #                falling back to the same-KIND pooled median when
        #                that site alone doesn't have enough listings.
        # "pooled"     — one median per (currency, kind) across all sources.
        self.market_scope = market_scope
        self.min_market_sample = min_market_sample
        self.min_market_sellers = min_market_sellers
        self.max_lots_per_seller = max_lots_per_seller
        self.allow_pooled_fallback = allow_pooled_fallback
        # For per-unit rate quotes (FunPay/GGsel) there is no lot size, so
        # gross edge per 1 KZT is a meaningless fraction of a kopeck. Score
        # them over a realistic purchase volume instead, per currency.
        self.unit_basis = unit_basis or {}
        self.anomaly_override_roi_pct = anomaly_override_roi_pct
        self.anomaly_override_deviation_pct = anomaly_override_deviation_pct
        self._samples: Dict[Tuple[str, str, str], MarketSample] = {}

    # ---------- market statistics ----------

    def build_samples(self, offers: List[Offer]) -> Dict[Tuple[str, str, str], MarketSample]:
        """Group eligible offers into (currency, kind, scope) pools.

        `offers` must already have illiquid listings removed by the analyzer:
        a dead lot with 12 KZT in stock is not a price anyone can transact
        at, so it must not move the reference rate."""
        samples: Dict[Tuple[str, str, str], MarketSample] = {}

        def pool(currency: str, kind: str, scope: str) -> MarketSample:
            key = (currency, kind, scope)
            if key not in samples:
                samples[key] = MarketSample(
                    currency=currency, kind=kind, scope=scope,
                    max_lots_per_seller=self.max_lots_per_seller,
                    outlier_trim_fraction=self.outlier_trim_fraction,
                )
            return samples[key]

        for o in offers:
            r = o.rate
            if r is None or r <= 0:
                continue
            entry = RateEntry(rate=r, seller_key=o.seller_key, uid=o.unique_id)
            pool(o.currency, o.kind, POOLED).add(entry)
            pool(o.currency, o.kind, o.source).add(entry)

        self._samples = samples
        for (currency, kind, scope), sample in sorted(samples.items()):
            stat = sample.stat()
            if not stat:
                continue
            logger.info(
                "market: %s/%s/%s median=%.4f n=%d sellers=%d spread=%.1f%% conf=%s",
                currency, kind, scope, stat.median, stat.sample_size,
                stat.seller_count, stat.spread_pct, stat.confidence,
            )
        return samples

    # kept as an alias so existing callers/tests reading "stats" still work
    def market_stats(self, offers: List[Offer]) -> Dict[Tuple[str, str, str], MarketStat]:
        samples = self.build_samples(offers)
        return {k: s.stat() for k, s in samples.items() if s.stat()}

    def _usable(self, stat: Optional[MarketStat]) -> bool:
        """Enough listings AND enough independent sellers. Both thresholds
        are checked against the post-capping, post-exclusion sample, so they
        describe the numbers the median was actually built from."""
        if stat is None:
            return False
        return (
            stat.sample_size >= self.min_market_sample
            and stat.seller_count >= self.min_market_sellers
        )

    def stat_for(self, offer: Offer) -> Optional[MarketStat]:
        """The median this offer should be scored against: same currency,
        same product kind, this lot removed.

        Fallback ladder, which never leaves the product kind:
            per-source (minus self) -> same-kind pooled (minus self)
        """
        uid = offer.unique_id
        if self.market_scope == "per_source":
            sample = self._samples.get((offer.currency, offer.kind, offer.source))
            if sample:
                stat = sample.stat(exclude_uid=uid)
                if self._usable(stat):
                    return stat
            if not self.allow_pooled_fallback:
                return None

        pooled = self._samples.get((offer.currency, offer.kind, POOLED))
        if not pooled:
            return None
        stat = pooled.stat(exclude_uid=uid)
        return stat if self._usable(stat) else None

    def market_stat_snapshot(self) -> Dict[str, MarketStat]:
        """Full-sample stats (no lot excluded), keyed by MarketStat.key —
        what MarketTracker persists to detect market-level shifts."""
        out: Dict[str, MarketStat] = {}
        for sample in self._samples.values():
            stat = sample.stat()
            if stat and self._usable(stat):
                out[stat.key] = stat
        return out

    # ---------- scoring ----------

    def basis_units_for(self, offer: Offer) -> float:
        """Volume the RUB figures are computed over. A fixed lot is scored
        over its own denomination; a per-unit rate quote is scored over
        UNIT_BASIS units (capped by the seller's stock when known), so
        `gross_edge_rub` means the same thing across sources and
        MIN_PROFIT_RUB is a comparable filter."""
        if offer.denomination:
            return offer.denomination
        basis = self.unit_basis.get(offer.currency, 1.0)
        if offer.stock and offer.stock > 0:
            basis = min(basis, offer.stock)
        return basis or 1.0

    def evaluate(self, offer: Offer, reference_rate: Optional[float], mode: str,
                 stat: Optional[MarketStat] = None) -> Optional[RateVerdict]:
        if reference_rate is None or reference_rate <= 0:
            return None
        # FIXED_LOT: use the real denomination and real asking price.
        # RATE_QUOTE: the source already gives RUB/KZT; use UNIT_BASIS only
        # as an internal comparison volume, never as a fake denomination.
        if offer.kind == FIXED_LOT:
            denomination = offer.denomination
            price_rub = offer.price_rub
            if denomination is None or denomination <= 0 or price_rub <= 0:
                return None
            rate = price_rub / denomination
            units = denomination
            actual_rub = price_rub
        else:
            rate = offer.rate
            if rate is None or rate <= 0:
                return None
            units = self.basis_units_for(offer)
            if units <= 0:
                return None
            actual_rub = rate * units
            price_rub = actual_rub
            denomination = None

        expected_rub = units * reference_rate
        if expected_rub <= 0 or actual_rub <= 0:
            return None

        deviation_pct = (1 - rate / reference_rate) * 100
        gross_edge_rub = expected_rub - actual_rub
        roi_pct = gross_edge_rub / actual_rub * 100
        paid_equivalent_kzt = actual_rub / reference_rate
        edge_kzt = units - paid_equivalent_kzt
        normalized_price = rate * 10_000
        normalized_fair = reference_rate * 10_000
        normalized_edge = normalized_fair - normalized_price

        blocked = ""
        if deviation_pct <= 0:
            blocked = "дороже эталона"
        elif roi_pct < self.min_roi_pct:
            blocked = f"ROI ниже {self.min_roi_pct:g}%"
        elif gross_edge_rub < self.min_gross_edge_rub:
            blocked = f"край ниже {self.min_gross_edge_rub:g} ₽"

        # Extreme FIXED signals are worth surfacing even when the absolute
        # edge is below MIN_PROFIT_RUB. This is an anomaly override, not a
        # claim that the deal is profitable after fees. RATE_QUOTE gets the
        # same reference math but is not given this override by default.
        override = (
            mode == "fixed"
            and offer.kind == FIXED_LOT
            and deviation_pct >= self.anomaly_override_deviation_pct
            and roi_pct >= self.anomaly_override_roi_pct
        )
        if blocked and override:
            blocked = "аномалия: override фильтра (экстремальное отклонение)"

        return RateVerdict(
            mode=mode,
            reference_rate=reference_rate,
            basis_units=units,
            actual_rub=round(actual_rub, 2),
            expected_rub=round(expected_rub, 2),
            deviation_pct=round(deviation_pct, 2),
            denomination_kzt=round(denomination, 6) if denomination is not None else None,
            price_rub=round(price_rub, 2),
            effective_rate=round(rate, 8),
            fair_price_rub=round(expected_rub, 2),
            paid_equivalent_kzt=round(paid_equivalent_kzt, 6),
            edge_kzt=round(edge_kzt, 6),
            normalized_price_10000_rub=round(normalized_price, 2),
            normalized_fair_price_10000_rub=round(normalized_fair, 2),
            normalized_edge_10000_rub=round(normalized_edge, 2),
            gross_edge_rub=round(gross_edge_rub, 2),
            roi_pct=round(roi_pct, 2),
            severity=classify_deviation(abs(deviation_pct) / 100),
            passed=(not blocked) or override,
            blocked_reason=blocked,
            sample_size=stat.sample_size if stat else 0,
            seller_count=stat.seller_count if stat else 0,
            spread_pct=stat.spread_pct if stat else 0.0,
            confidence=stat.confidence if stat else "",
            scope=stat.scope if stat else "",
            self_excluded=stat.self_excluded if stat else True,
        )

    def scan(self, offers: List[Offer], mode: str = "both",
             market_offers: Optional[List[Offer]] = None) -> List[Opportunity]:
        """One Opportunity per offer that passes in at least one mode, with
        both verdicts attached. The old code appended one Opportunity per
        mode — that's how a single lot ended up sending two notifications.

        `market_offers` is the (liquidity-filtered) population the medians
        are built from. `offers` is what gets scored, and may legitimately
        be larger: illiquid lots are excluded from the median but still
        scored, because low stock is a liquidity flag, not a price signal.
        """
        if mode in ("market", "both"):
            self.build_samples(market_offers if market_offers is not None else offers)
        else:
            self._samples = {}

        opportunities: List[Opportunity] = []
        for offer in offers:
            verdicts: List[RateVerdict] = []

            if mode in ("fixed", "both"):
                v = self.evaluate(offer, self.rate_profiles.get(offer.currency), "fixed")
                if v:
                    verdicts.append(v)

            if mode in ("market", "both"):
                stat = self.stat_for(offer)
                if stat:
                    v = self.evaluate(offer, stat.median, "market", stat)
                    if v:
                        verdicts.append(v)

            if any(v.passed for v in verdicts):
                opportunities.append(Opportunity(offer=offer, verdicts=verdicts))

        return opportunities
