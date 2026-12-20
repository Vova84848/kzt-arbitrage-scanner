from config import Config
from core.notifier import TelegramNotifier
from core.verifier import verify_opportunities
from models import Offer, Opportunity, RateVerdict, Event, NEW_OFFER
from sources.base import BaseSource, VerificationResult


class _DummySource(BaseSource):
    def __init__(self, name: str, result: VerificationResult):
        super().__init__(name, {})
        self._result = result

    def fetch(self):
        return []

    def verify_offer(self, offer: Offer) -> VerificationResult:
        return self._result


def _make_opp(source="ggsel", item_id="12345", url="https://ggsel.net/en/catalog/product/12345"):
    offer = Offer(
        source=source,
        item_id=item_id,
        url=url,
        seller="ExampleSeller",
        currency="KZT",
        price_rub=0.17,
        effective_rate=0.17,
        denomination=None,
        stock=25000.0,
        description="Пополнение Steam KZT",
    )
    verdict = RateVerdict(
        mode="fixed",
        reference_rate=0.18,
        basis_units=10000.0,
        actual_rub=1700.0,
        expected_rub=1800.0,
        deviation_pct=5.56,
        gross_edge_rub=100.0,
        roi_pct=5.88,
        severity="выгодно",
        passed=True,
    )
    return Opportunity(
        offer=offer,
        verdicts=[verdict],
        events=[Event(NEW_OFFER, "впервые прошёл фильтры")],
    )


def test_notifier_formats_clean_arbitrage_card():
    notifier = TelegramNotifier(Config())
    msg = notifier.format_opportunity(_make_opp())
    assert "Найдена возможность" in msg
    assert "Выгодно" in msg
    assert "Пополнение Steam KZT" in msg
    assert "GGsel" in msg
    assert "ExampleSeller" in msg
    assert "1 700 ₽" in msg
    assert "10 000 KZT" in msg
    assert "0,17 ₽" in msg
    assert "0,18 ₽" in msg
    assert "+100 ₽" in msg
    assert "Условный валовой край, без комиссий" in msg
    assert "https://ggsel.net/en/catalog/product/12345" in msg


def test_verifier_drops_dead_and_flags_unverified():
    alive_opp = _make_opp("funpay", "1", "https://funpay.com/lots/offer?id=1")
    dead_opp = _make_opp("plati", "2", "https://plati.market/itm/2")
    unver_opp = _make_opp("ggsel", "3", "https://ggsel.net/en/catalog/product/3")

    sources = {
        "funpay": _DummySource("funpay", VerificationResult(True, "ok")),
        "plati": _DummySource("plati", VerificationResult(False, "404")),
        "ggsel": _DummySource("ggsel", VerificationResult(None, "waf")),
    }

    res = verify_opportunities([alive_opp, dead_opp, unver_opp], sources, strict=False)
    assert [o.offer.item_id for o in res] == ["1", "3"]
    assert "unverified" in unver_opp.flags

    res_strict = verify_opportunities([alive_opp, dead_opp, unver_opp], sources, strict=True)
    assert [o.offer.item_id for o in res_strict] == ["1"]
