import pytest

from conftest import fixed_offer
from core.rate_engine import RateEngine


def score(price, denomination, mode="fixed"):
    engine = RateEngine({"KZT": 0.18}, min_roi_pct=-100, min_gross_edge_rub=-10_000)
    offer = fixed_offer(price, denomination)
    if price <= 0 or not denomination:
        return engine.evaluate(offer, 0.18, mode)
    result = engine.scan([offer], mode=mode)
    return result[0].primary if result else engine.evaluate(offer, 0.18, mode)


def test_case_1_concrete_lot_math():
    v = score(20, 160)
    assert v.effective_rate == pytest.approx(0.125)
    assert v.fair_price_rub == pytest.approx(28.80)
    assert v.gross_edge_rub == pytest.approx(8.80)
    assert v.paid_equivalent_kzt == pytest.approx(111.111111, abs=1e-5)
    assert v.edge_kzt == pytest.approx(48.888889, abs=1e-5)
    assert v.roi_pct == pytest.approx(44.0)
    assert v.normalized_price_10000_rub == pytest.approx(1250)
    assert v.normalized_edge_10000_rub == pytest.approx(550)


def test_case_2_fair_lot():
    v = score(1800, 10_000)
    assert v.effective_rate == pytest.approx(0.18)
    assert v.gross_edge_rub == pytest.approx(0)
    assert v.roi_pct == pytest.approx(0)


def test_case_3_cheap_lot():
    v = score(1000, 10_000)
    assert v.effective_rate == pytest.approx(0.10)
    assert v.fair_price_rub == pytest.approx(1800)
    assert v.gross_edge_rub == pytest.approx(800)
    assert v.roi_pct == pytest.approx(80)
    assert v.normalized_price_10000_rub == pytest.approx(1000)
    assert v.normalized_edge_10000_rub == pytest.approx(800)


def test_case_4_expensive_lot_not_profitable():
    v = score(30, 160)
    assert v.gross_edge_rub == pytest.approx(-1.20)
    assert v.roi_pct == pytest.approx(-4.0)
    assert v.passed is False
    assert score(30, 160) is not None  # scored, but not an opportunity


def test_unknown_or_zero_denomination_is_unavailable():
    assert score(20, None) is None
    assert score(20, 0) is None


def test_non_positive_price_is_invalid():
    assert score(0, 160) is None
    assert score(-1, 160) is None


def test_normalized_value_does_not_change_concrete_edge():
    a = score(20, 160)
    b = score(1250, 10_000)
    assert a.gross_edge_rub == pytest.approx(8.8)
    assert b.gross_edge_rub == pytest.approx(550)
    assert a.normalized_edge_10000_rub == pytest.approx(550)
    assert b.normalized_edge_10000_rub == pytest.approx(550)


def test_case_5_rate_quote_uses_unit_basis():
    from conftest import rate_quote
    from core.rate_engine import RateEngine
    engine = RateEngine({"KZT": 0.18}, min_roi_pct=-100, min_gross_edge_rub=-10_000, unit_basis={"KZT": 10_000})
    offer = rate_quote(0.125, stock=20_000)
    v = engine.evaluate(offer, 0.18, "fixed")
    assert v is not None
    assert v.denomination_kzt is None
    assert v.basis_units == pytest.approx(10_000)
    assert v.actual_rub == pytest.approx(1250)
    assert v.expected_rub == pytest.approx(1800)
    assert v.gross_edge_rub == pytest.approx(550)
    assert v.roi_pct == pytest.approx(44)
    assert v.normalized_edge_10000_rub == pytest.approx(550)


def test_rate_quote_stock_caps_internal_basis():
    from conftest import rate_quote
    from core.rate_engine import RateEngine
    engine = RateEngine({"KZT": 0.18}, min_roi_pct=-100, min_gross_edge_rub=-10_000, unit_basis={"KZT": 10_000})
    v = engine.evaluate(rate_quote(0.125, stock=1000), 0.18, "fixed")
    assert v.basis_units == pytest.approx(1000)
    assert v.actual_rub == pytest.approx(125)
    assert v.gross_edge_rub == pytest.approx(55)


def test_extreme_fixed_signal_overrides_absolute_edge_floor():
    from core.rate_engine import RateEngine
    engine = RateEngine({"KZT": 0.18}, min_roi_pct=5, min_gross_edge_rub=50,
                        anomaly_override_roi_pct=300, anomaly_override_deviation_pct=40)
    v = engine.evaluate(fixed_offer(5, 160), 0.18, "fixed")
    assert v is not None
    assert v.passed is True
    assert "override" in v.blocked_reason


def test_rate_quote_without_rate_is_unavailable():
    from core.rate_engine import RateEngine
    from models import Offer
    engine = RateEngine({"KZT": 0.18})
    offer = Offer(source="funpay", item_id="x", url="x", seller="s", currency="KZT", price_rub=0, denomination=None)
    assert engine.evaluate(offer, 0.18, "fixed") is None


def test_market_median_excludes_self_and_caps_sellers():
    from conftest import rate_quote
    from core.rate_engine import RateEngine
    offers = [
        rate_quote(0.10, "a1", "A"), rate_quote(0.11, "a2", "A"), rate_quote(0.12, "a3", "A"),
        rate_quote(0.18, "b1", "B"), rate_quote(0.19, "c1", "C"), rate_quote(0.20, "d1", "D"),
    ]
    engine = RateEngine({"KZT": 0.18}, min_market_sample=5, min_market_sellers=3, max_lots_per_seller=2, outlier_trim_fraction=0)
    engine.build_samples(offers)
    stat = engine.stat_for(offers[0])
    assert stat is not None
    assert stat.self_excluded is True
    assert stat.seller_count == 4
    assert stat.sample_size == 5
    assert stat.median == pytest.approx(0.18)


def test_market_never_crosses_product_kind():
    from conftest import fixed_offer, rate_quote
    from core.rate_engine import RateEngine
    offers = [
        rate_quote(0.18, "r1", "A"), rate_quote(0.19, "r2", "B"), rate_quote(0.20, "r3", "C"), rate_quote(0.21, "r4", "H"),
        fixed_offer(18, 100, "f1", "D"), fixed_offer(19, 100, "f2", "E"), fixed_offer(20, 100, "f3", "F"), fixed_offer(21, 100, "f4", "G"),
    ]
    engine = RateEngine({"KZT": 0.18}, min_market_sample=3, min_market_sellers=3, allow_pooled_fallback=True, outlier_trim_fraction=0)
    engine.build_samples(offers)
    fixed_stat = engine.stat_for(offers[4])
    quote_stat = engine.stat_for(offers[0])
    assert fixed_stat is not None and fixed_stat.kind == "fixed_lot"
    assert quote_stat is not None and quote_stat.kind == "rate_quote"

