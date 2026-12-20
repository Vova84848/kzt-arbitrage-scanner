"""Configuration."""
from dataclasses import dataclass, field
from typing import Dict
import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw.strip().replace(",", "."))
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


@dataclass
class Config:
    # --- Rate engine ---
    # Your own reference rate(s): RUB per 1 unit of currency. "fixed" mode
    # compares every offer against this. Edit the number, or add more
    # currencies as you track more top-up categories.
    RATE_PROFILES: Dict[str, float] = field(default_factory=lambda: {
        "KZT": _env_float("REFERENCE_RATE_KZT", 0.18),
    })
    # Reference-rate startup mode:
    #   prompt — ask whether to enter manually or fetch from the internet
    #   auto   — fetch automatically; if the API is unavailable, ask manually (or retry in headless mode)
    #   manual — always ask for the rate
    #   config — use RATE_PROFILES without prompting
    REFERENCE_RATE_MODE: str = field(default_factory=lambda: os.getenv("REFERENCE_RATE_MODE", "prompt"))
    FX_TIMEOUT: float = 10.0
    # Refresh online FX automatically in long-running mode (seconds).
    # Set 0 to disable periodic refresh.
    FX_REFRESH_INTERVAL: int = field(default_factory=lambda: _env_int("FX_REFRESH_INTERVAL", 3600))
    # "fixed"  — only compare against RATE_PROFILES (strictly below FX/your rate)
    # "market" — only compare against this scan's own median rate
    # "both"   — run both; a lot that fires in both still yields ONE
    #            notification, with both verdicts shown side by side
    RATE_MODE: str = field(default_factory=lambda: os.getenv("RATE_MODE", "both"))
    # When True, drop offers that do not pass the fixed FX benchmark (so an
    # inflated marketplace median alone can never trigger an alert).
    REQUIRE_POSITIVE_FIXED_EDGE: bool = field(
        default_factory=lambda: _env_bool("REQUIRE_POSITIVE_FIXED_EDGE", False)
    )
    # When True, Telegram alerts fire ONLY for high-score anomalies
    # (anomaly.score >= ANOMALY_ALERT_SCORE), silencing ordinary deals.
    ANOMALY_ONLY_NOTIFICATIONS: bool = field(
        default_factory=lambda: _env_bool("ANOMALY_ONLY_NOTIFICATIONS", False)
    )

    MIN_ROI_PERCENT: float = field(default_factory=lambda: _env_float("MIN_ROI_PERCENT", 5.0))
    # Absolute floor on gross edge (RUB) for one purchase, so a 40% ROI on
    # 3 ₽ doesn't outrank a 7% ROI on 900 ₽. Computed over UNIT_BASIS for
    # per-unit rate quotes and over the lot's own denomination for Plati.
    MIN_PROFIT_RUB: float = field(default_factory=lambda: _env_float("MIN_PROFIT_RUB", 50.0))

    # Reference purchase volume for sources that quote a per-unit rate
    # (FunPay/GGsel) and therefore have no lot size of their own. Capped by
    # the seller's stock when the source reports it.
    UNIT_BASIS: Dict[str, float] = field(default_factory=lambda: {
        "KZT": 10000.0,
    })

    # --- Market comparison ---
    # Medians are ALWAYS scoped to one product kind: a Plati fixed-denomination
    # lot is never compared against a median built from FunPay per-unit rate
    # quotes, in either scope. Within a kind:
    #
    #   "per_source" — compare against other lots on the same site, falling
    #                  back to the same-kind pooled median if that site is
    #                  too thin (see ALLOW_POOLED_FALLBACK).
    #   "pooled"     — one median per (currency, kind) across all sources.
    MARKET_SCOPE: str = "per_source"
    # Fall back to the same-KIND pooled median when a single source doesn't
    # have enough listings. Never crosses product kinds. Set False to only
    # ever compare a lot against its own marketplace.
    ALLOW_POOLED_FALLBACK: bool = True

    # A median needs both enough listings AND enough independent sellers.
    # Both are counted AFTER liquidity exclusion and AFTER per-seller
    # capping, on the same product kind — i.e. they describe the sample that
    # actually gets used, not the raw row count.
    MIN_MARKET_SAMPLE: int = 5      # listings, post-capping
    MIN_MARKET_SELLERS: int = 3     # distinct sellers; 4 lots from 1 seller is not a market
    # Cap on how many listings one seller can contribute to a median, so a
    # single vendor spamming 30 near-identical lots can't define "the
    # market" and then look like an outlier against nobody but themselves.
    MAX_LOTS_PER_SELLER: int = 3
    # Don't act on a market verdict backed by a thin sample. Confidence is
    # derived from the DISTINCT SELLER count: низкая <3, средняя 3-5, высокая 6+.
    MIN_MARKET_CONFIDENCE: str = "средняя"

    # --- Price tracking ---
    TRACK_PRICE_CHANGES: bool = True
    MIN_PRICE_CHANGE_PCT: float = 1.0   # ignore sub-1% jitter
    # Re-notify a lot we already reported if its rate drops by at least
    # this much — the interesting case the old dedup silently swallowed.
    RENOTIFY_ON_DROP_PCT: float = 3.0
    PRICE_HISTORY_POINTS: int = 20       # rate points kept per lot, for the graph

    # --- Market tracking ---
    TRACK_MARKET: bool = True
    # Report a market-level move when a median shifts at least this much
    # between scans. Context for every verdict in that scope: it's the
    # difference between "this lot got cheap" and "everything got cheap".
    MARKET_SHIFT_PCT: float = 2.0
    MARKET_HISTORY_POINTS: int = 40

    # --- Anomaly scoring (0-100) ---
    # Deliberately independent of stock: a thin-stock lot is an execution
    # problem, not evidence that a price is anomalous.
    ANOMALY_ALERT_SCORE: int = field(default_factory=lambda: _env_int("ANOMALY_ALERT_SCORE", 60))
    ANOMALY_DEVIATION_CAP_PCT: float = 40.0   # deviation that scores full marks
    # Fixed-lot override: surface extreme reference-rate anomalies even when
    # MIN_PROFIT_RUB would otherwise hide a small but spectacularly cheap lot.
    ANOMALY_OVERRIDE_ROI_PERCENT: float = 300.0
    ANOMALY_OVERRIDE_DEVIATION_PCT: float = 40.0

    # --- Liquidity ---
    # Stock below this can't cover a meaningful purchase. Empty dict =
    # don't filter. Sources that don't report stock are never filtered:
    # absence of data isn't evidence of illiquidity.
    MIN_STOCK_UNITS: Dict[str, float] = field(default_factory=lambda: {
        "KZT": 1000.0,
    })
    # Illiquid lots are always excluded from median computation (they'd drag
    # the reference rate), but they are still SCORED and kept visible —
    # low stock is a liquidity flag, not an anomaly signal.
    EXCLUDE_ILLIQUID_FROM_MEDIAN: bool = True
    NOTIFY_ILLIQUID: bool = False        # keep them in output, off in Telegram

    # --- Notifications ---
    # Don't message about the same lot more often than this, no matter how
    # many events fire. Stops a lot that oscillates around
    # RENOTIFY_ON_DROP_PCT from spamming every scan.
    NOTIFY_COOLDOWN_MINUTES: int = 180
    MARKET_SHIFT_COOLDOWN_MINUTES: int = 60
    MAX_NOTIFICATIONS_PER_SCAN: int = 15   # hard ceiling per scan; 0 = unlimited

    # --- api-anything transport ---
    # Turns marketplaces without public APIs into structured, self-healing
    # operations via https://github.com/goodnight000/api-anything.
    USE_API_ANYTHING: bool = field(default_factory=lambda: _env_bool("USE_API_ANYTHING", True))
    API_ANYTHING_URL: str = field(default_factory=lambda: os.getenv("API_ANYTHING_URL", ""))
    API_ANYTHING_TOKEN: str = field(default_factory=lambda: os.getenv("API_ANYTHING_TOKEN", ""))
    API_ANYTHING_AUTO_START: bool = field(default_factory=lambda: _env_bool("API_ANYTHING_AUTO_START", True))
    API_ANYTHING_TIMEOUT: float = 60.0

    # --- Offer verification ---
    # Verify shortlisted offers (HTTP / Digiseller API) right before sending
    # Telegram alerts so deleted/404 listings are never sent.
    VERIFY_OFFERS_BEFORE_NOTIFY: bool = field(default_factory=lambda: _env_bool("VERIFY_OFFERS_BEFORE_NOTIFY", True))
    # If False, offers that couldn't be verified due to WAF/geo are kept with
    # an "unverified" flag; confirmed dead (404 / is_available=0) are always dropped.
    STRICT_VERIFICATION: bool = field(default_factory=lambda: _env_bool("STRICT_VERIFICATION", False))
    NOTIFY_ON_STARTUP: bool = field(default_factory=lambda: _env_bool("NOTIFY_ON_STARTUP", False))
    NOTIFY_MARKET_SHIFT: bool = field(default_factory=lambda: _env_bool("NOTIFY_MARKET_SHIFT", True))

    # --- Source health ---
    # Warn via Telegram when a source fails/returns nothing/returns far less
    # than usual this many scans in a row (a stale selector otherwise looks
    # like "no deals today"). DEGRADED counts towards this too.
    SOURCE_ALERT_AFTER_FAILS: int = 2
    SOURCE_ALERT_COOLDOWN_MINUTES: int = 180

    REQUEST_DELAY: float = field(default_factory=lambda: _env_float("REQUEST_DELAY", 5.0))
    SCAN_INTERVAL: int = field(default_factory=lambda: _env_int("SCAN_INTERVAL", 300))
    HISTORY_RETENTION_DAYS: int = 30   # scan_history.json stops growing forever

    # Telegram
    # Set these in a local .env file (see .env.example) or as environment variables.
    # The bot token is a secret and should never be committed to git or shared.
    TELEGRAM_TOKEN: str = field(default_factory=lambda: os.getenv("TELEGRAM_TOKEN", ""))
    TELEGRAM_CHAT_ID: str = field(default_factory=lambda: os.getenv("TELEGRAM_CHAT_ID", ""))

    # Optional auth, read from .env or environment variables if provided.
    GGSEL_API_KEY: str = field(default_factory=lambda: os.getenv("GGSEL_API_KEY", ""))
    PLATI_API_TOKEN: str = field(default_factory=lambda: os.getenv("PLATI_API_TOKEN", ""))
    PLAYEROK_COOKIES: str = field(default_factory=lambda: os.getenv("PLAYEROK_COOKIES", ""))
    PLAYEROK_TOKEN: str = field(default_factory=lambda: os.getenv("PLAYEROK_TOKEN", ""))
    FUNPAY_GOLDEN_KEY: str = field(default_factory=lambda: os.getenv("FUNPAY_GOLDEN_KEY", ""))

    # Output
    OUTPUT_JSON: str = "opportunities.json"
    OUTPUT_CSV: str = "opportunities.csv"
    HISTORY_FILE: str = "scan_history.json"


# Real marketplace endpoints.
SITES = {
    "funpay": {
        "url": "https://funpay.com/lots/1086/",   # "Пополнение Steam - любая валюта"
        "enabled": True,
        "currencies": ["kzt"],   # data-f-currency values to keep; [] = keep all
    },
    "ggsel": {
        "url": "https://ggsel.net/en/catalog/steam-kazakhstan-kzt",
        "enabled": True,
        "currency": "KZT",
    },
    "plati": {
        "url": "https://plati.market/games/steam-replenishment/997/",
        "enabled": True,
        "currency": "KZT",
        "search_queries": ["steam kzt", "steam тенге"],
        "max_products": 40,
        "api_delay": 0.15,
    },
    "playerok": {
        # Multi-seller Steam catalog parsed via GraphQL / Playwright.
        # Disabled by default when playerok.com is unreachable or requires
        # cookies/region access; set `enabled: True` to include in scans.
        "url": "https://playerok.com/apps/steam/popolnenie",
        "graphql_url": "https://playerok.com/graphql",
        "category_slug": "steam-popolnenie",
        "mode": "auto",          # "auto" (graphql -> playwright), "playwright", or "graphql"
        "enabled": False,
        "currency": "KZT",
    },
}
