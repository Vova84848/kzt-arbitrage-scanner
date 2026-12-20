from config import Config
from models import Offer
from core.analyzer import OfferAnalyzer


def test_fixed_extreme_signal_survives_without_market():
    cfg = Config(RATE_MODE="fixed", MIN_PROFIT_RUB=50, MIN_ROI_PERCENT=5,
                 MIN_MARKET_CONFIDENCE="средняя", MIN_STOCK_UNITS={"KZT": 1000})
    analyzer = OfferAnalyzer(cfg)
    offer = Offer(source="plati", item_id="1", url="x", seller="s", currency="KZT", price_rub=5, denomination=160, stock=None)
    result = analyzer.analyze([offer])
    assert len(result) == 1
    assert result[0].fixed is not None
    assert result[0].fixed.passed is True
    assert result[0].anomaly.score >= 60
    assert "аномалия" in result[0].anomaly.label

