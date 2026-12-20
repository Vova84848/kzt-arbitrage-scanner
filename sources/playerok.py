"""Playerok source — powered by `api-anything` (with direct GraphQL/Playwright fallback).

Playerok has no public seller-listing API. Through `api-anything`:
- `playerok.listSteamItems` calls the captured GraphQL operation with automatic
  session reuse (`npx api-anything login playerok.com`), Tier-2 browser fallback,
  and self-healing (`npx api-anything heal playerok listSteamItems`).
- `playerok.listSteamPage` reads rendered `/products/...` cards via browser tier.
"""
import logging
import re
from typing import Any, Dict, Iterator, List, Optional
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from sources.base import BaseSource, SourceFetchError, VerificationResult
from models import Offer
from utils.api_anything_bridge import ApiAnythingBridge, ApiAnythingBridgeError
from utils.extractors import extract_denomination, extract_price_rub
from utils.http import HttpClient

logger = logging.getLogger(__name__)

PLAYEROK_BASE_URL = "https://playerok.com"
PLAYEROK_GRAPHQL_URL = "https://playerok.com/graphql"

RATE_SANITY = {
    "KZT": (0.05, 1.0),
    "USD": (30.0, 300.0),
    "EUR": (30.0, 300.0),
}

EXCLUDED_TITLE_MARKERS = (
    "смена региона",
    "сменить регион",
    "перевод региона",
    "region change",
    "аккаунт",
)

_GQL_ITEMS_QUERY = """
query GetSteamItems($filter: ItemFilter, $pagination: Pagination) {
  items(filter: $filter, pagination: $pagination) {
    edges {
      node {
        id
        slug
        name
        price
        rawPrice
        status
        user {
          id
          username
        }
      }
    }
  }
}
"""


def _iter_gql_item_nodes(payload) -> Iterator[dict]:
    if isinstance(payload, dict):
        if "edges" in payload and isinstance(payload["edges"], list):
            for edge in payload["edges"]:
                if isinstance(edge, dict) and isinstance(edge.get("node"), dict):
                    node = edge["node"]
                    if _looks_like_item_node(node):
                        yield node
        if _looks_like_item_node(payload):
            yield payload
            return
        for val in payload.values():
            yield from _iter_gql_item_nodes(val)
    elif isinstance(payload, list):
        for val in payload:
            yield from _iter_gql_item_nodes(val)


def _looks_like_item_node(node: dict) -> bool:
    if not isinstance(node, dict):
        return False
    has_id = bool(node.get("id") or node.get("slug") or node.get("node.id") or node.get("node.slug"))
    has_title = bool(node.get("name") or node.get("title") or node.get("node.name"))
    has_price = (
        node.get("price") is not None
        or node.get("rawPrice") is not None
        or node.get("node.price") is not None
        or node.get("node.rawPrice") is not None
    )
    return has_id and has_title and has_price


