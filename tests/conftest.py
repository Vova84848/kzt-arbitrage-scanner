from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from models import Offer  # noqa: E402


def fixed_lot(price: float, denomination: Optional[float] = 160, *, item_id: str = "1") -> Offer:
    return Offer(
        source="plati", item_id=item_id, url=f"https://example.test/{item_id}",
        seller="seller", currency="KZT", price_rub=price,
        denomination=denomination,
    )


@pytest.fixture
def engine():
    from core.rate_engine import RateEngine
    return RateEngine({"KZT": 0.18}, min_roi_pct=-100.0, min_gross_edge_rub=0.0)


@pytest.fixture
def reference_rate():
    return 0.18


def rate_quote(rate=0.125, item_id="rq1", seller="seller", stock=None, source="funpay"):
    return Offer(
        source=source, item_id=item_id, url=f"https://example.test/{item_id}",
        seller=seller, currency="KZT", price_rub=rate, denomination=None,
        effective_rate=rate, stock=stock, description="rate quote",
    )


def spread(rates, sellers=None, source="funpay"):
    sellers = sellers or [f"seller{i}" for i in range(len(rates))]
    return [rate_quote(rate, item_id=f"rq{i}", seller=sellers[i], source=source)
            for i, rate in enumerate(rates)]


def fixed_offer(price, denomination, item_id="1", seller="seller"):
    return Offer(
        source="plati", item_id=item_id, url=f"https://example.test/{item_id}",
        seller=seller, currency="KZT", price_rub=price, denomination=denomination,
    )
