"""Text extraction and HTML escaping utilities.

The rule that matters here: if a value can't be tied unambiguously to a
currency keyword or an explicit unit marker, return None instead of
guessing. Ranges like "1000-5000 KZT" are also rejected because they do not
represent a single fixed denomination.
"""
import html as _html
import re
from typing import Optional

_PRICE_RE = re.compile(r"(\d[\d\s\xa0]*(?:[.,]\d+)?)\s*(?:₽|руб\.?)", re.IGNORECASE)

CURRENCY_KEYWORDS = {
    "KZT": ["kzt", "тенге", "\u20b8", "тг"],   # ₸
    "USD": ["usd", "\u0024", "доллар"],
    "TRY": ["try", "лира", "турецк"],
    "IDR": ["idr", "рупи"],
    "KRW": ["krw", "вон"],
    "UAH": ["uah", "гривн"],
}

# Detect ranges immediately adjacent to a currency keyword, e.g. "1000-5000 KZT"
# or "от 100 до 5000 тенге" — those are variable top-ups, NOT fixed lots.
_RANGE_BEFORE_RE = r"\d[\d\s]{0,11}\s*[-–—]\s*\d[\d\s]{0,11}\s*"
_RANGE_OT_DO_RE = r"(?:от\s+\d[\d\s]{0,11}\s+до\s+\d[\d\s]{0,11})\s*"


def extract_price_rub(text: str) -> Optional[float]:
    """Extract a RUB price. Requires a ₽/руб marker directly next to the number."""
    if not text:
        return None
    m = _PRICE_RE.search(text)
    if not m:
        return None
    raw = m.group(1).replace(" ", "").replace("\xa0", "").replace(",", ".")
    try:
        return float(raw)
    except ValueError:
        return None


def _kw_pattern(kw: str) -> str:
    escaped = re.escape(kw)
    if kw.isalpha():
        return rf"{escaped}(?!\w)"
    return escaped


def extract_denomination(text: str, currency: str) -> Optional[float]:
    """Extract a fixed denomination strictly adjacent to a currency keyword.

    Returns None if no unambiguous fixed denomination exists (including ranges
    like '1000-5000 KZT' or 'от 1000 до 5000 KZT').
    """
    if not text or currency not in CURRENCY_KEYWORDS:
        return None
    t = text.lower().replace("\xa0", " ")
    for kw in CURRENCY_KEYWORDS[currency]:
        kw_re = _kw_pattern(kw)
        # Reject explicit ranges next to this currency keyword.
        if re.search(_RANGE_BEFORE_RE + kw_re, t) or re.search(_RANGE_OT_DO_RE + kw_re, t):
            return None
        if re.search(rf"{kw_re}[\s:]{{0,3}}\d[\d\s]{{0,11}}\s*[-–—]\s*\d", t):
            return None

        for pattern in (
            rf"(?<!\d)(\d(?:[\d\s]{{0,10}}\d)?)\s*{kw_re}",
            rf"{kw_re}[\s:]{{0,3}}(\d(?:[\d\s]{{0,10}}\d)?)(?!\d)",
        ):
            m = re.search(pattern, t)
            if m:
                raw = m.group(1).replace(" ", "")
                try:
                    val = float(raw)
                except ValueError:
                    continue
                if 1 <= val <= 5_000_000:
                    return val
    return None


def html_escape(text: str) -> str:
    """Escape HTML special characters including quotes (safe inside attributes)."""
    if not text:
        return ""
    return _html.escape(text, quote=True)
