"""Pre-notification offer verification.

Verifies only the shortlisted opportunities right before alerting, so we confirm
that every alerted listing actually exists and has a working URL without
hammering marketplaces for hundreds of non-qualifying offers.
"""
import logging
from typing import Dict, List

from models import Opportunity
from sources.base import BaseSource

logger = logging.getLogger(__name__)


def verify_opportunities(
    opportunities: List[Opportunity],
    sources_by_name: Dict[str, BaseSource],
    strict: bool = False,
) -> List[Opportunity]:
    """Filter out listings confirmed dead/unavailable before notification.

    - `exists is True`  -> kept as verified.
    - `exists is False` -> dropped (logged clearly).
    - `exists is None`  -> kept with `"unverified"` flag unless `strict=True`.
    """
    verified: List[Opportunity] = []
    for opp in opportunities:
        source = sources_by_name.get(opp.offer.source)
        if source is None:
            if not strict:
                verified.append(opp)
            continue

        result = source.verify_offer(opp.offer)
        if result.exists is True:
            verified.append(opp)
        elif result.exists is False:
            logger.info(
                "verify: dropped %s (%s) — %s",
                opp.offer.unique_id, opp.offer.url, result.reason,
            )
        else:
            if strict:
                logger.info(
                    "verify (strict): dropped unverified %s — %s",
                    opp.offer.unique_id, result.reason,
                )
            else:
                if "unverified" not in opp.flags:
                    opp.flags.append("unverified")
                logger.info(
                    "verify: keeping %s as unverified — %s",
                    opp.offer.unique_id, result.reason,
                )
                verified.append(opp)
    return verified
