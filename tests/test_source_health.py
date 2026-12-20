from core.source_health import SourceHealth, OK, DEGRADED, FAILED


def test_degraded_counts_as_bad_scan():
    h = SourceHealth()
    assert h.record("x", 100, 100).status == OK
    r = h.record("x", 100, 40)
    assert r.status == DEGRADED
    assert h.consecutive_fails("x") == 1
    r = h.record("x", 100, 40)
    assert r.status == DEGRADED
    assert h.consecutive_fails("x") == 2


def test_failed_counts_without_changing_baseline():
    h = SourceHealth()
    h.record("x", 100, 100)
    baseline = h.state["x"]["baseline"]
    r = h.record("x", 0, 0, error=RuntimeError("boom"))
    assert r.status == FAILED
    assert h.consecutive_fails("x") == 1
    assert h.state["x"]["baseline"] == baseline

