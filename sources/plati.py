"""Plati.market source — powered by `api-anything` (batch Digiseller verification)
with direct API/HTML fallback.

Through `api-anything`:
- `plati.searchOffers` searches Plati.market for Steam KZT offers;
- `plati.getProduct` is executed in parallel batches (`concurrency=4`) via
  `api-anything batch` to verify existence (`is_available == 1`), real seller
  names, canonical URLs, and exact per-unit or fixed-denomination KZT rates.
"""
import re
import time
import logging
from typing import Dict, List, Optional

import requests
from bs4 import BeautifulSoup

from sources.base import BaseSource, SourceFetchError, VerificationResult
from models import Offer
from utils.api_anything_bridge import ApiAnythingBridge, ApiAnythingBridgeError
from utils.http import HttpClient
from utils.extractors import extract_denomination, extract_price_rub

logger = logging.getLogger(__name__)

PLATI_SEARCH_API = "https://plati.market/api/search.ashx"
DIGISELLER_PRODUCT_API = "https://api.digiseller.com/api/products/{product_id}/data"

RATE_SANITY = {
    "KZT": (0.05, 1.0),
    "USD": (30.0, 300.0),
    "EUR": (30.0, 300.0),
}

UNIT_KEYWORDS = {
    "KZT": ("kzt", "тенге", "₸"),
    "USD": ("usd", "$", "доллар"),
    "EUR": ("eur", "€", "евро"),
}

OTHER_CURRENCY_KEYWORDS = {
    "KZT": ("rub", "rur", "рубл", "usd", "доллар", "uah", "гривн", "try", "лир", "eur", "евро"),
}

EXCLUDED_TITLE_MARKERS = (
    "смена региона",
    "сменить регион",
    "перевод региона",
    "перенос региона",
    "region change",
    "change region",
    "аккаунт steam",
    "steam аккаунт",
    "новый аккаунт",
    "создание аккаунта",
)


