"""Stage 1 + early Stage 2: find posts, keep hiring posts with an email, drop known ones."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from core.models import RawPost
from core.tracker import Tracker
from sources.base import DiscoveryBlocked

log = logging.getLogger(__name__)


@dataclass
class DiscoveryResult:
    posts: list[RawPost] = field(default_factory=list)   # new posts worth parsing
    total_found: int = 0
    no_email: int = 0
    not_hiring: int = 0
    wrong_location: int = 0
    already_seen: int = 0
    portal_posts: list[RawPost] = field(default_factory=list)   # no email, but a link to apply on a company site
    alerts: list[str] = field(default_factory=list)      # shown in the summary email


_URL = re.compile(r"https?://[^\s)\]>,]+|\blnkd\.in/[^\s)\]>,]+|\b[\w.-]+\.[a-z]{2,}/(?:careers?|jobs?|apply)[^\s)\]>,]*", re.I)
_PORTAL_WORDS = ("apply", "careers", "career", "jobs", "lnkd.in", "forms.gle", "greenhouse", "lever.co", "workday", "naukri")


def apply_links(text: str) -> list[str]:
    """Links in a post that look like a place to apply (careers page, job board, form)."""
    links = [m.group(0).rstrip(".") for m in _URL.finditer(text)]
    return [u for u in dict.fromkeys(links) if any(w in u.lower() for w in _PORTAL_WORDS)]


def location_ok(text: str, locations: list[str]) -> bool:
    """Remote roles count from any country; on-site and hybrid roles must name one of the cities."""
    text = text.lower()
    if "remote" in locations and ("remote" in text or "work from home" in text or "wfh" in text):
        return True
    cities = [loc for loc in locations if loc not in ("remote", "hybrid")]
    return any(city in text for city in cities)


def run_discovery(cfg: dict, tracker: Tracker, source=None) -> DiscoveryResult:
    s = cfg["search"]
    result = DiscoveryResult()
    if source is None:
        from sources.linkedin_source import LinkedInSource
        source = LinkedInSource.from_config(cfg)

    try:
        raw = source.fetch_posts(s["roles"], s["locations"], s["hiring_phrases"], s["max_posts_per_run"])
    except DiscoveryBlocked as e:
        log.warning("Discovery stopped: %s", e)
        result.alerts.append(f"LinkedIn discovery stopped: {e}. Log in to the discovery account by hand to clear it.")
        return result

    result.total_found = len(raw)
    phrases = [p.lower() for p in s["hiring_phrases"]]
    locations = [loc.lower() for loc in s.get("locations", [])]
    for post in raw:
        text = post.post_text.lower()
        if not any(p in text for p in phrases):
            result.not_hiring += 1
        elif locations and not location_ok(text, locations):
            result.wrong_location += 1
        elif not post.emails:
            result.no_email += 1
            if apply_links(post.post_text):
                result.portal_posts.append(post)
        elif tracker.is_known_post(post.post_url):
            result.already_seen += 1
        else:
            result.posts.append(post)
    log.info(
        "Discovery: %d found, %d new with email, %d no email, %d not hiring, %d other location, %d already seen",
        result.total_found, len(result.posts), result.no_email, result.not_hiring, result.wrong_location, result.already_seen,
    )
    return result
