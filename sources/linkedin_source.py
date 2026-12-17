"""LinkedIn post discovery using the Discovery account only.

The ONLY module that may import DiscoveryIdentity (apart from core/config.py).

Safety rules:
- Reuses the saved browser profile in sessions/apple_profile/.
- Logs in with the password at most once per run, only if the session is gone.
- Slow, randomized pacing; hard cap on posts per run.
- Stops at the first login wall / CAPTCHA / checkpoint. Never bypasses it.

LinkedIn changes its page layout often. All CSS selectors live in SELECTORS
below so they can be fixed in one place when something stops matching.
"""
from __future__ import annotations

import logging
import random
import re
import time
from urllib.parse import quote

from core.config import load_discovery_identity
from core.email_extract import extract_emails
from core.utils import age_hours
from core.identity import DiscoveryIdentity
from core.models import RawPost
from sources.base import BaseJobSource, DiscoveryBlocked

log = logging.getLogger(__name__)

BASE = "https://www.linkedin.com"
RECENCY = {"past-24h": "past-24h", "past-week": "past-week"}

SELECTORS = {
    # LinkedIn's 2026 layout: obfuscated class names, so match on roles / data attributes.
    # (data-view-name='feed-full-update' is missing when the search is opened from the feed)
    "post": "[role=listitem]:has(button[aria-label^='Open control menu'])",
    "see_more": "[data-testid='expandable-text-button']",
    "text": "[data-testid='expandable-text-box']",
    "author": "[data-view-name='feed-actor']",
    "control_menu": "button[aria-label^='Open control menu']",
    "copy_link": "Copy link to post",
    "login_username": "input#username",
    "login_password": "input#password",
    "login_submit": "button[type='submit']",
}

# URL fragments that mean "stop now".
BLOCK_MARKERS = ("/checkpoint", "/challenge", "captcha", "/authwall", "/uas/login-submit")