class PlayerokSource(BaseSource):
    def __init__(
        self,
        cfg: dict,
        cookies: str = "",
        token: str = "",
        delay: float = 5.0,
        api_bridge: Optional[ApiAnythingBridge] = None,
    ):
        super().__init__("playerok", cfg)
        self.client = HttpClient(delay)
        self.api_bridge = api_bridge
        self.currency = cfg.get("currency", "KZT").upper()
        self.cookies = cookies or ""
        self.token = token or ""
        self.mode = (cfg.get("mode") or "auto").strip().lower()
        self.timeout_ms = int(cfg.get("timeout_ms", 20000))

    def _headers(self) -> Dict[str, str]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Origin": PLAYEROK_BASE_URL,
            "Referer": self.cfg.get("url", PLAYEROK_BASE_URL),
        }
        if self.cookies:
            headers["Cookie"] = self.cookies
        if self.token:
            headers["Authorization"] = (
                self.token if self.token.lower().startswith("bearer ") else f"Bearer {self.token}"
            )
        return headers

    def _is_excluded_title(self, title: str) -> bool:
        low = (title or "").lower()
        return any(m in low for m in EXCLUDED_TITLE_MARKERS)

    def _normalize_node(self, node: dict) -> dict:
        """Accept both nested GraphQL nodes and flat `node.*` picked dicts from api-anything."""
        if "node.name" in node or "node.id" in node:
            return {
                "id": node.get("node.id") or node.get("id"),
                "slug": node.get("node.slug") or node.get("slug"),
                "name": node.get("node.name") or node.get("name"),
                "price": node.get("node.price") if node.get("node.price") is not None else node.get("price"),
                "rawPrice": node.get("node.rawPrice") if node.get("node.rawPrice") is not None else node.get("rawPrice"),
                "status": node.get("node.status") or node.get("status"),
                "user": {"username": node.get("node.user.username") or "Unknown"},
            }
        return node

    def _node_to_offer(self, raw_node: dict) -> Optional[Offer]:
        node = self._normalize_node(raw_node)
        status = str(node.get("status") or "").upper()
        if status and status not in ("APPROVED", "ACTIVE", "PUBLISHED", "AVAILABLE"):
            return None

        title = str(node.get("name") or node.get("title") or "").strip()
        if not title or self._is_excluded_title(title):
            return None

        denomination = extract_denomination(title, self.currency)
        if denomination is None:
            return None

        raw_price = node.get("price")
        if raw_price is None:
            raw_price = node.get("rawPrice")
        try:
            price_rub = float(raw_price)
        except (TypeError, ValueError):
            return None
        if price_rub <= 0:
            return None

        rate = price_rub / denomination
        lo, hi = RATE_SANITY.get(self.currency, (0.0, float("inf")))
        if not (lo <= rate <= hi):
            logger.debug(
                "playerok: item %s rate %.4f RUB/%s outside plausible band (%.2f-%.2f) — skipping",
                node.get("id") or node.get("slug"), rate, self.currency, lo, hi,
            )
            return None

        slug = str(node.get("slug") or "").strip()
        item_id = str(node.get("id") or slug).strip()
        if not item_id:
            return None

        raw_url = str(node.get("url") or "").strip()
        if raw_url.startswith(("http://", "https://")):
            url = raw_url
        elif raw_url.startswith("/"):
            url = urljoin(PLAYEROK_BASE_URL, raw_url)
        elif slug:
            url = f"{PLAYEROK_BASE_URL}/products/{slug}"
        else:
            return None

        user = node.get("user") or node.get("seller") or {}
        if isinstance(user, dict):
            seller = str(user.get("username") or user.get("name") or "Unknown").strip()
        else:
            seller = str(user or "Unknown").strip()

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

    def parse_graphql_payload(self, payload) -> List[Offer]:
        offers: List[Offer] = []
        seen = set()
        for node in _iter_gql_item_nodes(payload):
            offer = self._node_to_offer(node)
            if offer and offer.item_id not in seen:
                seen.add(offer.item_id)
                offers.append(offer)
        return offers

    def parse_api_page_records(self, records: List[Dict[str, Any]]) -> List[Offer]:
        offers: List[Offer] = []
        seen = set()
        lo, hi = RATE_SANITY.get(self.currency, (0.0, float("inf")))
        for rec in records:
            if not isinstance(rec, dict):
                continue
            href = str(rec.get("url") or "").strip()
            if "/products/" not in href:
                continue
            url = href if href.startswith("http") else urljoin(PLAYEROK_BASE_URL, href)
            slug = href.rstrip("/").split("/products/", 1)[-1].split("?", 1)[0]
            if not slug or slug in seen:
                continue
            text = str(rec.get("text") or rec.get("title") or "").strip()
            if not text or self._is_excluded_title(text):
                continue
            denomination = extract_denomination(text, self.currency)
            if denomination is None:
                continue
            price_rub = extract_price_rub(text)
            if price_rub is None or price_rub <= 0:
                continue
            rate = price_rub / denomination
            if not (lo <= rate <= hi):
                continue
            seen.add(slug)
            offers.append(Offer(
                source=self.name,
                item_id=slug,
                url=url,
                seller=str(rec.get("seller") or "Unknown").strip() or "Unknown",
                currency=self.currency,
                denomination=denomination,
                price_rub=price_rub,
                stock=None,
                description=text[:180],
            ))
        return offers

    def parse_catalog_html(self, html: str) -> List[Offer]:
        soup = BeautifulSoup(html, "lxml")
        offers: List[Offer] = []
        seen = set()
        for card in soup.find_all("a", href=True):
            href = (card.get("href") or "").strip()
            if "/products/" not in href:
                continue
            url = href if href.startswith("http") else urljoin(PLAYEROK_BASE_URL, href)
            slug = href.rstrip("/").split("/products/", 1)[-1].split("?", 1)[0]
            if not slug or slug in seen:
                continue

            text = card.get_text(" ", strip=True)
            if not text or self._is_excluded_title(text):
                continue

            denomination = extract_denomination(text, self.currency)
            if denomination is None:
                continue
            price_rub = extract_price_rub(text)
            if price_rub is None or price_rub <= 0:
                continue

            rate = price_rub / denomination
            lo, hi = RATE_SANITY.get(self.currency, (0.0, float("inf")))
            if not (lo <= rate <= hi):
                continue

            seller_el = card.find(attrs={"data-testid": re.compile("seller|user", re.I)})
            seller = seller_el.get_text(" ", strip=True) if seller_el else "Unknown"

            seen.add(slug)
            offers.append(Offer(
                source=self.name,
                item_id=slug,
                url=url,
                seller=seller or "Unknown",
                currency=self.currency,
                denomination=denomination,
                price_rub=price_rub,
                stock=None,
                description=text[:180],
            ))
        return offers

    def _fetch_via_api_anything(self) -> List[Offer]:
        errors = []
        slug = self.cfg.get("category_slug", "steam-popolnenie")
        try:
            payload = self.api_bridge.call(
                "playerok",
                "listSteamItems",
                args={"categorySlug": slug},
            )
            offers = self.parse_graphql_payload(payload)
            if offers:
                logger.info("playerok (api-anything): %d offers via listSteamItems", len(offers))
                return offers
            errors.append("listSteamItems вернул 0 KZT-предложений")
        except ApiAnythingBridgeError as exc:
            errors.append(str(exc))

        try:
            records = self.api_bridge.call("playerok", "listSteamPage")
            if isinstance(records, list):
                offers = self.parse_api_page_records(records)
                if offers:
                    logger.info("playerok (api-anything): %d offers via listSteamPage", len(offers))
                    return offers
            errors.append("listSteamPage вернул 0 KZT-предложений")
        except ApiAnythingBridgeError as exc:
            errors.append(str(exc))

        raise SourceFetchError("Playerok (api-anything): " + " | ".join(errors))

    def _fetch_via_graphql(self) -> List[Offer]:
        graphql_url = self.cfg.get("graphql_url", PLAYEROK_GRAPHQL_URL)
        variables = {
            "filter": {
                "gameCategorySlug": self.cfg.get("category_slug", "steam-popolnenie"),
                "status": ["APPROVED"],
            },
            "pagination": {"first": int(self.cfg.get("limit", 48))},
        }
        try:
            resp = self.client.post_raw(
                graphql_url,
                json_data={"query": _GQL_ITEMS_QUERY, "variables": variables},
                headers=self._headers(),
                timeout=15,
                sleep=False,
            )
        except requests.RequestException as exc:
            raise SourceFetchError(f"Playerok GraphQL: ошибка сети: {exc}") from exc

        if resp.status_code >= 400:
            raise SourceFetchError(f"Playerok GraphQL вернул HTTP {resp.status_code}")

        try:
            payload = resp.json()
        except ValueError as exc:
            raise SourceFetchError("Playerok GraphQL вернул невалидный JSON") from exc

        if payload.get("errors") and not payload.get("data"):
            msg = payload["errors"][0].get("message", "GraphQL error")
            raise SourceFetchError(f"Playerok GraphQL ошибка: {msg}")

        return self.parse_graphql_payload(payload)

    def _fetch_via_playwright(self) -> List[Offer]:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise SourceFetchError(
                "Playerok Playwright режим требует установленный пакет `playwright`"
            ) from exc

        url = self.cfg["url"]
        captured_payloads = []
        html = ""

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    locale="ru-RU",
                    viewport={"width": 1280, "height": 800},
                )
                if self.cookies:
                    parsed_cookies = []
                    for part in self.cookies.split(";"):
                        if "=" in part:
                            k, v = part.split("=", 1)
                            parsed_cookies.append({
                                "name": k.strip(),
                                "value": v.strip(),
                                "domain": ".playerok.com",
                                "path": "/",
                            })
                    if parsed_cookies:
                        context.add_cookies(parsed_cookies)

                page = context.new_page()

                def on_response(resp):
                    if "graphql" in resp.url.lower() and resp.status == 200:
                        try:
                            captured_payloads.append(resp.json())
                        except Exception:
                            pass

                page.on("response", on_response)
                resp = page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
                if resp and resp.status >= 400:
                    status = resp.status
                    browser.close()
                    raise SourceFetchError(f"Playerok вернул HTTP {status} для {url}")

                page.wait_for_timeout(3500)
                html = page.content()
                browser.close()
        except SourceFetchError:
            raise
        except Exception as exc:
            raise SourceFetchError(f"Playerok Playwright ошибка загрузки {url}: {exc}") from exc

        offers: List[Offer] = []
        seen = set()
        for payload in captured_payloads:
            for offer in self.parse_graphql_payload(payload):
                if offer.item_id not in seen:
                    seen.add(offer.item_id)
                    offers.append(offer)

        if not offers and html:
            for offer in self.parse_catalog_html(html):
                if offer.item_id not in seen:
                    seen.add(offer.item_id)
                    offers.append(offer)

        return offers

    def fetch(self) -> List[Offer]:
        if self.api_bridge is not None:
            return self._fetch_via_api_anything()

        errors = []
        if self.mode in ("graphql", "auto"):
            try:
                offers = self._fetch_via_graphql()
                if offers:
                    logger.info("playerok: %d offers fetched via GraphQL", len(offers))
                    return offers
                errors.append("GraphQL вернул 0 подходящих KZT-предложений")
            except SourceFetchError as exc:
                errors.append(str(exc))
                if self.mode == "graphql":
                    raise

        if self.mode in ("playwright", "auto"):
            try:
                offers = self._fetch_via_playwright()
                if offers:
                    logger.info("playerok: %d offers fetched via Playwright", len(offers))
                    return offers
                errors.append("Playwright вернул 0 подходящих KZT-предложений")
            except SourceFetchError as exc:
                errors.append(str(exc))
                if self.mode == "playwright":
                    raise

        raise SourceFetchError("Playerok недоступен: " + " | ".join(errors))

    def verify_offer(self, offer: Offer) -> VerificationResult:
        if not offer.url or not offer.url.startswith(("http://", "https://")):
            return VerificationResult(False, "пустой или некорректный URL")
        try:
            resp = self.client.get_raw(
                offer.url, headers=self._headers(), timeout=10, sleep=False,
            )
        except requests.RequestException as exc:
            return VerificationResult(None, f"ошибка сети при проверке: {exc}")

        if resp.status_code in (404, 410):
            return VerificationResult(False, f"HTTP {resp.status_code} — товар не найден")
        if resp.status_code in (401, 403):
            return VerificationResult(None, f"HTTP {resp.status_code} — защита площадки")
        if resp.status_code >= 400:
            return VerificationResult(None, f"HTTP {resp.status_code}")

        lowered = resp.text.lower()
        if "товар продан" in lowered or "товар не найден" in lowered or "страница не найдена" in lowered:
            return VerificationResult(False, "товар продан или удалён")
        return VerificationResult(True, "товар доступен")
