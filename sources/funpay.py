"""FunPay source — powered by `api-anything` (with direct HTML fallback).

FunPay has no public API. Using `api-anything` (`funpay.listTopUpOffers` and
`funpay.getOffer`), the scanner reads structured JSON offers with automatic
Tier-1 HTTP execution, browser fallback, and self-healing (`api-anything heal`).

All price quotes are validated strictly:
- Native RUB prices are used directly when displayed in ₽ (refined with `data-s`
  only when within 2% of visible RUB).
- Non-RUB quotes (€ / $) are converted via live online FX (`utils.fx.fetch_rate`)
  with ZERO silent hard-coded fallback.
"""
import re
import logging
import time
from typing import Any, Dict, List, Optional, Set

import requests
from bs4 import BeautifulSoup

from sources.base import BaseSource, SourceFetchError, VerificationResult
from models import Offer
from utils.api_anything_bridge import ApiAnythingBridge, ApiAnythingBridgeError
from utils.fx import FxRateError, fetch_rate
from utils.http import HttpClient
from utils.extractors import extract_price_rub

logger = logging.getLogger(__name__)

# Parser sanity guard for the RUB/KZT common Steam top-up category.
RATE_SANITY = {"KZT": (0.05, 1.0)}

FX_CACHE_TTL = 900

_UNIT_CURRENCY_MAP = {
    "€": "EUR",
    "eur": "EUR",
    "$": "USD",
    "usd": "USD",
}

_NOT_FOUND_MARKERS = (
    "предложение не найдено",
    "лот не найден",
    "offer not found",
    "ошибка 404",
)


