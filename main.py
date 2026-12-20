#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
KZT Arbitrage Scanner — compares real seller rates across FunPay, GGsel,
Plati and Playerok against your own reference rate and/or the market median,
verifies shortlisted listings, and notifies Telegram about real deals.

Everything reported is a GROSS EDGE: no fees, payment costs or FX spread
are modelled anywhere yet. It is not net profit.

Scan order:
    fetch  ->  health          per-source usable-offer baseline
           ->  price diff      per-lot movement, before anything filters
           ->  analyze         liquidity flags, medians, verdicts, anomaly
           ->  market diff     how the medians themselves moved
           ->  events + gate   why to speak, and whether we're allowed to
           ->  verify          confirm shortlisted listings actually exist
           ->  notify / save
"""
import argparse
import os
import sys
import time
import logging
from datetime import datetime
from typing import Dict, List, Optional

from config import Config, SITES
from models import Offer, Opportunity
from sources import FunPaySource, GGSelSource, PlayerokSource, PlatiSource
from sources.base import BaseSource
from utils.api_anything_bridge import ApiAnythingBridge, ApiAnythingBridgeError, sync_site_specs
from utils.fx import FxRate, FxRateError, fetch_rate, resolve_reference_rate
from core import (
    OfferAnalyzer, TelegramNotifier, Storage, PriceTracker, MarketTracker,
    SourceHealth, NotificationGate, verify_opportunities,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("main")


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="KZT Steam Arbitrage Scanner")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Выполнить одно сканирование и завершить работу",
    )
    parser.add_argument(
        "--fx",
        choices=("prompt", "auto", "manual", "config"),
        default=None,
        help="Режим получения курса KZT/RUB (переопределяет Config.REFERENCE_RATE_MODE)",
    )
    parser.add_argument(
        "--rate",
        type=float,
        default=None,
        help="Явно задать референсный курс KZT/RUB (например 0.18)",
    )
    parser.add_argument(
        "--no-verify",
        action="store_true",
        help="Отключить перепроверку существования объявлений перед отправкой",
    )
    parser.add_argument(
        "--include-playerok",
        action="store_true",
        help="Включить Playerok в текущем запуске (даже если отключён в config.py)",
    )
    parser.add_argument(
        "--no-api-anything",
        action="store_true",
        help="Отключить транспорт api-anything и использовать прямой HTTP/Playwright",
    )
    parser.add_argument(
        "--sync-specs",
        action="store_true",
        help="Принудительно перезаписать локальные спеки ~/.api-anything/sites/*.json из проекта",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Неинтерактивный серверный режим 24/7 (без input(), авто-повтор при сбоях сети)",
    )
    return parser.parse_args(argv)


def _site_enabled(name: str, default: bool) -> bool:
    raw = os.getenv(f"ENABLE_{name.upper()}")
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def build_sources(
    cfg: Config,
    include_playerok: bool = False,
    api_bridge: Optional[ApiAnythingBridge] = None,
) -> List[BaseSource]:
    sources: List[BaseSource] = []
    if _site_enabled("funpay", SITES["funpay"]["enabled"]):
        sources.append(FunPaySource(SITES["funpay"], cfg.REQUEST_DELAY, api_bridge=api_bridge))
    if _site_enabled("ggsel", SITES["ggsel"]["enabled"]):
        sources.append(GGSelSource(
            SITES["ggsel"], api_key=cfg.GGSEL_API_KEY, delay=cfg.REQUEST_DELAY, api_bridge=api_bridge,
        ))
    if _site_enabled("playerok", SITES["playerok"]["enabled"]) or include_playerok:
        sources.append(PlayerokSource(
            SITES["playerok"],
            cookies=cfg.PLAYEROK_COOKIES,
            token=cfg.PLAYEROK_TOKEN,
            delay=cfg.REQUEST_DELAY,
            api_bridge=api_bridge,
        ))
    if _site_enabled("plati", SITES["plati"]["enabled"]):
        sources.append(PlatiSource(SITES["plati"], cfg.REQUEST_DELAY, api_bridge=api_bridge))
    return sources


def collect_offers(cfg: Config, health: SourceHealth, sources: Optional[List[BaseSource]] = None):
    """Fetch every enabled source and record its health."""
    sources = sources if sources is not None else build_sources(cfg)
    all_offers: List[Offer] = []
    reports = []
    for source in sources:
        print(f"\n  🔍 {source.name.upper()}: {source.cfg.get('url', 'API')}")
        try:
            site_offers = source.fetch()
        except Exception as exc:
            logger.warning("%s: fetch failed: %s", source.name, exc)
            reports.append(health.record(source.name, 0, 0, error=exc))
            print(f"     └─ ❌ {exc}")
            continue
        usable = sum(1 for o in site_offers if o.rate)
        report = health.record(source.name, len(site_offers), usable)
        reports.append(report)
        note = f" ⚠️ {report.detail}" if report.detail else ""
        print(f"     └─ Получено: {len(site_offers)} (с курсом: {usable}){note}")
        all_offers.extend(site_offers)
    return all_offers, reports


def run_scan(
    cfg: Config,
    gate: NotificationGate,
    tracker: PriceTracker,
    market: MarketTracker,
    health: SourceHealth,
    sources: Optional[List[BaseSource]] = None,
):
    sources = sources if sources is not None else build_sources(cfg)
    sources_by_name: Dict[str, BaseSource] = {s.name: s for s in sources}
    analyzer = OfferAnalyzer(cfg)
    all_offers, reports = collect_offers(cfg, health, sources=sources)

    # Per-lot price movement, computed on the RAW fetch so history survives a
    # lot temporarily failing the filters.
    changes = tracker.apply(all_offers) if cfg.TRACK_PRICE_CHANGES else {}

    opportunities = analyzer.analyze(all_offers)

    # How the medians themselves moved. Must come after analyze().
    moves = market.apply(analyzer.snapshot()) if cfg.TRACK_MARKET else {}
    analyzer.attach_market_moves(opportunities, moves, market)

    for opp in opportunities:
        opp.price_change = changes.get(opp.offer.unique_id)
        opp.events = gate.build_events(opp, move=opp.market_move)

    analyzer.rank(opportunities)

    # Defer marking as seen until verification & notification actually succeed.
    candidates = gate.select(opportunities, mark_seen=False)
    if cfg.VERIFY_OFFERS_BEFORE_NOTIFY and candidates:
        print(f"\n  🔎 Проверяю существование {len(candidates)} объявлений перед отправкой...")
        to_report = verify_opportunities(
            candidates, sources_by_name, strict=cfg.STRICT_VERIFICATION,
        )
    else:
        to_report = candidates

    market_alerts = gate.market_alerts(moves, market) if moves else []
    return opportunities, to_report, market_alerts, reports


def print_opportunity(opp: Opportunity) -> None:
    o = opp.offer
    v = opp.primary
    bits = [
        f"{v.severity.upper()} [{o.source.upper()}]",
        f"край {v.gross_edge_rub:+.2f} ₽ на {v.basis_units:g} {o.currency}",
        f"курс {o.rate:.4f} vs {v.reference_rate:.4f}",
        f"ROI {v.roi_pct:.1f}%",
        f"откл. {v.deviation_pct:+.1f}%",
        f"аном. {opp.anomaly.score}/100",
    ]
    if opp.modes:
        bits.append("режимы: " + "+".join(opp.modes))
    if opp.event_types:
        bits.append("события: " + "+".join(opp.event_types))
    if opp.price_change:
        bits.append(f"цена {opp.price_change.change_pct:+.1f}%")
    if opp.flags:
        bits.append("флаги: " + "+".join(opp.flags))
    bits.append(o.seller or "—")
    print("\n  " + " | ".join(bits))
    if o.url:
        print(f"    🔗 {o.url}")


def _is_headless(args: argparse.Namespace) -> bool:
    env_flag = os.getenv("HEADLESS", "").strip().lower() in ("1", "true", "yes", "on")
    if args.headless or env_flag:
        return True
    try:
        return not sys.stdin.isatty()
    except Exception:
        return False


def _resolve_startup_fx(cfg: Config, args: argparse.Namespace, headless: bool = False) -> FxRate:
    if args.rate is not None:
        if args.rate <= 0:
            raise FxRateError("--rate должен быть больше нуля")
        return FxRate("KZT", "RUB", float(args.rate), "cli-manual", datetime.now().isoformat())

    mode = args.fx or cfg.REFERENCE_RATE_MODE
    if headless and (mode or "").strip().lower() in ("prompt", "manual"):
        mode = "auto"
    configured_rate = cfg.RATE_PROFILES.get("KZT")
    interactive = (not headless) and (not args.once or mode == "prompt")
    return resolve_reference_rate(
        mode,
        configured_rate,
        currency="KZT",
        timeout=cfg.FX_TIMEOUT,
        interactive=interactive,
    )


def main(argv: Optional[List[str]] = None):
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(line_buffering=True)
        except Exception:
            pass

    args = parse_args(argv)
    headless = _is_headless(args)
    cfg = Config()
    if args.no_verify:
        cfg.VERIFY_OFFERS_BEFORE_NOTIFY = False
    if args.no_api_anything:
        cfg.USE_API_ANYTHING = False

    if args.sync_specs:
        synced = sync_site_specs(force=True)
        print(f"🔄 Спеки api-anything синхронизированы: {', '.join(synced) or '—'}")

    notifier = TelegramNotifier(cfg)
    fx: Optional[FxRate] = None
    fx_notified_outage = False
    while fx is None:
        try:
            fx = _resolve_startup_fx(cfg, args, headless=headless)
        except FxRateError as exc:
            print(f"\n❌ Не удалось определить референсный курс KZT/RUB: {exc}")
            print("Фиксированный курс из config.py НЕ подставляется автоматически.")
            if headless and not args.once:
                if not fx_notified_outage:
                    notifier.notify_fx_error("KZT", str(exc), 0.0)
                    fx_notified_outage = True
                print("⏳ Серверный режим: повторная попытка получить онлайн-курс через 60 сек...")
                time.sleep(60)
                continue
            sys.exit(1)

    cfg.RATE_PROFILES["KZT"] = fx.rate
    fx_fetched_at = time.monotonic()

    api_bridge: Optional[ApiAnythingBridge] = None
    if cfg.USE_API_ANYTHING:
        api_bridge = ApiAnythingBridge(
            base_url=cfg.API_ANYTHING_URL or None,
            token=cfg.API_ANYTHING_TOKEN or None,
            timeout=cfg.API_ANYTHING_TIMEOUT,
            auto_start=cfg.API_ANYTHING_AUTO_START,
            sync_specs=True,
            force_sync_specs=args.sync_specs,
        )
        try:
            api_bridge.ensure_started()
        except ApiAnythingBridgeError as exc:
            print(f"\n⚠️ api-anything не запустился ({exc}) — переключаюсь на прямой HTTP/Playwright режим.")
            api_bridge.close()
            api_bridge = None

    storage = Storage(cfg)
    seen_ids = storage.load_history()
    tracker = PriceTracker(
        storage.load_price_state(),
        min_change_pct=cfg.MIN_PRICE_CHANGE_PCT,
        retention_days=cfg.HISTORY_RETENTION_DAYS,
        history_points=cfg.PRICE_HISTORY_POINTS,
    )
    market = MarketTracker(
        storage.load_market_state(),
        shift_pct=cfg.MARKET_SHIFT_PCT,
        history_points=cfg.MARKET_HISTORY_POINTS,
        retention_days=cfg.HISTORY_RETENTION_DAYS,
    )
    health = SourceHealth(state=storage.load_source_health())
    gate = NotificationGate(
        seen_ids,
        cooldown_minutes=cfg.NOTIFY_COOLDOWN_MINUTES,
        market_cooldown_minutes=cfg.MARKET_SHIFT_COOLDOWN_MINUTES,
        max_per_scan=cfg.MAX_NOTIFICATIONS_PER_SCAN,
        renotify_on_drop_pct=cfg.RENOTIFY_ON_DROP_PCT,
        anomaly_alert_score=cfg.ANOMALY_ALERT_SCORE,
        notify_illiquid=cfg.NOTIFY_ILLIQUID,
        anomaly_only=cfg.ANOMALY_ONLY_NOTIFICATIONS,
    )
    sources = build_sources(cfg, include_playerok=args.include_playerok, api_bridge=api_bridge)

    print("=" * 70)
    print("   🎁 KZT Arbitrage Scanner")
    print(f"   🔌 Транспорт: {'api-anything (локальный сервер)' if api_bridge else 'прямой HTTP/Playwright'}")
    print(f"   💱 Курсы: {cfg.RATE_PROFILES} | Режим: {cfg.RATE_MODE}")
    print(f"   🎚 Мин. ROI: {cfg.MIN_ROI_PERCENT}% | мин. край: {cfg.MIN_PROFIT_RUB} ₽ "
          f"| база: {cfg.UNIT_BASIS}")
    print(f"   📊 Медиана: {cfg.MARKET_SCOPE} (по типу товара), выборка "
          f"≥{cfg.MIN_MARKET_SAMPLE} лот. / ≥{cfg.MIN_MARKET_SELLERS} продавц., "
          f"макс. {cfg.MAX_LOTS_PER_SELLER} лот. с продавца")
    print(f"   🧪 Аномалия от {cfg.ANOMALY_ALERT_SCORE}/100 | "
          f"кулдаун {cfg.NOTIFY_COOLDOWN_MINUTES} мин | "
          f"проверка ссылок: {'да' if cfg.VERIFY_OFFERS_BEFORE_NOTIFY else 'нет'}")
    print(f"   🌐 Курс KZT/RUB: {fx.rate:.6f} | источник: {fx.source}" + (f" | дата: {fx.as_of}" if fx.as_of else ""))
    print(f"   🤖 Telegram: {'включён' if notifier.enabled else 'не настроен (вывод только в консоль)'}")
    print("   ⚠️  Все числа — условный валовой край без комиссий, не чистая прибыль")
    print("=" * 70)
    print(f"\n📋 История: {len(seen_ids)} лотов | цен: {len(tracker.state)} "
          f"| рынков: {len(market.state)}\n")

    if notifier.enabled and (cfg.NOTIFY_ON_STARTUP or (headless and not args.once)):
        notifier.notify_startup(
            rate=fx.rate,
            rate_source=fx.source,
            interval_sec=cfg.SCAN_INTERVAL,
            mode=cfg.RATE_MODE,
            sources=[s.name for s in sources],
        )

    scan_count = 0
    try:
        while True:
            scan_count += 1
            try:
                # Refresh online FX periodically so long-running scans never drift.
                if (
                    scan_count > 1
                    and fx.is_online
                    and cfg.FX_REFRESH_INTERVAL > 0
                    and (time.monotonic() - fx_fetched_at) >= cfg.FX_REFRESH_INTERVAL
                ):
                    try:
                        fx = fetch_rate("KZT", "RUB", timeout=cfg.FX_TIMEOUT)
                        cfg.RATE_PROFILES["KZT"] = fx.rate
                        fx_fetched_at = time.monotonic()
                        print(f"\n🌐 Обновлён онлайн-курс KZT/RUB: {fx.rate:.6f} ({fx.source})")
                    except FxRateError as exc:
                        print(f"\n⚠️ Не удалось обновить интернет-курс KZT/RUB: {exc}")
                        notifier.notify_fx_error("KZT", str(exc), cfg.RATE_PROFILES["KZT"])

                print(f"\n{'─' * 70}")
                print(f"🔄 Сканирование #{scan_count} | {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
                print("─" * 70)

                opportunities, to_report, market_alerts, reports = run_scan(
                    cfg, gate, tracker, market, health, sources=sources,
                )

                print(f"\n🩺 Источники: {health.summary(reports)}")
                alerting = health.select_alerts(
                    reports,
                    after_fails=cfg.SOURCE_ALERT_AFTER_FAILS,
                    cooldown_minutes=cfg.SOURCE_ALERT_COOLDOWN_MINUTES,
                )
                if alerting:
                    notifier.notify_source_health(alerting)

                if market_alerts:
                    print(f"\n📊 Сдвиг рынка: {len(market_alerts)} шт.")
                    for mm in market_alerts:
                        print(f"   {mm.scope}/{mm.kind}: {mm.previous_median:.4f} → "
                              f"{mm.current_median:.4f} ({mm.change_pct:+.1f}%)")
                    if cfg.NOTIFY_MARKET_SHIFT:
                        notifier.notify_market_shift(market_alerts)

                if opportunities:
                    print(f"\n📦 Прошли фильтры: {len(opportunities)} | к отправке: {len(to_report)}")
                    for opp in to_report:
                        print_opportunity(opp)
                        if notifier.enabled:
                            if notifier.notify(opp):
                                gate.mark_seen(opp)
                                tracker.mark_notified(opp.offer)
                        else:
                            gate.mark_seen(opp)
                            tracker.mark_notified(opp.offer)
                    storage.save_json(opportunities)
                    storage.save_csv(opportunities)
                else:
                    print("\n😴 Новых возможностей не найдено.")
                    storage.save_json([])
                    storage.save_csv([])

                tracker.prune()
                market.prune()
                storage.save_history(
                    seen_ids,
                    price_state=tracker.state,
                    market_state=market.state,
                    source_health=health.state,
                )
            except KeyboardInterrupt:
                raise
            except Exception:
                logger.exception("Неожиданная ошибка в цикле сканирования #%d", scan_count)
                if args.once:
                    raise

            if args.once:
                print("\n✅ Разовое сканирование завершено.")
                break

            print(f"\n⏳ Следующее сканирование через {cfg.SCAN_INTERVAL // 60} мин...")
            time.sleep(cfg.SCAN_INTERVAL)
    finally:
        if api_bridge is not None:
            api_bridge.close()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n👋 Остановлено пользователем.")
        sys.exit(0)
