"""Regression tests covering every bug found during the code audit."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from api_anything.result import Result

from config import Config
from core.dispatcher import NotificationGate
from core.market_tracker import MarketTracker
from core.notifier import TelegramNotifier
from core.price_tracker import PriceTracker
from core.rate_engine import MarketStat
from core.source_health import SourceHealth
from core.storage import Storage
from models import Offer, Opportunity, RateVerdict
from sources.funpay import FunPaySource
from sources.plati import PlatiSource
from utils.api_anything_bridge import ApiAnythingBridge
from utils.extractors import extract_denomination, html_escape

ROOT = Path(__file__).resolve().parent.parent


def test_market_tracker_preserves_last_alert_so_cooldown_works():
    tracker = MarketTracker({}, shift_pct=2.0)
    gate = NotificationGate({}, market_cooldown_minutes=60)
    t0 = datetime(2026, 12, 19, 12, 0, 0)

    def _stat(median: float) -> MarketStat:
        return MarketStat("KZT", "rate_quote", "funpay", median, 20, 15, 5.0, "высокая")

    tracker.apply({"KZT|rate_quote|funpay": _stat(0.20)})
    moves2 = tracker.apply({"KZT|rate_quote|funpay": _stat(0.19)})
    assert len(gate.market_alerts(moves2, tracker, now=t0)) == 1

    # 5 minutes later (inside 60-min cooldown) -> suppressed!
    moves3 = tracker.apply({"KZT|rate_quote|funpay": _stat(0.18)})
    assert "last_alert" in tracker.state["KZT|rate_quote|funpay"]
    assert gate.market_alerts(moves3, tracker, now=t0 + timedelta(minutes=5)) == []

    # 65 minutes later (past cooldown) -> fires again!
    moves4 = tracker.apply({"KZT|rate_quote|funpay": _stat(0.17)})
    assert len(gate.market_alerts(moves4, tracker, now=t0 + timedelta(minutes=65))) == 1


def test_ggsel_embedded_regex_skips_menu_and_matches_products_block():
    spec = json.loads((ROOT / "api_anything_sites" / "ggsel.json").read_text(encoding="utf-8"))
    op = next(o for o in spec["operations"] if o["name"] == "listCatalog")
    pattern = op["response"]["embedded"]["regex"]

    sample_html = (
        '<script>window["__RQ_R_abc"]=[];window["__RQ_R_abc"].push({"queries":[{"state":{"data":[{"slug":"/catalog/games"}]}}]});</script>'
        '<script>window["__RQ_R_abc"].push({"queries":[{"state":{"data":[{"id_goods":123,"unit_name":"KZT","price_wmr_for_one":0.17}]}}]});</script>'
    )
    m = re.search(pattern, sample_html)
    assert m is not None
    matched_slice = sample_html[m.start(1):m.start(1) + 90]
    assert "id_goods" in matched_slice
    assert "/catalog/games" not in matched_slice


def test_plati_verify_returns_false_for_deleted_product(monkeypatch):
    source = PlatiSource({"currency": "KZT"}, delay=0)

    class _FakeResp:
        status_code = 200
        def json(self):
            return {"retval": -1, "retdesc": "Товар не найден"}

    monkeypatch.setattr(source.client, "get_raw", lambda *a, **kw: _FakeResp())
    offer = Offer(source="plati", item_id="999999999", url="https://plati.market/itm/999999999",
                  seller="Ghost", currency="KZT", price_rub=0.17, effective_rate=0.17)
    res = source.verify_offer(offer)
    assert res.exists is False


def test_html_escape_escapes_double_quotes_in_href():
    assert "&quot;" in html_escape('https://example.com/?q="test"')
    notifier = TelegramNotifier(Config())
    offer = Offer(source="funpay", item_id="1", url='https://funpay.com/lots/offer?id=1&x="bad"',
                  seller="S", currency="KZT", price_rub=0.17, effective_rate=0.17)
    v = RateVerdict("fixed", 0.18, 10000, 1700, 1800, 5.56, 100, 5.88, "выгодно", True)
    msg = notifier.format_opportunity(Opportunity(offer=offer, verdicts=[v]))
    assert 'href="https://funpay.com/lots/offer?id=1&amp;x=&quot;bad&quot;"' in msg


def test_extract_denomination_handles_large_numbers_tg_and_rejects_ranges():
    assert extract_denomination("Пополнение 1 000 000 KZT", "KZT") == 1_000_000.0
    assert extract_denomination("Пополнение 5000 тг", "KZT") == 5000.0
    assert extract_denomination("Пополнение 5KZT", "KZT") == 5.0
    assert extract_denomination("Пополнение Steam 1000-5000 KZT", "KZT") is None
    assert extract_denomination("Пополнение от 1000 до 5000 тенге", "KZT") is None


def test_price_drop_during_cooldown_fires_after_cooldown_expires():
    tracker = PriceTracker({}, min_change_pct=1.0)
    t0 = datetime(2026, 12, 19, 12, 0, 0)
    seen = {}
    gate = NotificationGate(seen, cooldown_minutes=180, renotify_on_drop_pct=3.0)

    def _make_offer(rate: float) -> Offer:
        return Offer(source="funpay", item_id="42", url="https://funpay.com/lots/offer?id=42",
                     seller="S", currency="KZT", price_rub=rate, effective_rate=rate, stock=10000)

    def _to_opp(offer: Offer, pc) -> Opportunity:
        v = RateVerdict("fixed", 0.18, 10000, offer.rate * 10000, 1800, 5.5, 100, 5.8, "выгодно", True)
        opp = Opportunity(offer=offer, verdicts=[v], price_change=pc)
        opp.events = gate.build_events(opp)
        return opp

    # Scan 1: notified at 0.170
    o1 = _make_offer(0.170)
    c1 = tracker.apply([o1])
    chosen1 = gate.select([_to_opp(o1, c1.get(o1.unique_id))], now=t0)
    assert len(chosen1) == 1
    tracker.mark_notified(o1)

    # Scan 2 (+10 min, in cooldown): drops to 0.160 (-5.9%) -> suppressed
    o2 = _make_offer(0.160)
    c2 = tracker.apply([o2])
    assert gate.select([_to_opp(o2, c2.get(o2.unique_id))], now=t0 + timedelta(minutes=10)) == []

    # Scan 3 (+200 min, after cooldown): still 0.160 -> compared against notified_rate 0.170 -> fires!
    o3 = _make_offer(0.160)
    c3 = tracker.apply([o3])
    assert o3.unique_id in c3
    chosen3 = gate.select([_to_opp(o3, c3.get(o3.unique_id))], now=t0 + timedelta(minutes=200))
    assert len(chosen3) == 1
    tracker.mark_notified(o3)

    # Scan 4 (+400 min): still 0.160 -> already notified at 0.160 -> quiet
    o4 = _make_offer(0.160)
    c4 = tracker.apply([o4])
    assert o4.unique_id not in c4


def test_source_health_select_alerts_respects_cooldown_and_resets_on_ok():
    health = SourceHealth()
    t0 = datetime(2026, 12, 19, 12, 0, 0)

    r1 = health.record("ggsel", 0, 0, error=RuntimeError("geo"))
    assert health.select_alerts([r1], after_fails=2, cooldown_minutes=180, now=t0) == []

    r2 = health.record("ggsel", 0, 0, error=RuntimeError("geo"))
    assert len(health.select_alerts([r2], after_fails=2, cooldown_minutes=180, now=t0 + timedelta(minutes=5))) == 1

    # 10 min later (inside 180-min cooldown) -> throttled
    r3 = health.record("ggsel", 0, 0, error=RuntimeError("geo"))
    assert health.select_alerts([r3], after_fails=2, cooldown_minutes=180, now=t0 + timedelta(minutes=10)) == []

    # Recovery clears cooldown, so a new outage later alerts again
    health.record("ggsel", 10, 10)
    r4 = health.record("ggsel", 0, 0, error=RuntimeError("geo"))
    r5 = health.record("ggsel", 0, 0, error=RuntimeError("geo"))
    assert len(health.select_alerts([r5], after_fails=2, cooldown_minutes=180, now=t0 + timedelta(minutes=20))) == 1


def test_funpay_api_anything_uses_all_currencies_op_when_not_kzt_only():
    called_ops = []

    class _FakeClient:
        def call(self, site, op, args=None, **kwargs):
            called_ops.append((site, op))
            return Result({
                "ok": True,
                "class": "ok",
                "data": [{
                    "url": "https://funpay.com/lots/offer?id=77",
                    "currency": "usd",
                    "description": "Пополнение Steam USD",
                    "priceText": "85 ₽",
                    "priceDataS": "85.0",
                    "unit": "₽",
                    "seller": "UsdSeller",
                    "stock": "100",
                }],
            })

    bridge = ApiAnythingBridge(client=_FakeClient(), sync_specs=False)
    source = FunPaySource({"url": "https://funpay.com/lots/1086/", "currencies": ["usd"]}, delay=0, api_bridge=bridge)
    offers = source.fetch()
    assert called_ops == [("funpay", "listAllTopUpOffers")]
    assert len(offers) == 1 and offers[0].currency == "USD"


def test_notifier_warns_when_market_passes_but_more_expensive_than_fx():
    notifier = TelegramNotifier(Config())
    offer = Offer(source="funpay", item_id="1", url="https://funpay.com/lots/offer?id=1",
                  seller="VlafiTOP", currency="KZT", price_rub=0.185, effective_rate=0.185, stock=50000)
    v_fixed = RateVerdict("fixed", 0.18, 10000, 1850, 1800, -2.78, -50, -2.7, "обычное", passed=False, blocked_reason="дороже эталона")
    v_market = RateVerdict("market", 0.225, 10000, 1850, 2250, 17.78, 400, 21.62, "выгодно", passed=True)
    msg = notifier.format_opportunity(Opportunity(offer=offer, verdicts=[v_fixed, v_market]))
    assert "дороже референсного курса" in msg


def test_storage_clears_stale_files_on_empty_scan(tmp_path: Path):
    cfg = Config(OUTPUT_JSON=str(tmp_path / "o.json"), OUTPUT_CSV=str(tmp_path / "o.csv"))
    storage = Storage(cfg)
    (tmp_path / "o.json").write_text('[{"old": 1}]', encoding="utf-8")
    (tmp_path / "o.csv").write_text("col\n1\n", encoding="utf-8")
    storage.save_json([])
    storage.save_csv([])
    assert json.loads((tmp_path / "o.json").read_text(encoding="utf-8")) == []
    assert (tmp_path / "o.csv").read_text(encoding="utf-8-sig") == ""


def test_bat_launchers_validate_py_before_using_it():
    for name in ("run.bat", "install.bat", "telegram_setup.bat"):
        content = (ROOT / name).read_text(encoding="utf-8")
        assert "py -3 --version" in content
        assert "python --version" in content


def test_require_positive_fixed_edge_filters_overpriced_market_deals():
    from core.analyzer import OfferAnalyzer

    cfg = Config(
        RATE_PROFILES={"KZT": 0.18},
        RATE_MODE="both",
        REQUIRE_POSITIVE_FIXED_EDGE=True,
        MIN_ROI_PERCENT=5.0,
        MIN_PROFIT_RUB=50.0,
        MIN_MARKET_SAMPLE=3,
        MIN_MARKET_SELLERS=3,
    )
    analyzer = OfferAnalyzer(cfg)
    offers = [
        Offer(source="funpay", item_id="over_fx", url="https://funpay.com/lots/offer?id=1",
              seller="s0", currency="KZT", price_rub=0.185, effective_rate=0.185, stock=50000),
        Offer(source="funpay", item_id="below_fx", url="https://funpay.com/lots/offer?id=2",
              seller="s1", currency="KZT", price_rub=0.160, effective_rate=0.160, stock=50000),
        *[
            Offer(source="funpay", item_id=f"hi{i}", url=f"https://funpay.com/lots/offer?id={i+3}",
                  seller=f"s{i+2}", currency="KZT", price_rub=0.225, effective_rate=0.225, stock=50000)
            for i in range(5)
        ],
    ]
    opps = analyzer.analyze(offers)
    assert [o.offer.item_id for o in opps] == ["below_fx"]


def test_config_reads_hosting_env_vars(monkeypatch):
    monkeypatch.setenv("REQUIRE_POSITIVE_FIXED_EDGE", "1")
    monkeypatch.setenv("USE_API_ANYTHING", "0")
    monkeypatch.setenv("MIN_ROI_PERCENT", "12.5")
    monkeypatch.setenv("MIN_PROFIT_RUB", "200")
    monkeypatch.setenv("SCAN_INTERVAL", "180")
    cfg = Config()
    assert cfg.REQUIRE_POSITIVE_FIXED_EDGE is True
    assert cfg.USE_API_ANYTHING is False
    assert cfg.MIN_ROI_PERCENT == 12.5
    assert cfg.MIN_PROFIT_RUB == 200.0
    assert cfg.SCAN_INTERVAL == 180


def test_headless_startup_never_prompts_and_startup_ping_formats(monkeypatch):
    import main as scanner_main
    from utils.fx import FxRate

    called = {}
    monkeypatch.setattr(
        scanner_main,
        "resolve_reference_rate",
        lambda mode, configured_rate, currency="KZT", timeout=10.0, interactive=True: (
            called.update({"mode": mode, "interactive": interactive})
            or FxRate("KZT", "RUB", 0.18, "https://api.frankfurter.dev/v2/rate/KZT/RUB")
        ),
    )
    args = scanner_main.parse_args(["--headless"])
    fx = scanner_main._resolve_startup_fx(Config(REFERENCE_RATE_MODE="prompt"), args, headless=True)
    assert fx.rate == 0.18
    assert called == {"mode": "auto", "interactive": False}

    sent = []
    notifier = TelegramNotifier(Config(TELEGRAM_TOKEN="tok", TELEGRAM_CHAT_ID="123"))
    monkeypatch.setattr(notifier, "send", lambda msg: sent.append(msg) or True)
    assert notifier.notify_startup(0.1795, "frankfurter", 300, "both", ["funpay", "plati"]) is True
    assert "запущен 24/7" in sent[0]
    assert "FunPay, Plati" in sent[0]


def test_anomaly_only_gate_silences_ordinary_deals_and_keeps_super_plus():
    from models import AnomalyScore

    gate = NotificationGate({}, anomaly_alert_score=65, anomaly_only=True)
    ordinary = Opportunity(
        offer=Offer(source="plati", item_id="mild", url="https://plati.market/itm/1", seller="A", currency="KZT", price_rub=0.17, effective_rate=0.17),
        verdicts=[RateVerdict("fixed", 0.18, 10000, 1700, 1800, 5.56, 100, 5.88, "интересно", True)],
        anomaly=AnomalyScore(score=40, label="заметно"),
    )
    super_plus = Opportunity(
        offer=Offer(source="funpay", item_id="boom", url="https://funpay.com/lots/offer?id=2", seller="B", currency="KZT", price_rub=0.12, effective_rate=0.12),
        verdicts=[RateVerdict("fixed", 0.18, 10000, 1200, 1800, 33.33, 600, 50.0, "очень выгодно", True)],
        anomaly=AnomalyScore(score=92, label="проверить вручную"),
    )
    for opp in (ordinary, super_plus):
        opp.events = gate.build_events(opp)

    chosen = gate.select([ordinary, super_plus])
    assert [o.offer.item_id for o in chosen] == ["boom"]

    msg = TelegramNotifier(Config()).format_opportunity(super_plus)
    assert "СУПЕР-АНОМАЛИЯ" in msg


def test_env_disables_ggsel_and_market_shift_notifications(monkeypatch):
    import main as scanner_main

    monkeypatch.setenv("ENABLE_GGSEL", "0")
    monkeypatch.setenv("NOTIFY_MARKET_SHIFT", "0")
    cfg = Config()
    assert cfg.NOTIFY_MARKET_SHIFT is False
    names = [s.name for s in scanner_main.build_sources(cfg)]
    assert "ggsel" not in names
    assert "funpay" in names and "plati" in names
