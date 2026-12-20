"""GGsel source — powered by `api-anything` (with direct HTML/React-Query fallback).

GGsel has no open buyer API; its catalog is embedded in React-Query payloads
(`window["__RQ_R_<hash>"].push({...})`). Through `api-anything`
(`ggsel.listCatalog`), GGsel is queried as a structured operation with
browser-tier fallback, session reuse (`api-anything login ggsel.net`), and
self-healing (`api-anything heal ggsel listCatalog`).
"""
import json
import logging
from urllib.parse import urlparse
from typing import List, Optional, Iterator

import requests

from sources.base import BaseSource, SourceFetchError, VerificationResult
from models import Offer
from utils.api_anything_bridge import ApiAnythingBridge, ApiAnythingBridgeError
from utils.http import HttpClient

logger = logging.getLogger(__name__)

_PUSH_MARKER = 'window["__RQ_R_'

# RUB-denominated per-unit price fields, most specific first. Anything not
# listed here is a different currency and must never be used as a RUB rate.
RUB_RATE_KEYS = ("price_wmr_for_one", "price_rub_for_one")

UNIT_KEYWORDS = {
    "KZT": ("KZT", "ТЕНГЕ", "₸"),
    "USD": ("USD", "$"),
    "EUR": ("EUR", "€"),
}

RATE_SANITY = {
    "KZT": (0.05, 1.0),
    "USD": (30.0, 300.0),
    "EUR": (30.0, 300.0),
}

_GEO_BLOCK_MARKERS = (
    "page unavailable in your region",
    "страница недоступна в вашем регионе",
)


def _find_json_starts(html: str) -> List[int]:
    starts = []
    idx = 0
    while True:
        idx = html.find(_PUSH_MARKER, idx)
        if idx == -1:
            break
        paren = html.find(".push(", idx)
        if paren == -1:
            break
        brace = html.find("{", paren)
        if brace != -1:
            starts.append(brace)
        idx = paren + 6
    return starts


