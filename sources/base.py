"""Base source interface — every marketplace source implements `fetch`."""
from dataclasses import dataclass
import logging
from abc import ABC, abstractmethod
from typing import List, Optional
from models import Offer

logger = logging.getLogger(__name__)


class SourceFetchError(RuntimeError):
    """Raised when a marketplace fails systemically (HTTP error, block,
    timeout, or broken/stale page structure)."""


@dataclass(frozen=True)
class VerificationResult:
    """Result of checking whether a specific listing actually exists.

    `exists`:
      - True  : confirmed active / purchasable
      - False : confirmed missing, deleted, or sold out
      - None  : inconclusive (e.g. transient network issue or WAF/geo block)
    """
    exists: Optional[bool]
    reason: str = ""


class BaseSource(ABC):
    def __init__(self, name: str, cfg: dict):
        self.name = name
        self.cfg = cfg

    @abstractmethod
    def fetch(self) -> List[Offer]:
        """Fetch and return all offers currently visible from this source.

        A single malformed row may be skipped (log a warning and move on),
        but a systemic failure — bad response, no rows found, selector no
        longer matching — must raise `SourceFetchError` (never swallow it
        into a silent empty list).
        """
        raise NotImplementedError

    def verify_offer(self, offer: Offer) -> VerificationResult:
        """Verify that `offer` still exists and is reachable at its real URL."""
        if not offer.url or not offer.url.startswith(("http://", "https://")):
            return VerificationResult(False, "некорректный или пустой URL")
        return VerificationResult(None, "проверка не реализована для источника")
