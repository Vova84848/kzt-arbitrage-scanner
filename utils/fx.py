"""Reference FX rates for the scanner.

Supports:
- manual: user enters the reference rate at startup;
- auto: fetches a fresh reference rate from the internet;
- config: use the value from Config.RATE_PROFILES (explicit choice only);
- prompt: ask at startup how the reference rate should be chosen.

Online providers (tried in order, never silently falling back to a hard-coded
value):
1. Frankfurter v2 with National Bank of Kazakhstan provider (for KZT);
2. Frankfurter v2 blended rate;
3. open.er-api.com public latest rates.

If all online providers fail, raises `FxRateError` so callers explicitly report
the outage instead of silently substituting an old rate.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import requests

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FxRate:
    base: str
    quote: str
    rate: float
    source: str
    as_of: str = ""

    @property
    def is_online(self) -> bool:
        return self.source.startswith("http://") or self.source.startswith("https://")


class FxRateError(RuntimeError):
    pass


def _request_frankfurter(url: str, base: str, quote: str, timeout: float = 10.0) -> FxRate:
    response = requests.get(
        url,
        timeout=timeout,
        headers={"User-Agent": "KZT-Arbitrage-Scanner/1.0"},
    )
    response.raise_for_status()
    data = response.json()
    rate = float(data["rate"])
    if rate <= 0:
        raise FxRateError(f"invalid non-positive rate from {url}: {rate}")
    return FxRate(
        base=str(data.get("base") or base).upper(),
        quote=str(data.get("quote") or quote).upper(),
        rate=rate,
        source=url,
        as_of=str(data.get("date") or ""),
    )


def _request_open_er_api(base: str, quote: str, timeout: float = 10.0) -> FxRate:
    url = f"https://open.er-api.com/v6/latest/{base}"
    response = requests.get(
        url,
        timeout=timeout,
        headers={"User-Agent": "KZT-Arbitrage-Scanner/1.0"},
    )
    response.raise_for_status()
    data = response.json()
    if data.get("result") != "success":
        raise FxRateError(f"open.er-api returned non-success result: {data.get('result')}")
    rates = data.get("rates") or {}
    rate = float(rates[quote])
    if rate <= 0:
        raise FxRateError(f"invalid non-positive rate from {url}: {rate}")
    return FxRate(
        base=base,
        quote=quote,
        rate=rate,
        source=url,
        as_of=str(data.get("time_last_update_utc") or ""),
    )


def fetch_rate(base: str, quote: str = "RUB", timeout: float = 10.0) -> FxRate:
    """Fetch a live exchange rate (1 `base` = ? `quote`) from online providers.

    Raises `FxRateError` if all online providers fail — never silently returns
    a hard-coded fallback.
    """
    base = base.strip().upper()
    quote = quote.strip().upper()
    if base == quote:
        return FxRate(base, quote, 1.0, "identity", datetime.now(timezone.utc).isoformat())

    frankfurter_urls = []
    if base == "KZT" and quote == "RUB":
        frankfurter_urls.append("https://api.frankfurter.dev/v2/rate/KZT/RUB?providers=NBK")
    frankfurter_urls.append(f"https://api.frankfurter.dev/v2/rate/{base}/{quote}")

    errors = []
    for url in frankfurter_urls:
        try:
            return _request_frankfurter(url, base, quote, timeout=timeout)
        except (requests.RequestException, ValueError, KeyError, TypeError, FxRateError) as exc:
            errors.append(f"{url}: {exc}")
            logger.warning("FX provider failed (%s/%s): %s", base, quote, exc)

    try:
        return _request_open_er_api(base, quote, timeout=timeout)
    except (requests.RequestException, ValueError, KeyError, TypeError, FxRateError) as exc:
        errors.append(f"open.er-api.com: {exc}")
        logger.warning("FX fallback provider failed (%s/%s): %s", base, quote, exc)

    raise FxRateError("; ".join(errors))


def fetch_kzt_rub(timeout: float = 10.0) -> FxRate:
    """Get an internet reference KZT/RUB rate, preferring NBK and then blend."""
    return fetch_rate("KZT", "RUB", timeout=timeout)


def ask_manual(currency: str = "KZT") -> float:
    """Prompt until a sensible positive manual rate is entered."""
    while True:
        raw = input(f"Введите курс (1 {currency} = ? RUB): ").strip().replace(",", ".")
        try:
            value = float(raw)
        except ValueError:
            print("❌ Нужна цифра, например 0.18")
            continue
        if value <= 0:
            print("❌ Курс должен быть больше нуля")
            continue
        return value


def resolve_reference_rate(
    mode: str,
    configured_rate: Optional[float],
    currency: str = "KZT",
    timeout: float = 10.0,
    interactive: bool = True,
) -> FxRate:
    """Resolve the reference rate without ever silently using a stale value."""
    mode = (mode or "prompt").strip().lower()

    if mode == "manual":
        return FxRate(currency, "RUB", ask_manual(currency), "manual", datetime.now(timezone.utc).isoformat())

    if mode == "config":
        if configured_rate is None or configured_rate <= 0:
            raise FxRateError("Config reference rate is missing or invalid")
        return FxRate(currency, "RUB", float(configured_rate), "config", "")

    if mode == "auto":
        try:
            return fetch_rate(currency, "RUB", timeout=timeout)
        except FxRateError as exc:
            if not interactive:
                raise
            print(f"⚠️ Не удалось получить курс из интернета: {exc}")
            print("Перехожу на ручной ввод — старый фиксированный курс НЕ используется.")
            return FxRate(
                currency, "RUB", ask_manual(currency),
                "manual-fallback", datetime.now(timezone.utc).isoformat(),
            )

    # prompt: offer the choice explicitly at startup.
    print(f"\n💱 Курс {currency} → RUB")
    print("  1 — ввести вручную")
    print("  2 — получить автоматически из интернета")
    print("  3 — использовать курс из config.py")
    while True:
        choice = input("Выбор [2]: ").strip() or "2"
        if choice == "1":
            return FxRate(currency, "RUB", ask_manual(currency), "manual", datetime.now(timezone.utc).isoformat())
        if choice == "2":
            try:
                return fetch_rate(currency, "RUB", timeout=timeout)
            except FxRateError as exc:
                print(f"⚠️ Автокурс недоступен: {exc}")
                print("1 — попробовать снова | 2 — ввести вручную | 3 — взять config.py")
                fallback = input("Выбор [2]: ").strip() or "2"
                if fallback == "1":
                    continue
                if fallback == "3":
                    return resolve_reference_rate("config", configured_rate, currency, timeout=timeout)
                return FxRate(
                    currency, "RUB", ask_manual(currency),
                    "manual-fallback", datetime.now(timezone.utc).isoformat(),
                )
        if choice == "3":
            return resolve_reference_rate("config", configured_rate, currency, timeout=timeout)
        print("❌ Выбери 1, 2 или 3")
