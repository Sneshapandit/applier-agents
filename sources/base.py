"""Base class every job source (LinkedIn, Naukri, Wellfound, ...) follows."""
from __future__ import annotations

from abc import ABC, abstractmethod

from core.models import RawPost


class DiscoveryBlocked(Exception):
    """The site showed a login wall, CAPTCHA or security checkpoint.

    Discovery stops for this run; the rest of the pipeline carries on and the
    summary email reports it. Never try to solve or bypass the check.
    """


class BaseJobSource(ABC):
    name: str = "base"

    @abstractmethod
    def fetch_posts(
        self,
        roles: list[str],
        locations: list[str],
        keywords: list[str],
        max_results: int,
    ) -> list[RawPost]:
        """Return up to max_results hiring posts."""
