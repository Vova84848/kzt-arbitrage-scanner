#!/usr/bin/env python3
"""Deterministic local benchmark for `fast-anything` profiling and verification.

Exercises the real CPU-bound stages of PARSER without network jitter:
1. FunPay HTML row parsing & extraction
2. GGsel embedded React-Query JSON extraction & parsing
3. Denomination extraction across realistic Russian/English titles
4. Full OfferAnalyzer + RateEngine (medians, self-exclusion, anomaly, ranking)
5. PriceTracker + MarketTracker + TelegramNotifier formatting

Outputs a deterministic checksum so `fast-anything verify` proves exact parity.
"""
from __future__ import annotations

import hashlib
import json

from bs4 import BeautifulSoup

from config import Config
from core.analyzer import OfferAnalyzer
from core.market_tracker import MarketTracker
from core.notifier import TelegramNotifier
from core.price_tracker import PriceTracker
from models import Offer
from sources.funpay import FunPaySource
from sources.ggsel import GGSelSource, _extract_balanced_json, _find_json_starts, _iter_catalog_items
from utils.extractors import extract_denomination


def _build_funpay_html(count: int = 500) -> str:
    rows = []
    for i in range(count):
        rate = 0.165 + (i % 70) * 0.001
        stock = 2000 + (i * 37) % 150000
        rows.append(
            f'<a class="tc-item" href="/lots/offer?id={10000 + i}" data-f-currency="kzt">'
            f'<div class="tc-desc-text">Пополнение Steam KZT авто {i}</div>'
            f'<div class="tc-price" data-s="{rate:.6f}">{rate:.3f} <span class="unit">₽</span></div>'
            f'<div class="tc-amount">{stock}</div>'
            f'<div class="media-user-name">Seller_{i % 120}</div>'
            f'</a>'
        )
    return "<html><body>" + "".join(rows) + "</body></html>"


def _build_ggsel_html(count: int = 250) -> str:
    menu = {"mutations": [], "queries": [{"state": {"data": [{"slug": f"/cat/{i}"} for i in range(20)]}}]}
    goods = [
        {
            "id_goods": 50000 + i,
            "name": f"Пополнение Steam Казахстан KZT #{i} — моментально \"24/7\"",
            "unit_name": "KZT",
            "price_wmr_for_one": round(0.168 + (i % 55) * 0.001, 6),
            "seller_name": f"GGSeller_{i % 80}",
            "url": f"/en/catalog/product/steam-kzt-{50000 + i}",
            "cnt_goods_available": 5000 + (i * 113) % 200000,
            "extra_padding": "x" * 180,
        }
        for i in range(count)
    ]
    catalog = {"mutations": [], "queries": [{"state": {"data": goods}}]}
    return (
        '<html><body>'
        f'<script>window["__RQ_R_aaa"]=[];window["__RQ_R_aaa"].push({json.dumps(menu)});</script>'
        f'<script>window["__RQ_R_bbb"]=[];window["__RQ_R_bbb"].push({json.dumps(catalog)});</script>'
        '</body></html>'
    )


def _build_titles(count: int = 1000) -> list[str]:
    templates = [
        "Пополнение Steam 5 000 KZT быстро",
        "Steam Gift Card 10 000 тенге Казахстан",
        "Пополнение баланса 2500 тг авто",
        "Пополнение Steam 1000-5000 KZT по логину",
        "Автопополнение от 500 до 10000 тенге",
        "Код пополнения 1 000 000 KZT",
        "Пополнение Steam RUB/UAH без номинала",
    ]
    return [templates[i % len(templates)] for i in range(count)]


def run_benchmark() -> dict:
    fp_html = _build_funpay_html(1500)
    gg_html = _build_ggsel_html(500)
    titles = _build_titles(3000)

    # 1. FunPay parsing
    fp_source = FunPaySource({"url": "https://funpay.com/lots/1086/", "currencies": ["kzt"]}, delay=0)
    soup = BeautifulSoup(fp_html, "lxml")
    offers: list[Offer] = []
    for row in soup.find_all("a", class_="tc-item"):
        offer = fp_source._extract(row, "KZT")
        if offer:
            offers.append(offer)

    # 2. GGsel embedded JSON extraction + parsing
    gg_source = GGSelSource({"url": "https://ggsel.net/en/catalog/steam-kazakhstan-kzt", "currency": "KZT"}, delay=0)
    for start in _find_json_starts(gg_html):
        raw = _extract_balanced_json(gg_html, start)
        if not raw:
            continue
        payload = json.loads(raw)
        for item in _iter_catalog_items(payload):
            offer = gg_source._extract(item)
            if offer:
                offers.append(offer)

    # 3. Denomination extraction
    denom_sum = 0.0
    for title in titles:
        val = extract_denomination(title, "KZT")
        if val is not None:
            denom_sum += val

    # 4. Analysis + medians + self-exclusion + anomaly + ranking
    cfg = Config(
        RATE_PROFILES={"KZT": 0.18},
        RATE_MODE="both",
        MIN_ROI_PERCENT=5.0,
        MIN_PROFIT_RUB=50.0,
    )
    analyzer = OfferAnalyzer(cfg)
    opps = analyzer.analyze(offers)

    # 5. Trackers + Telegram formatting
    tracker = PriceTracker({})
    tracker.apply(offers)
    market = MarketTracker({})
    market.apply(analyzer.snapshot())

    notifier = TelegramNotifier(cfg)
    messages = [notifier.format_opportunity(opp) for opp in opps[:25]]

    sig_payload = json.dumps(
        {
            "offers": len(offers),
            "opps": len(opps),
            "denom_sum": round(denom_sum, 2),
            "top": [
                (o.offer.unique_id, o.primary.gross_edge_rub, o.primary.roi_pct, o.anomaly.score, o.rank_score)
                for o in opps[:15]
            ],
            "messages_len": [len(m) for m in messages],
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    digest = hashlib.sha256(sig_payload.encode("utf-8")).hexdigest()[:16]
    return {
        "offers": len(offers),
        "opps": len(opps),
        "denom_sum": round(denom_sum, 2),
        "digest": digest,
    }


if __name__ == "__main__":
    result = run_benchmark()
    print(json.dumps(result, sort_keys=True))