def _extract_balanced_json(html: str, start: int) -> Optional[str]:
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(html)):
        c = html[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return html[start:i + 1]
    return None


def _iter_catalog_items(node) -> Iterator[dict]:
    if isinstance(node, dict):
        if "id_goods" in node and "unit_name" in node:
            yield node
        else:
            for v in node.values():
                yield from _iter_catalog_items(v)
    elif isinstance(node, list):
        for v in node:
            yield from _iter_catalog_items(v)


class GGSelSource(BaseSource):
    def __init__(
        self,
        cfg: dict,
        api_key: str = "",
        delay: float = 5.0,
        api_bridge: Optional[ApiAnythingBridge] = None,
    ):
        super().__init__("ggsel", cfg)
        self.client = HttpClient(delay)
        self.currency = cfg.get("currency", "KZT")
        self.api_key = api_key
        self.api_bridge = api_bridge

    def _catalog_slug(self) -> str:
        if self.cfg.get("slug"):
            return str(self.cfg["slug"]).strip("/")
        path = urlparse(self.cfg.get("url", "")).path.rstrip("/")
        if "/catalog/" in path:
            return path.split("/catalog/", 1)[1].strip("/")
        return "steam-kazakhstan-kzt"

    def fetch(self) -> List[Offer]:
        if self.api_bridge is not None:
            return self._fetch_via_api_anything()
        return self._fetch_direct_html()

    def _fetch_via_api_anything(self) -> List[Offer]:
        slug = self._catalog_slug()
        try:
            payload = self.api_bridge.call(
                "ggsel",
                "listCatalog",
                args={"slug": slug},
            )
        except ApiAnythingBridgeError as exc:
            raise SourceFetchError(str(exc)) from exc

        offers, raw_items_count = self._extract_from_payload(payload)
        if raw_items_count == 0:
            raise SourceFetchError(
                f"GGsel (api-anything): каталог '{slug}' не вернул товаров "
                "(возможно региональное ограничение или требуется `npx api-anything login ggsel.net`)"
            )
        logger.info("ggsel (api-anything): %d items extracted (from %d raw)", len(offers), raw_items_count)
        return offers

    def _extract_from_payload(self, payload) -> tuple[List[Offer], int]:
        offers: List[Offer] = []
        seen_ids = set()
        raw_items_count = 0
        for item in _iter_catalog_items(payload):
            raw_items_count += 1
            try:
                offer = self._extract(item)
            except Exception:
                logger.warning("ggsel: failed to parse an item", exc_info=True)
                continue
            if offer and offer.item_id not in seen_ids:
                seen_ids.add(offer.item_id)
                offers.append(offer)
        return offers, raw_items_count

    def _fetch_direct_html(self) -> List[Offer]:
        url = self.cfg["url"]
        try:
            resp = self.client.get_raw(url)
        except requests.RequestException as exc:
            raise SourceFetchError(f"GGsel: ошибка сети при загрузке {url}: {exc}") from exc

        if resp.status_code in (401, 403):
            server = resp.headers.get("Server", "")
            hint = f" ({server})" if server else ""
            raise SourceFetchError(
                f"GGsel вернул HTTP {resp.status_code}{hint} для {url} — доступ ограничен защитой площадки"
            )
        if resp.status_code >= 400:
            raise SourceFetchError(f"GGsel вернул HTTP {resp.status_code} для {url}")

        html = resp.text
        lowered = html.lower()
        if any(marker in lowered for marker in _GEO_BLOCK_MARKERS):
            raise SourceFetchError(
                f"GGsel: страница недоступна в текущем регионе ({url})"
            )

        starts = _find_json_starts(html)
        if not starts:
            raise SourceFetchError(
                f"GGsel: не найден встроенный каталог (__RQ_R_) на {url} — возможно изменилась вёрстка"
            )

        offers: List[Offer] = []
        seen_ids = set()
        raw_items_count = 0
        for start in starts:
            raw = _extract_balanced_json(html, start)
            if raw is None:
                continue
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue
            chunk_offers, chunk_raw = self._extract_from_payload(payload)
            raw_items_count += chunk_raw
            for offer in chunk_offers:
                if offer.item_id not in seen_ids:
                    seen_ids.add(offer.item_id)
                    offers.append(offer)

        if raw_items_count == 0:
            raise SourceFetchError(
                f"GGsel: в __RQ_R_ нет карточек товаров (id_goods/unit_name) на {url}"
            )

        logger.info("ggsel: %d items extracted (from %d raw items)", len(offers), raw_items_count)
        return offers

    def _matches_currency(self, unit_name: str) -> bool:
        upper = unit_name.upper()
        keywords = UNIT_KEYWORDS.get(self.currency.upper(), (self.currency.upper(),))
        return any(kw in upper for kw in keywords)

    def _extract(self, item: dict) -> Optional[Offer]:
        unit_name = str(item.get("unit_name") or "")
        if not self._matches_currency(unit_name):
            return None

        rate = None
        rate_key = ""
        for key in RUB_RATE_KEYS:
            value = item.get(key)
            if value is None:
                continue
            try:
                candidate = float(value)
            except (TypeError, ValueError):
                continue
            if candidate > 0:
                rate, rate_key = candidate, key
                break

        if rate is None:
            logger.warning(
                "ggsel: item %s has no usable RUB per-unit price (tried %s; available: %s)",
                item.get("id_goods"), ", ".join(RUB_RATE_KEYS),
                ", ".join(sorted(k for k in item if k.startswith("price_"))) or "none",
            )
            return None

        lo, hi = RATE_SANITY.get(self.currency.upper(), (0.0, float("inf")))
        if not (lo <= rate <= hi):
            logger.error(
                "ggsel: %s=%s for item %s is outside the plausible %s band "
                "(%.2f-%.2f ₽/unit) — skipping, likely wrong currency field",
                rate_key, rate, item.get("id_goods"), self.currency.upper(), lo, hi,
            )
            return None

        item_id = str(item.get("id_goods") or "").strip()
        if not item_id:
            return None

        url = self._product_url(item, item_id)

        stock = None
        for key in ("cnt_goods_available", "amount_available", "in_stock", "quantity"):
            value = item.get(key)
            if value is None:
                continue
            try:
                stock = float(value)
            except (TypeError, ValueError):
                continue
            break

        seller_raw = item.get("seller_name") or item.get("seller") or "Unknown"
        if isinstance(seller_raw, dict):
            seller = str(seller_raw.get("name") or seller_raw.get("login") or "Unknown")
        else:
            seller = str(seller_raw).strip() or "Unknown"

        return Offer(
            source=self.name,
            item_id=item_id,
            url=url,
            seller=seller,
            currency=self.currency.upper(),
            denomination=None,
            price_rub=rate,
            effective_rate=rate,
            stock=stock,
            description=str(item.get("name") or "").strip(),
        )

    @staticmethod
    def _product_url(item: dict, item_id: str) -> str:
        candidates = (
            item.get("url"),
            item.get("href"),
            item.get("link"),
            item.get("product_url"),
            item.get("slug"),
        )
        for raw in candidates:
            if not raw:
                continue
            value = str(raw).strip()
            if not value:
                continue
            if value.startswith(("http://", "https://")):
                parsed = urlparse(value)
                if parsed.netloc.endswith(("ggsel.net", "ggsel.com")):
                    path = parsed.path
                    if "/catalog/product/" in path:
                        return "https://ggsel.net" + path
                    if path.rstrip("/").endswith(item_id):
                        return "https://ggsel.net/en/catalog/product/" + item_id
            elif value.startswith("/catalog/product/"):
                return "https://ggsel.net/en" + value
            elif value.startswith("/en/catalog/product/"):
                return "https://ggsel.net" + value
            elif "catalog/product/" in value:
                tail = value.split("catalog/product/", 1)[1].lstrip("/")
                return "https://ggsel.net/en/catalog/product/" + tail
        return f"https://ggsel.net/en/catalog/product/{item_id}"

    def verify_offer(self, offer: Offer) -> VerificationResult:
        if not offer.url or not offer.url.startswith(("http://", "https://")):
            return VerificationResult(False, "пустой или некорректный URL")
        try:
            resp = self.client.get_raw(offer.url, timeout=10, sleep=False)
        except requests.RequestException as exc:
            return VerificationResult(None, f"ошибка сети при проверке: {exc}")

        if resp.status_code in (404, 410):
            return VerificationResult(False, f"HTTP {resp.status_code} — товар не найден")
        if resp.status_code in (401, 403):
            return VerificationResult(None, f"HTTP {resp.status_code} — защита площадки")
        if resp.status_code >= 400:
            return VerificationResult(None, f"HTTP {resp.status_code}")

        lowered = resp.text.lower()
        if any(m in lowered for m in _GEO_BLOCK_MARKERS):
            return VerificationResult(None, "региональное ограничение при проверке")
        if "товар не найден" in lowered or "product not found" in lowered:
            return VerificationResult(False, "товар удалён или не найден")
        return VerificationResult(True, "товар доступен")
