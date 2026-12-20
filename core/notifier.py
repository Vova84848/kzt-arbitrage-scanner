"""Telegram notifications.

One lot == one message, structured around a clean arbitrage summary card:
  1. Headline: "Найдена возможность" + severity + trigger events
  2. Product & core economics: площадка, продавец, цена, объём, курс покупки,
     референсный курс, условный валовой край (без комиссий) и ROI
  3. Secondary comparison (рыночная медиана / свой курс), история изменения
     цены (sparkline), сдвиг рынка, оценка аномальности
  4. ID объявления, описание и реальная ссылка на лот
"""
import logging
from typing import List
import requests

from models import Opportunity, EVENT_EMOJI, EVENT_LABEL, KIND_LABEL
from config import Config
from utils.extractors import html_escape
from utils.sparkline import describe_history, sparkline

logger = logging.getLogger(__name__)

SOURCE_TITLE = {
    "funpay": "FunPay",
    "ggsel": "GGsel",
    "plati": "Plati",
    "playerok": "Playerok",
}

SEVERITY_EMOJI = {
    "обычное": "⚪",
    "интересно": "🟡",
    "выгодно": "🔥",
    "очень выгодно": "🚨",
    "проверить вручную": "☢️",
}

MODE_LABEL = {
    "fixed": "Референсный курс",
    "market": "Рыночная медиана",
}

FLAG_LABEL = {
    "illiquid": "⚠️ Мало остатка — вряд ли исполнимо в объёме",
    "unknown_stock": "❔ Остаток неизвестен",
    "unverified": "❔ Не удалось перепроверить ссылку (ограничение площадки)",
}

ANOMALY_COMPONENT_LABEL = {
    "deviation": "отклонение",
    "tightness": "плотность рынка",
    "confidence": "достоверность медианы",
    "corroboration": "согласие с твоим курсом",
    "reference_deviation": "отклонение от эталона",
    "reference_roi": "экстремальный ROI",
}


def _fmt_space_int(value: float) -> str:
    return f"{int(round(value)):,}".replace(",", " ")


def _fmt_rub(value: float, signed: bool = False) -> str:
    sign = "+" if signed and value > 0 else ("-" if value < 0 else "")
    abs_val = abs(value)
    if abs(abs_val - round(abs_val)) < 1e-2:
        body = _fmt_space_int(abs_val)
    else:
        body = f"{abs_val:,.2f}".replace(",", " ").replace(".", ",")
    return f"{sign}{body} ₽"


def _fmt_units(value: float, currency: str) -> str:
    if abs(value - round(value)) < 1e-3:
        body = _fmt_space_int(value)
    else:
        body = f"{value:,.2f}".replace(",", " ").replace(".", ",")
    return f"{body} {currency}"


