#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""24/7 low-RAM entrypoint for free Python bot hosting & GitHub Actions.

Configured out-of-the-box for high-value SUPER-PLUS anomalies only:
- Loads `.env` first so hosting-panel/user settings take precedence.
- Must beat the live FX reference rate by at least MIN_ROI_PERCENT and
  MIN_PROFIT_RUB (REQUIRE_POSITIVE_FIXED_EDGE=1).
- Must score >= ANOMALY_ALERT_SCORE (65/100) to silence ordinary deals
  (ANOMALY_ONLY_NOTIFICATIONS=1).
"""
import os
import sys

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

_is_once = "--once" in sys.argv[1:]

# Default server-friendly super-anomaly settings (only applied when not set in .env / panel env).
os.environ.setdefault("PYTHONUNBUFFERED", "1")
os.environ.setdefault("HEADLESS", "1")
os.environ.setdefault("USE_API_ANYTHING", "0")
os.environ.setdefault("REFERENCE_RATE_MODE", "auto")
os.environ.setdefault("REQUIRE_POSITIVE_FIXED_EDGE", "1")
os.environ.setdefault("ANOMALY_ONLY_NOTIFICATIONS", "1")
os.environ.setdefault("ANOMALY_ALERT_SCORE", "65")
os.environ.setdefault("MIN_ROI_PERCENT", "15")
os.environ.setdefault("MIN_PROFIT_RUB", "250")
os.environ.setdefault("NOTIFY_ON_STARTUP", "0" if _is_once else "1")

from main import main  # noqa: E402


if __name__ == "__main__":
    extra_args = sys.argv[1:]
    base_args = ["--headless", "--no-api-anything"]
    if "--fx" not in extra_args and "--rate" not in extra_args:
        base_args += ["--fx", os.environ.get("REFERENCE_RATE_MODE", "auto")]
    main(base_args + extra_args)
