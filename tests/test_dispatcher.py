from datetime import datetime, timedelta
from core.dispatcher import NotificationGate
from models import Offer, Opportunity, RateVerdict, AnomalyScore


def _opp(uid="1"):
    o=Offer(source="plati", item_id=uid, url="x", seller="s", currency="KZT", price_rub=5, denomination=160)
    v=RateVerdict(mode="fixed", reference_rate=0.18, basis_units=160, actual_rub=5, expected_rub=28.8,
                  deviation_pct=82.64, gross_edge_rub=23.8, roi_pct=476, severity="проверить вручную")
    return Opportunity(offer=o, verdicts=[v], anomaly=AnomalyScore(score=90, label="аномалия"))


def test_notification_cooldown():
    now=datetime.now()
    seen={"plati:1": (now-timedelta(minutes=10)).isoformat()}
    gate=NotificationGate(seen, cooldown_minutes=180, max_per_scan=15)
    opp=_opp("1")
    opp.events=gate.build_events(opp, None)
    assert gate.select([opp], now=now) == []


def test_event_generation_includes_anomaly():
    gate=NotificationGate({}, anomaly_alert_score=60)
    opp=_opp("2")
    events=gate.build_events(opp)
    assert any(e.type == "NEW_OFFER" for e in events)
    assert any(e.type == "ANOMALY" for e in events)