def _fmt_rate(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    if "." not in text:
        text += ".00"
    elif len(text.split(".")[1]) < 2:
        text += "0"
    return text.replace(".", ",") + " ₽"


def _fmt_pct(value: float, signed: bool = False) -> str:
    sign = "+" if signed and value > 0 else ""
    return f"{sign}{value:.1f}%".replace(".", ",")


class TelegramNotifier:
    def __init__(self, cfg: Config = None):
        self.cfg = cfg or Config()
        self.enabled = bool(self.cfg.TELEGRAM_TOKEN and self.cfg.TELEGRAM_CHAT_ID)
        self.base_url = f"https://api.telegram.org/bot{self.cfg.TELEGRAM_TOKEN}"

    def send(self, message: str) -> bool:
        if not self.enabled:
            return False
        try:
            resp = requests.post(
                f"{self.base_url}/sendMessage",
                data={
                    "chat_id": self.cfg.TELEGRAM_CHAT_ID,
                    "text": message,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                },
                timeout=10,
            )
            if resp.status_code != 200:
                logger.warning("telegram: HTTP %s: %s", resp.status_code, resp.text[:200])
                return False
            return True
        except requests.RequestException:
            logger.warning("telegram: send failed", exc_info=True)
            return False

    # ---------- message parts ----------

    def _header(self, opp: Opportunity) -> List[str]:
        o = opp.offer
        primary = opp.primary
        emoji = SEVERITY_EMOJI.get(primary.severity, "🔥")
        severity_title = primary.severity[:1].upper() + primary.severity[1:]
        reasons = " · ".join(
            f"{EVENT_EMOJI.get(e.type, '•')} {EVENT_LABEL.get(e.type, e.type)}"
            for e in opp.events
        )
        headline = "СУПЕР-АНОМАЛИЯ" if (opp.anomaly and opp.anomaly.score >= 80) else "Найдена возможность"
        lines = [
            f"{emoji} <b>{headline}</b>",
            f"<b>{html_escape(severity_title)}</b> · Пополнение Steam {html_escape(o.currency)}",
        ]
        if reasons:
            lines.append(f"<i>{reasons}</i>")
        lines.append("")
        return lines

    def _summary_block(self, opp: Opportunity) -> List[str]:
        o = opp.offer
        primary = opp.primary
        rate = o.rate or 0.0
        source_name = SOURCE_TITLE.get(o.source, o.source.upper())
        ref_label = MODE_LABEL.get(primary.mode, "Референсный курс")

        lines = [
            f"Площадка: <b>{html_escape(source_name)}</b> ({KIND_LABEL.get(o.kind, o.kind)})",
            f"Продавец: <b>{html_escape(o.seller) or '—'}</b>",
            f"Цена: <b>{_fmt_rub(primary.actual_rub)}</b>",
            f"Объём: <b>{_fmt_units(primary.basis_units, o.currency)}</b>",
            f"Курс покупки: <b>{_fmt_rate(rate)}</b>",
            f"{ref_label}: <b>{_fmt_rate(primary.reference_rate)}</b>",
        ]
        if o.stock is not None:
            lines.append(f"Остаток: {_fmt_units(o.stock, o.currency)}")

        lines += [
            "",
            f"<b>{_fmt_rub(primary.gross_edge_rub, signed=True)}</b> "
            f"(ROI {_fmt_pct(primary.roi_pct, signed=True)} · откл. {_fmt_pct(primary.deviation_pct, signed=True)})",
            "⚠️ <i>Условный валовой край, без комиссий (не чистая прибыль)</i>",
        ]
        if primary.mode == "market" and opp.fixed is not None and not opp.fixed.passed and opp.fixed.gross_edge_rub < 0:
            lines.append(
                f"⚠️ <i>Дешевле медианы площадки, но дороже референсного курса ({_fmt_rate(opp.fixed.reference_rate)})</i>"
            )

        for flag in opp.flags:
            label = FLAG_LABEL.get(flag)
            if label:
                lines.append(label)
        return lines

    def _secondary_verdicts_block(self, opp: Opportunity) -> List[str]:
        """Show comparison details for market/fixed verdicts alongside the main card."""
        o = opp.offer
        primary = opp.primary
        lines: List[str] = []
        for v in opp.verdicts:
            if v is primary and v.mode != "market":
                continue
            if v is primary and v.mode == "market" and v.sample_size:
                scope = "все площадки" if v.scope == "__all__" else SOURCE_TITLE.get(v.scope, v.scope)
                lines.append(
                    f"📊 Медиана ({html_escape(scope)}): {v.seller_count} продавц. / "
                    f"{v.sample_size} лот., разброс {_fmt_pct(v.spread_pct)}, "
                    f"достоверность: {v.confidence}"
                )
                continue
            if v is primary:
                continue

            label = MODE_LABEL.get(v.mode, v.mode)
            mark = "✅" if v.passed else "➖"
            lines.append(
                f"{mark} {label}: {_fmt_rate(v.reference_rate)} → "
                f"край {_fmt_rub(v.gross_edge_rub, signed=True)} | "
                f"ROI {_fmt_pct(v.roi_pct, signed=True)} | "
                f"откл. {_fmt_pct(v.deviation_pct, signed=True)}"
            )
            if v.mode == "market" and v.sample_size:
                scope = "все площадки" if v.scope == "__all__" else SOURCE_TITLE.get(v.scope, v.scope)
                lines.append(
                    f"   └─ {html_escape(scope)}: {v.seller_count} продавц. / "
                    f"{v.sample_size} лот., разброс {_fmt_pct(v.spread_pct)}, "
                    f"достоверность: {v.confidence}"
                )
            if not v.passed and v.blocked_reason:
                lines.append(f"   └─ не учитываем: {html_escape(v.blocked_reason)}")
        return ([""] + lines) if lines else []

    def _history_block(self, opp: Opportunity) -> List[str]:
        pc = opp.price_change
        if not pc:
            return []
        arrow = "🔻" if pc.change_pct < 0 else "🔺"
        lines = [
            "",
            f"{arrow} Изменение цены: {_fmt_rate(pc.previous_rate)} → {_fmt_rate(pc.current_rate)} "
            f"({_fmt_pct(pc.change_pct, signed=True)})",
        ]
        chart = describe_history(pc.history, unit=f"₽/{opp.offer.currency}")
        if chart:
            lines.append(f"   📈 {chart} за {pc.scans_tracked} скан.")
        total = pc.total_change_pct
        if total is not None and abs(total) >= 0.1:
            lines.append(f"   ↳ с первого показа: {_fmt_pct(total, signed=True)}")
        return lines

    def _market_move_block(self, opp: Opportunity) -> List[str]:
        mm = opp.market_move
        if not mm:
            return []
        arrow = "🔻" if mm.change_pct < 0 else "🔺"
        scope = "все площадки" if mm.scope == "__all__" else SOURCE_TITLE.get(mm.scope, mm.scope)
        lines = [
            "",
            f"{arrow} Рынок ({html_escape(scope)}): медиана "
            f"{_fmt_rate(mm.previous_median)} → {_fmt_rate(mm.current_median)} "
            f"({_fmt_pct(mm.change_pct, signed=True)})",
        ]
        chart = sparkline(mm.history)
        if chart:
            lines.append(f"   📉 {chart}")
        if mm.change_pct > 0:
            lines.append("   ↳ рынок подорожал — часть «выгоды» может быть сдвигом рынка")
        return lines

    def _anomaly_block(self, opp: Opportunity) -> List[str]:
        a = opp.anomaly
        if not a or a.score < 30:
            return []
        parts = ", ".join(
            f"{ANOMALY_COMPONENT_LABEL.get(k, k)} {v:g}"
            for k, v in a.components.items() if v
        )
        lines = ["", f"🧪 <b>Аномальность: {a.score}/100</b> — {html_escape(a.label)}"]
        if parts:
            lines.append(f"   └─ {parts}")
        return lines

    # ---------- messages ----------

    def format_opportunity(self, opp: Opportunity) -> str:
        o = opp.offer
        lines = self._header(opp)
        lines += self._summary_block(opp)
        lines += self._secondary_verdicts_block(opp)
        lines += self._history_block(opp)
        lines += self._market_move_block(opp)
        lines += self._anomaly_block(opp)

        lines.append("")
        if o.item_id:
            lines.append(f"ID объявления: <code>{html_escape(o.item_id)}</code>")
        if o.description:
            lines.append(f"📝 {html_escape(o.description[:150])}")
        if o.url:
            lines.append(f'🔗 <a href="{html_escape(o.url)}">Открыть объявление</a>')
        return "\n".join(lines)

    def notify(self, opp: Opportunity) -> bool:
        return self.send(self.format_opportunity(opp))

    def notify_market_shift(self, moves) -> bool:
        if not moves:
            return False
        lines = ["📊 <b>СДВИГ РЫНКА</b>", ""]
        for mm in moves:
            arrow = "🔻" if mm.change_pct < 0 else "🔺"
            scope = "все площадки" if mm.scope == "__all__" else SOURCE_TITLE.get(mm.scope, mm.scope)
            lines.append(
                f"{arrow} <b>{html_escape(scope)}</b> "
                f"({KIND_LABEL.get(mm.kind, mm.kind)}, {mm.currency}): "
                f"{_fmt_rate(mm.previous_median)} → {_fmt_rate(mm.current_median)} "
                f"({_fmt_pct(mm.change_pct, signed=True)}), выборка {mm.sample_size}"
            )
            chart = sparkline(mm.history)
            if chart:
                lines.append(f"   {chart}")
        lines += ["", "Стоит проверить актуальность референсного курса."]
        return self.send("\n".join(lines))

    def notify_source_health(self, reports) -> bool:
        alarming = [r for r in reports if r.alarming]
        if not alarming:
            return False
        lines = ["⚠️ <b>ПРОБЛЕМА С ПЛОЩАДКАМИ</b>", ""]
        for r in alarming:
            reason = r.error or r.detail or r.status
            name = SOURCE_TITLE.get(r.name, r.name)
            lines.append(
                f"• <b>{html_escape(name)}</b>: {html_escape(str(reason))} "
                f"[подряд: {r.fails}]"
            )
        lines += ["", "Площадка перестала отдавать данные — проверь доступность или селекторы."]
        return self.send("\n".join(lines))

    def notify_fx_error(self, currency: str, error: str, current_rate: float) -> bool:
        lines = [
            "⚠️ <b>ПРОБЛЕМА С КУРСОМ ВАЛЮТ</b>",
            "",
            f"Не удалось обновить интернет-курс <b>{html_escape(currency)}/RUB</b>.",
            f"Причина: {html_escape(error[:300])}",
        ]
        if current_rate > 0:
            lines.append(
                f"Текущий курс в памяти: <b>{_fmt_rate(current_rate)}</b> (фиксированный курс из config.py НЕ подставляется)."
            )
        else:
            lines.append("Фиксированный курс из config.py НЕ подставляется — жду восстановления онлайн-курса.")
        return self.send("\n".join(lines))

    def notify_startup(self, rate: float, rate_source: str, interval_sec: int, mode: str, sources: List[str]) -> bool:
        src_list = ", ".join(SOURCE_TITLE.get(s, s) for s in sources) or "—"
        lines = [
            "✅ <b>KZT Arbitrage Scanner запущен 24/7</b>",
            "",
            f"Площадки: <b>{html_escape(src_list)}</b>",
            f"Курс KZT/RUB: <b>{_fmt_rate(rate)}</b> ({html_escape(rate_source)})",
            f"Режим: <b>{html_escape(mode)}</b> · интервал: <b>{max(1, interval_sec // 60)} мин</b>",
        ]
        return self.send("\n".join(lines))