class FunPaySource(BaseSource):
    def __init__(
        self,
        cfg: dict,
        delay: float = 5.0,
        api_bridge: Optional[ApiAnythingBridge] = None,
    ):
        super().__init__("funpay", cfg)
        self.client = HttpClient(delay)
        self.client.session.cookies.set("cy", "rub", domain="funpay.com")
        self.currencies = [c.lower() for c in cfg.get("currencies", [])]
        self.api_bridge = api_bridge
        self._fx_cache: Dict[str, tuple[float, float]] = {}

    def _lot_id(self) -> str:
        if self.cfg.get("lot_id"):
            return str(self.cfg["lot_id"])
        m = re.search(r"/lots/(\d+)", self.cfg.get("url", ""))
        return m.group(1) if m else "1086"

    def fetch(self) -> List[Offer]:
        if self.api_bridge is not None:
            return self._fetch_via_api_anything()
        return self._fetch_direct_html()

    def _fetch_via_api_anything(self) -> List[Offer]:
        lot_id = self._lot_id()
        op_name = "listTopUpOffers" if self.currencies == ["kzt"] else "listAllTopUpOffers"
        try:
            records = self.api_bridge.call(
                "funpay",
                op_name,
                args={"lotId": lot_id},
            )
        except ApiAnythingBridgeError as exc:
            raise SourceFetchError(str(exc)) from exc

        if not isinstance(records, list) or not records:
            raise SourceFetchError(
                f"FunPay (api-anything): 0 предложений для категории {lot_id} — "
                f"выполни `npx api-anything heal funpay {op_name}`"
            )

        logger.info("funpay (api-anything): %d structured records received (%s)", len(records), op_name)
        return self._parse_api_records(records)

    def _parse_api_records(self, records: List[Dict[str, Any]]) -> List[Offer]:
        filtered = []
        needed_fx: Set[str] = set()
        for rec in records:
            if not isinstance(rec, dict):
                continue
            currency = str(rec.get("currency") or "").upper()
            if self.currencies and currency.lower() not in self.currencies:
                continue
            filtered.append((rec, currency))
            unit = str(rec.get("unit") or "").strip().lower()
            src_cur = _UNIT_CURRENCY_MAP.get(unit)
            if src_cur:
                needed_fx.add(f"{src_cur}:RUB")

        fx_rates = self._load_fx_rates(needed_fx) if needed_fx else {}

        offers: List[Offer] = []
        skipped = 0
        diagnostics_left = 3
        for rec, currency in filtered:
            offer = self._extract_fields(
                price_text=str(rec.get("priceText") or ""),
                data_s=rec.get("priceDataS"),
                unit=str(rec.get("unit") or "").strip(),
                href=str(rec.get("url") or "").strip(),
                description=str(rec.get("description") or "").strip(),
                seller=str(rec.get("seller") or "").strip() or "Unknown",
                stock_text=str(rec.get("stock") or "").strip(),
                currency=currency,
                fx_rates=fx_rates,
                diagnostic=diagnostics_left > 0,
            )
            if offer:
                offers.append(offer)
                if diagnostics_left > 0:
                    diagnostics_left -= 1
            else:
                skipped += 1
        if skipped:
            logger.info(
                "funpay: skipped %d rows outside plausible rate band or unsupported currency",
                skipped,
            )
        return offers

    def _fetch_direct_html(self) -> List[Offer]:
        url = self.cfg["url"]
        try:
            resp = self.client.get_raw(url, headers={"Cookie": "cy=rub"})
        except requests.RequestException as exc:
            raise SourceFetchError(f"FunPay: ошибка сети при загрузке {url}: {exc}") from exc

        if resp.status_code >= 400:
            raise SourceFetchError(f"FunPay вернул HTTP {resp.status_code} для {url}")

        soup = BeautifulSoup(resp.text, "lxml")
        rows = soup.find_all("a", class_="tc-item")
        if not rows:
            raise SourceFetchError(
                f"FunPay: 0 строк (.tc-item) на {url} — возможно изменилась вёрстка или страница заблокирована"
            )
        logger.info("funpay: %d rows on page", len(rows))

        filtered_rows = []
        needed_fx: Set[str] = set()
        for row in rows:
            currency = (row.get("data-f-currency") or "").upper()
            if self.currencies and currency.lower() not in self.currencies:
                continue
            filtered_rows.append((row, currency))
            price_elem = row.find("div", class_="tc-price")
            if price_elem:
                unit_elem = price_elem.find(class_="unit")
                unit = (unit_elem.get_text(" ", strip=True) if unit_elem else "").lower()
                src_cur = _UNIT_CURRENCY_MAP.get(unit)
                if src_cur:
                    needed_fx.add(f"{src_cur}:RUB")

        fx_rates = self._load_fx_rates(needed_fx) if needed_fx else {}

        offers: List[Offer] = []
        diagnostics_left = 3
        skipped = 0
        for row, currency in filtered_rows:
            try:
                offer = self._extract(
                    row, currency, fx_rates=fx_rates, diagnostic=diagnostics_left > 0,
                )
            except Exception:
                logger.warning("funpay: failed to parse a row", exc_info=True)
                continue
            if offer:
                offers.append(offer)
                if diagnostics_left > 0:
                    diagnostics_left -= 1
            else:
                skipped += 1
        if skipped:
            logger.info(
                "funpay: skipped %d rows outside plausible rate band or unsupported currency",
                skipped,
            )
        return offers

    def _load_fx_rates(self, pairs: Set[str]) -> dict:
        """Fetch live FX rates for any non-RUB FunPay quotes.

        Never silently substitutes a hard-coded rate: if online FX is
        unavailable, raises `SourceFetchError` so the scanner reports it.
        """
        now = time.monotonic()
        out = {}
        for pair in sorted(pairs):
            cached = self._fx_cache.get(pair)
            if cached and now - cached[1] < FX_CACHE_TTL:
                out[pair] = cached[0]
                continue
            base, quote = pair.split(":")
            try:
                fx = fetch_rate(base, quote, timeout=8.0)
            except FxRateError as exc:
                raise SourceFetchError(
                    f"FunPay отобразил цены в {base}, но интернет-курс {base}/{quote} недоступен: {exc}"
                ) from exc
            self._fx_cache[pair] = (fx.rate, now)
            out[pair] = fx.rate
        return out

    def _extract_fields(
        self,
        *,
        price_text: str,
        data_s: Any,
        unit: str,
        href: str,
        description: str,
        seller: str,
        stock_text: str,
        currency: str,
        fx_rates: Optional[dict] = None,
        diagnostic: bool = False,
    ) -> Optional[Offer]:
        visible_rub = extract_price_rub(price_text)
        rate = visible_rub
        source_currency = "RUB"

        if visible_rub is not None and data_s:
            try:
                ds_val = float(str(data_s).replace(",", "."))
            except (TypeError, ValueError):
                ds_val = 0.0
            if ds_val > 0 and abs(ds_val - visible_rub) / visible_rub <= 0.02:
                rate = ds_val

        if rate is None and data_s:
            src_cur = _UNIT_CURRENCY_MAP.get(unit.lower())
            if src_cur:
                try:
                    foreign_per_unit = float(str(data_s).replace(",", "."))
                except (TypeError, ValueError):
                    foreign_per_unit = 0.0
                fx = (fx_rates or {}).get(f"{src_cur}:RUB")
                if foreign_per_unit > 0 and fx and fx > 0:
                    rate = foreign_per_unit * fx
                    source_currency = src_cur

        if rate is None or rate <= 0:
            if diagnostic:
                logger.info(
                    "funpay diagnostic: unsupported price currency | data-s=%r unit=%r text=%r",
                    data_s, unit, price_text[:120],
                )
            return None

        lo, hi = RATE_SANITY.get(currency, (0.0, float("inf")))
        if not (lo <= rate <= hi):
            logger.debug(
                "funpay: parsed %.8f RUB/%s for row %s is outside plausible band "
                "(%.2f-%.2f) — skipping",
                rate, currency, href or "?", lo, hi,
            )
            return None

        if diagnostic:
            logger.info(
                "funpay diagnostic: raw_price=%r data-s=%r unit=%r currency=%r "
                "source_currency=%s parsed_rate=%.6f | stock=%r",
                price_text[:120], data_s, unit, currency,
                source_currency, rate, stock_text[:80],
            )

        m = re.search(r"[?&]id=(\d+)", href)
        item_id = m.group(1) if m else None
        if not item_id or not href:
            return None

        digits = re.sub(r"\D", "", stock_text) if stock_text else ""
        stock = float(digits) if digits else None

        return Offer(
            source=self.name,
            item_id=item_id,
            url=href if href.startswith("http") else f"https://funpay.com{href}",
            seller=seller or "Unknown",
            currency=currency,
            denomination=None,
            price_rub=rate,
            effective_rate=rate,
            stock=stock,
            description=description,
        )

    def _extract(
        self,
        row,
        currency: str,
        fx_rates: Optional[dict] = None,
        diagnostic: bool = False,
    ) -> Optional[Offer]:
        price_elem = row.find("div", class_="tc-price")
        if not price_elem:
            return None

        price_text = price_elem.get_text(" ", strip=True)
        data_s = price_elem.get("data-s")
        unit_elem = price_elem.find(class_="unit")
        unit = unit_elem.get_text(" ", strip=True) if unit_elem else ""
        href = (row.get("href") or "").strip()
        desc_elem = row.find("div", class_="tc-desc-text")
        description = desc_elem.get_text(" ", strip=True) if desc_elem else ""
        seller_elem = row.find("div", class_="media-user-name")
        seller = seller_elem.get_text(strip=True) if seller_elem else "Unknown"
        stock_elem = row.find("div", class_="tc-amount")
        stock_text = stock_elem.get_text(" ", strip=True) if stock_elem else ""

        return self._extract_fields(
            price_text=price_text,
            data_s=data_s,
            unit=unit,
            href=href,
            description=description,
            seller=seller,
            stock_text=stock_text,
            currency=currency,
            fx_rates=fx_rates,
            diagnostic=diagnostic,
        )

    def verify_offer(self, offer: Offer) -> VerificationResult:
        if not offer.url or not offer.url.startswith(("http://", "https://")):
            return VerificationResult(False, "пустой или некорректный URL")
        try:
            resp = self.client.get_raw(
                offer.url, headers={"Cookie": "cy=rub"}, timeout=10, sleep=False,
            )
        except requests.RequestException as exc:
            return VerificationResult(None, f"ошибка сети при проверке: {exc}")

        if resp.status_code in (404, 410):
            return VerificationResult(False, f"HTTP {resp.status_code} — лот не найден")
        if resp.status_code >= 400:
            return VerificationResult(None, f"HTTP {resp.status_code}")

        if "/lots/offer" not in resp.url:
            return VerificationResult(False, "лот больше не активен (редирект с карточки)")

        lowered = resp.text.lower()
        if any(marker in lowered for marker in _NOT_FOUND_MARKERS):
            return VerificationResult(False, "предложение не найдено на FunPay")
        return VerificationResult(True, "лот активен")