class PlatiSource(BaseSource):
    def __init__(
        self,
        cfg: dict,
        delay: float = 5.0,
        api_bridge: Optional[ApiAnythingBridge] = None,
    ):
        super().__init__("plati", cfg)
        self.client = HttpClient(delay)
        self.api_bridge = api_bridge
        self.currency = cfg.get("currency", "KZT").upper()
        self.search_queries = cfg.get(
            "search_queries",
            ["steam kzt", "steam тенге"] if self.currency == "KZT" else [f"steam {self.currency.lower()}"],
        )
        self.max_products = int(cfg.get("max_products", 40))
        self.api_delay = float(cfg.get("api_delay", 0.15))

    def _is_excluded_title(self, title: str) -> bool:
        low = (title or "").lower()
        return any(marker in low for marker in EXCLUDED_TITLE_MARKERS)

    def _unit_matches_currency(self, unit_name: str) -> bool:
        low = (unit_name or "").strip().lower()
        if not low:
            return False
        keywords = UNIT_KEYWORDS.get(self.currency, (self.currency.lower(),))
        if not any(kw in low for kw in keywords):
            return False
        others = OTHER_CURRENCY_KEYWORDS.get(self.currency, ())
        if any(other in low for other in others):
            return False
        return True

    def _fetch_via_api_anything(self) -> List[Offer]:
        candidates: Dict[str, dict] = {}
        for query in self.search_queries:
            try:
                items = self.api_bridge.call(
                    "plati",
                    "searchOffers",
                    args={"query": query, "pagesize": "40"},
                )
            except ApiAnythingBridgeError as exc:
                logger.warning("plati (api-anything): search %r failed: %s", query, exc)
                continue
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                pid = str(item.get("id") or "").strip()
                name = str(item.get("name") or "").strip()
                if not pid or self._is_excluded_title(name):
                    continue
                candidates.setdefault(pid, {
                    "id": pid,
                    "name": name,
                    "url": str(item.get("url") or "").strip(),
                    "seller_name": str(item.get("seller_name") or "").strip(),
                })

        if not candidates:
            raise SourceFetchError("Plati (api-anything): searchOffers вернул 0 кандидатов")

        selected = list(candidates.items())[:self.max_products]
        logger.info("plati (api-anything): verifying %d products in parallel batch", len(selected))

        calls = [("plati", "getProduct", {"productId": pid}) for pid, _ in selected]
        try:
            results = self.api_bridge.batch(calls, concurrency=4)
        except ApiAnythingBridgeError as exc:
            raise SourceFetchError(str(exc)) from exc

        offers: List[Offer] = []
        api_ok = 0
        for (pid, meta), res in zip(selected, results):
            if not res.get("ok") or not isinstance(res.get("data"), dict):
                continue
            api_ok += 1
            offer = self._extract_from_digiseller(res["data"], fallback_url=meta.get("url", ""))
            if offer:
                offers.append(offer)

        if api_ok == 0:
            raise SourceFetchError("Plati (api-anything): getProduct не ответил ни по одному товару")

        logger.info(
            "plati (api-anything): %d usable %s offers extracted (%d verified)",
            len(offers), self.currency, api_ok,
        )
        return offers

    def _collect_candidates_from_search(self) -> Dict[str, dict]:
        candidates: Dict[str, dict] = {}
        headers = {"Accept": "application/json"}
        for query in self.search_queries:
            try:
                resp = self.client.get_raw(
                    PLATI_SEARCH_API,
                    params={
                        "query": query,
                        "pagesize": 40,
                        "pagenum": 1,
                        "response": "json",
                    },
                    headers=headers,
                    timeout=15,
                    sleep=False,
                )
            except requests.RequestException as exc:
                logger.warning("plati: search API error for %r: %s", query, exc)
                continue
            if resp.status_code >= 400:
                logger.warning("plati: search API HTTP %d for %r", resp.status_code, query)
                continue
            try:
                data = resp.json()
            except ValueError:
                logger.warning("plati: invalid JSON from search API for %r", query)
                continue
            for item in data.get("items") or []:
                pid = str(item.get("id") or "").strip()
                name = str(item.get("name") or "").strip()
                if not pid or self._is_excluded_title(name):
                    continue
                if pid not in candidates:
                    candidates[pid] = {
                        "id": pid,
                        "name": name,
                        "url": str(item.get("url") or "").strip(),
                        "seller_name": str(item.get("seller_name") or "").strip(),
                    }
            if self.api_delay > 0:
                time.sleep(self.api_delay)
        return candidates

    def _collect_candidates_from_catalog_html(self) -> Dict[str, dict]:
        url = self.cfg.get("url")
        if not url:
            return {}
        try:
            resp = self.client.get_raw(url, timeout=15, sleep=False)
        except requests.RequestException as exc:
            logger.warning("plati: catalog HTML error for %s: %s", url, exc)
            return {}
        if resp.status_code >= 400:
            return {}
        soup = BeautifulSoup(resp.text, "lxml")
        cards = soup.find_all("a", attrs={"product_id": True})
        candidates: Dict[str, dict] = {}
        for card in cards:
            pid = str(card.get("product_id") or "").strip()
            title = (card.get("title") or card.get_text(" ", strip=True)).strip()
            if not pid or self._is_excluded_title(title):
                continue
            href = (card.get("href") or "").strip()
            full_url = href if href.startswith("http") else (f"https://plati.market{href}" if href else "")
            candidates[pid] = {
                "id": pid,
                "name": title,
                "url": full_url,
                "seller_name": self._extract_card_seller(card),
            }
        return candidates

    def _fetch_digiseller_status(self, product_id: str) -> tuple[str, Optional[dict], str]:
        """Query Digiseller directly and distinguish `ok`, `not_found`, and `error`."""
        url = DIGISELLER_PRODUCT_API.format(product_id=product_id)
        try:
            resp = self.client.get_raw(
                url,
                params={"currency": "RUR", "lang": "ru-RU"},
                headers={"Accept": "application/json"},
                timeout=12,
                sleep=False,
            )
        except requests.RequestException as exc:
            logger.debug("plati: digiseller request failed for %s: %s", product_id, exc)
            return "error", None, f"ошибка сети при проверке Digiseller: {exc}"

        if resp.status_code in (404, 410):
            return "not_found", None, f"HTTP {resp.status_code}"
        if resp.status_code >= 400:
            return "error", None, f"HTTP {resp.status_code}"
        try:
            data = resp.json()
        except ValueError:
            return "error", None, "невалидный JSON от Digiseller"

        retval = data.get("retval")
        if retval != 0:
            retdesc = str(data.get("retdesc") or f"retval={retval}").strip()
            return "not_found", None, retdesc
        product = data.get("product")
        if not isinstance(product, dict):
            return "not_found", None, "пустой объект product"
        return "ok", product, ""

    def _fetch_digiseller_product(self, product_id: str) -> Optional[dict]:
        if self.api_bridge is not None:
            try:
                data = self.api_bridge.call("plati", "getProduct", args={"productId": str(product_id)})
                return data if isinstance(data, dict) else None
            except ApiAnythingBridgeError:
                return None

        status, product, _ = self._fetch_digiseller_status(product_id)
        return product if status == "ok" else None

    def _extract_from_digiseller(self, product: dict, fallback_url: str = "") -> Optional[Offer]:
        if not product or int(product.get("is_available") or 0) != 1:
            return None

        item_id = str(product.get("id") or "").strip()
        if not item_id:
            return None

        title = str(product.get("name") or "").strip()
        if self._is_excluded_title(title):
            return None

        url = str(product.get("card_url") or fallback_url or "").strip()
        if not url.startswith(("http://", "https://")):
            return None

        seller_info = product.get("seller")
        if isinstance(seller_info, dict):
            seller = str(seller_info.get("name") or "").strip()
        else:
            seller = str(seller_info or "").strip()

        lo, hi = RATE_SANITY.get(self.currency, (0.0, float("inf")))

        collection = str(product.get("collection") or "").lower()
        prices_unit = product.get("prices_unit") if isinstance(product.get("prices_unit"), dict) else None
        units = product.get("units") if isinstance(product.get("units"), dict) else None

        if collection == "unit" and prices_unit:
            unit_name = str(prices_unit.get("unit_name") or (units or {}).get("desc") or "")
            if not self._unit_matches_currency(unit_name):
                return None

            unit_currency = str(prices_unit.get("unit_currency") or product.get("currency") or "").upper()
            if unit_currency not in ("RUR", "RUB"):
                return None

            rate = None
            if units and units.get("price"):
                desc = str(units.get("desc") or "").strip()
                if desc.startswith("1 "):
                    try:
                        rate = float(units["price"])
                    except (TypeError, ValueError):
                        rate = None
            if rate is None:
                try:
                    amount = float(prices_unit.get("unit_amount") or 0)
                    cnt = float(prices_unit.get("unit_cnt") or 0)
                    if amount > 0 and cnt > 0:
                        rate = amount / cnt
                except (TypeError, ValueError):
                    rate = None

            if rate is None or rate <= 0 or not (lo <= rate <= hi):
                return None

            stock = None
            try:
                max_cnt = float(prices_unit.get("unit_cnt_max") or 0)
                if max_cnt > 0:
                    stock = max_cnt
            except (TypeError, ValueError):
                stock = None

            return Offer(
                source=self.name,
                item_id=item_id,
                url=url,
                seller=seller or "Unknown",
                currency=self.currency,
                denomination=None,
                price_rub=rate,
                effective_rate=rate,
                stock=stock,
                description=title,
            )

        denomination = extract_denomination(title, self.currency)
        if denomination is None:
            return None

        prod_currency = str(product.get("currency") or "").upper()
        if prod_currency not in ("RUR", "RUB"):
            return None
        try:
            price_rub = float(product.get("price") or 0)
        except (TypeError, ValueError):
            return None
        if price_rub <= 0:
            return None

        rate = price_rub / denomination
        if not (lo <= rate <= hi):
            logger.debug(
                "plati: fixed lot %s rate %.4f RUB/%s outside plausible band (%.2f-%.2f) — skipping",
                item_id, rate, self.currency, lo, hi,
            )
            return None

        return Offer(
            source=self.name,
            item_id=item_id,
            url=url,
            seller=seller or "Unknown",
            currency=self.currency,
            denomination=denomination,
            price_rub=price_rub,
            stock=None,
            description=title,
        )

    def fetch(self) -> List[Offer]:
        if self.api_bridge is not None:
            return self._fetch_via_api_anything()

        candidates = self._collect_candidates_from_search()
        html_candidates = self._collect_candidates_from_catalog_html()
        for pid, meta in html_candidates.items():
            candidates.setdefault(pid, meta)

        if not candidates:
            raise SourceFetchError(
                f"Plati: не удалось получить список товаров ни через search API, ни со страницы {self.cfg.get('url')}"
            )

        logger.info("plati: %d candidate products collected, verifying via Digiseller API", len(candidates))

        offers: List[Offer] = []
        api_ok = 0
        for idx, (pid, meta) in enumerate(candidates.items()):
            if idx >= self.max_products:
                break
            product = self._fetch_digiseller_product(pid)
            if product is not None:
                api_ok += 1
                offer = self._extract_from_digiseller(product, fallback_url=meta.get("url", ""))
                if offer:
                    offers.append(offer)
            if self.api_delay > 0:
                time.sleep(self.api_delay)

        if api_ok == 0:
            raise SourceFetchError(
                "Plati: API Digiseller не ответил ни по одному из найденных товаров"
            )

        logger.info("plati: %d usable %s offers extracted (%d verified via Digiseller)", len(offers), self.currency, api_ok)
        return offers

    @staticmethod
    def _extract_card_seller(card) -> str:
        for cls in ("merchant", "seller", "card-seller"):
            el = card.find(class_=re.compile(cls, re.IGNORECASE))
            if el:
                txt = el.get_text(" ", strip=True)
                if txt:
                    return txt
        parts = [p.strip() for p in card.stripped_strings if p.strip()]
        if len(parts) >= 2 and ("₽" in parts[1] or "руб" in parts[1].lower()):
            return parts[0]
        return ""

    def _extract(self, card) -> Optional[Offer]:
        title = card.get("title") or card.get_text(" ", strip=True)
        if self._is_excluded_title(title):
            return None
        denomination = extract_denomination(title, self.currency)
        if denomination is None:
            return None

        price_elem = card.find("span", class_=re.compile("title-bold"))
        if not price_elem:
            return None
        price_text = price_elem.get_text(" ", strip=True)
        price_rub = extract_price_rub(price_text)
        if price_rub is None or price_rub <= 0:
            return None

        item_id = str(card.get("product_id", "")).strip()
        if not item_id:
            return None
        href = (card.get("href") or "").strip()
        if not href:
            return None
        url = href if href.startswith("http") else f"https://plati.market{href}"

        return Offer(
            source=self.name,
            item_id=item_id,
            url=url,
            seller=self._extract_card_seller(card),
            currency=self.currency,
            denomination=denomination,
            price_rub=price_rub,
            stock=None,
            description=title,
        )

    def verify_offer(self, offer: Offer) -> VerificationResult:
        if not offer.item_id or not offer.url:
            return VerificationResult(False, "нет ID или URL товара")
        status, product, reason = self._fetch_digiseller_status(offer.item_id)
        if status == "not_found":
            return VerificationResult(False, f"товар не найден в Digiseller ({reason})")
        if status != "ok" or product is None:
            return VerificationResult(None, reason or "не удалось проверить через Digiseller API")
        if int(product.get("is_available") or 0) != 1:
            return VerificationResult(False, "товар недоступен или снят с продажи (is_available=0)")
        return VerificationResult(True, "подтверждён через Digiseller API")