class LinkedInSource(BaseJobSource):
    name = "linkedin"

    def __init__(self, identity: DiscoveryIdentity, cfg: dict):
        self.identity = identity
        self.search_cfg = cfg["search"]
        self.view = cfg["discovery_identity"].get("viewport", {"width": 1366, "height": 768})
        self.headless = cfg["discovery_identity"].get("headless", False)
        self.channel = cfg["discovery_identity"].get("browser_channel") or None
        self.delay_range = tuple(self.search_cfg.get("action_delay_seconds", [4, 10]))
        self.max_queries = self.search_cfg.get("max_queries_per_run", 6)
        self._password_tried = False
        self.widen_if_fewer_than = self.search_cfg.get("widen_if_fewer_than", 10)
        self.max_age_days = self.search_cfg.get("max_age_days", 3)
        self._max_age_hours = 24

    @classmethod
    def from_config(cls, cfg: dict) -> "LinkedInSource":
        return cls(load_discovery_identity(cfg), cfg)

    # ------------------------------------------------------------------ API
    def fetch_posts(self, roles, locations, keywords, max_results) -> list[RawPost]:
        from playwright.sync_api import sync_playwright  # imported here so tests don't need a browser

        posts: dict[str, RawPost] = {}
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=self.identity.profile_dir,
                headless=self.headless,
                channel=self.channel,
                viewport=self.view,
            )
            context.grant_permissions(["clipboard-read", "clipboard-write"], origin=BASE)
            try:
                page = context.pages[0] if context.pages else context.new_page()
                self._ensure_logged_in(context, page)
                queries = self.build_queries(roles, locations, keywords, self.search_cfg.get("query_templates"))[: self.max_queries]
                # Pass 1: last 24 hours. Pass 2 (only if too few): past week, kept up to max_age_days old.
                passes = [("past-24h", 24)]
                if self.search_cfg.get("recency", "past-24h") == "past-week":
                    passes = [("past-week", 24 * self.max_age_days)]
                for i, (recency, max_hours) in enumerate(passes + [("past-week", 24 * self.max_age_days)]):
                    if i == len(passes) and len(posts) >= self.widen_if_fewer_than:
                        break
                    if i > len(passes):
                        break
                    self._max_age_hours = max_hours
                    for query in queries:
                        if len(posts) >= max_results:
                            break
                        log.info("Searching LinkedIn posts (%s): %s", recency, query)
                        per_query = max(5, -(-max_results // len(queries)))   # share the budget across roles
                        for post in self._search(page, query, min(per_query, max_results - len(posts)), recency):
                            posts.setdefault(post.post_url, post)
            finally:
                context.close()
        newest_first = sorted(posts.values(), key=lambda p: age_hours(p.published_date) or 0)
        return newest_first[:max_results]

    @staticmethod
    def build_queries(roles: list[str], locations: list[str], keywords: list[str],
                      templates: list[str] | None = None) -> list[str]:
        """One short query per role, e.g. hiring "Data Engineer".

        LinkedIn's post search returns nothing once a query has a long OR list (tested Dec 2026),
        so locations and hiring phrases are filtered in pipeline/discover.py instead.
        "AI/ML Engineer" is split into "AI Engineer" and "ML Engineer".
        """
        templates = templates or ['hiring "{role}"']
        out: list[str] = []
        for role in roles:
            head, _, tail = role.partition(" ")
            variants = [f"{h} {tail}".strip() for h in head.split("/")] if "/" in head else [role]
            out += [t.format(role=v) for v in variants for t in templates]
        return list(dict.fromkeys(out))
    # -------------------------------------------------------------- internals
    def _pause(self) -> None:
        time.sleep(random.uniform(*self.delay_range))

    def _check_blocked(self, page) -> None:
        url = page.url.lower()
        if any(m in url for m in BLOCK_MARKERS):
            raise DiscoveryBlocked(f"LinkedIn security check at {page.url.split('?')[0]}")
        if page.locator("iframe[src*='captcha'], #captcha-internal").count() > 0:
            raise DiscoveryBlocked("LinkedIn CAPTCHA shown")

    def _ensure_logged_in(self, context, page) -> None:
        if self.identity.li_at_cookie:
            context.add_cookies([{
                "name": "li_at", "value": self.identity.li_at_cookie,
                "domain": ".linkedin.com", "path": "/", "secure": True, "httpOnly": True,
            }])
        page.goto(f"{BASE}/feed/", wait_until="domcontentloaded")
        self._pause()
        if "/feed" in page.url:
            return
        self._check_blocked(page)

        # Session expired: one password login attempt, never retried in a loop.
        if self._password_tried or not (self.identity.email and self.identity.password):
            raise DiscoveryBlocked("LinkedIn session expired and no password login available")
        self._password_tried = True
        log.info("Saved LinkedIn session expired; logging in once.")
        page.goto(f"{BASE}/login", wait_until="domcontentloaded")
        self._pause()
        page.fill(SELECTORS["login_username"], self.identity.email)
        page.fill(SELECTORS["login_password"], self.identity.password)
        page.click(SELECTORS["login_submit"])
        page.wait_for_load_state("domcontentloaded")
        self._pause()
        self._check_blocked(page)
        if "/feed" not in page.url:
            raise DiscoveryBlocked("LinkedIn login did not reach the feed")

    def _search(self, page, query: str, limit: int, recency: str = "past-24h") -> list[RawPost]:
        recency = RECENCY.get(recency, "past-24h")
        url = (
            f"{BASE}/search/results/content/?keywords={quote(query)}"
            f"&datePosted=%22{recency}%22&sortBy=%22date_posted%22"
        )
        page.goto(url, wait_until="domcontentloaded")
        self._pause()
        self._check_blocked(page)

        found: dict[str, RawPost] = {}
        stale_scrolls = 0
        while len(found) < limit and stale_scrolls < 3:
            before = len(found)
            for post in self._read_visible_posts(page):
                found.setdefault(post.post_url, post)
                if len(found) >= limit:
                    break
            stale_scrolls = stale_scrolls + 1 if len(found) == before else 0
            page.mouse.wheel(0, random.randint(900, 1600))
            self._pause()
            self._check_blocked(page)
        return list(found.values())

    def _read_visible_posts(self, page) -> list[RawPost]:
        results = []
        seen = self.__dict__.setdefault("_seen_cards", set())
        for card in page.locator(SELECTORS["post"]).all():
            try:   # the result list is virtualised: cards can vanish while we read them
                post = self._read_card(page, card, seen)
            except Exception as e:
                log.debug("Skipped a card: %s", e)
                continue
            if post:
                results.append(post)
        return results

    def _read_card(self, page, card, seen: set) -> RawPost | None:
        key = card.get_attribute("componentkey", timeout=3000) or ""
        if key and key in seen:
            return None
        see_more = card.locator(SELECTORS["see_more"])
        if see_more.count() > 0:
            try:
                see_more.first.click(timeout=2000)
                time.sleep(random.uniform(0.8, 1.8))
            except Exception:
                pass
        text = _first_text(card, SELECTORS["text"])
        if not text:
            return None
        when = re.search(r"\b(\d+\s?(?:m|h|d|w|mo|yr))\b\s*\u2022", _card_text(card))
        age = age_hours(when.group(1) if when else "")
        if age is not None and age > self._max_age_hours:
            seen.add(key)
            return None
        url = self._post_link(page, card)
        if not url:
            return None
        seen.add(key)
        actor = _first_text(card, SELECTORS["author"])
        return RawPost(
            source_platform="LinkedIn",
            post_url=url,
            author_name=actor.split("\n")[0].strip(),
            post_text=text,
            published_date=when.group(1) if when else "",
            emails=extract_emails(text),
        )

    def _post_link(self, page, card) -> str:
        """Posts no longer carry their URL in the page: use the post menu's 'Copy link to post'."""
        try:
            card.locator(SELECTORS["control_menu"]).first.click(timeout=3000)
            time.sleep(random.uniform(0.8, 1.5))
            page.evaluate("navigator.clipboard.writeText('')")
            page.get_by_text(SELECTORS["copy_link"], exact=True).first.click(timeout=3000)
            time.sleep(random.uniform(0.6, 1.2))
            short = (page.evaluate("navigator.clipboard.readText()") or "").strip()
        except Exception as e:
            log.debug("Could not copy post link: %s", e)
            page.keyboard.press("Escape")
            return ""
        if not short.startswith("http"):
            return ""
        try:  # lnkd.in short link -> full linkedin.com/posts/... URL
            resp = page.request.get(short, max_redirects=5, timeout=15000)
            final = resp.url.split("?")[0]
            if "linkedin.com/" in final and "lnkd.in" not in final:
                return final
        except Exception:
            pass
        return short

def _card_text(card) -> str:
    try:
        return card.inner_text(timeout=2000)
    except Exception:
        return ""


def _first_text(card, selector: str) -> str:
    loc = card.locator(selector)
    if loc.count() == 0:
        return ""
    try:
        return loc.first.inner_text(timeout=2000).strip()
    except Exception:
        return ""
