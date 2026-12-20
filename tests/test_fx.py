from utils.fx import FxRateError, resolve_reference_rate


def test_manual_rate_uses_input(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _prompt: "0.2075")
    rate = resolve_reference_rate("manual", 0.18, "KZT")
    assert rate.rate == 0.2075
    assert rate.source == "manual"


def test_config_rate_is_explicit():
    rate = resolve_reference_rate("config", 0.18, "KZT")
    assert rate.rate == 0.18
    assert rate.source == "config"


def test_config_missing_does_not_silently_use_old_value():
    try:
        resolve_reference_rate("config", None, "KZT")
    except FxRateError:
        pass
    else:
        raise AssertionError("missing config rate must fail")
