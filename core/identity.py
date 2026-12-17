"""Identity firewall: keeps the Discovery account and the Candidate apart.

- DiscoveryIdentity: the secondary LinkedIn account used ONLY for finding posts.
- CandidateIdentity: your real contact details, used for resumes and emails.

Any text that leaves the program (LLM prompts, emails, PDFs, tracker cells,
log lines) must pass assert_no_discovery_leak() first.
"""
from __future__ import annotations

from dataclasses import dataclass


class IdentityLeakError(Exception):
    """Raised when Discovery-account details show up in outbound text."""


@dataclass(frozen=True)
class DiscoveryIdentity:
    alias: str
    email: str
    password: str
    li_at_cookie: str
    profile_url: str
    profile_dir: str

    @property
    def aliases(self) -> list[str]:
        """LINKEDIN_SCRAPER_ALIAS may list several names, comma-separated."""
        return [a.strip() for a in self.alias.split(",") if a.strip()]

    def __repr__(self) -> str:  # never print secrets by accident
        return f"DiscoveryIdentity(alias=<hidden>, profile_dir={self.profile_dir!r})"


@dataclass(frozen=True)
class CandidateIdentity:
    first_name: str
    middle_name: str
    last_name: str
    email: str
    phone: str
    location: str
    linkedin_url: str
    github_url: str
    portfolio_url: str

    @property
    def full_name(self) -> str:
        parts = [self.first_name, self.middle_name, self.last_name]
        return " ".join(p.strip() for p in parts if p and p.strip())

    @property
    def file_name_part(self) -> str:
        """Name as used in PDF file names, e.g. 'Jane_Q_Doe'."""
        return "_".join(self.full_name.split())


# ---------------------------------------------------------------------------
# Leak guard. config.py registers the forbidden strings once at startup, so
# modules that may not import DiscoveryIdentity can still call the guard.
# ---------------------------------------------------------------------------
_FORBIDDEN: list[str] = []


def register_discovery_secrets(identity: DiscoveryIdentity) -> None:
    """Remember every Discovery value that must never appear in outbound text."""
    global _FORBIDDEN
    values = [*identity.aliases, identity.email, identity.profile_url]
    # The profile slug (e.g. "jane-doe-b123") on its own, too.
    if identity.profile_url and "/in/" in identity.profile_url:
        values.append(identity.profile_url.rstrip("/").split("/in/")[-1])
    # Also catch the profile URL without protocol / trailing slash.
    if identity.profile_url:
        bare = identity.profile_url.lower().split("://")[-1].replace("www.", "").rstrip("/")
        values.append(bare)
        bare = "linkedin.com/in/" + bare.split("/in/")[-1]
        values.append(bare)
    _FORBIDDEN = sorted({v.strip().lower() for v in values if v and v.strip()}, key=len, reverse=True)


def find_discovery_leak(text: str) -> str | None:
    """Return the forbidden value found in text, or None."""
    if not text:
        return None
    lowered = text.lower()
    for value in _FORBIDDEN:
        if _contains_word(lowered, value):
            return value
    return None


def assert_no_discovery_leak(text: str, where: str = "outbound text") -> str:
    """Raise IdentityLeakError if text contains Discovery details. Returns text unchanged."""
    found = find_discovery_leak(text)
    if found:
        raise IdentityLeakError(f"Discovery identity detail found in {where}. Refusing to continue.")
    return text


def redact_discovery(text: str) -> str:
    """Replace Discovery details with [REDACTED]. Used for log lines only."""
    if not text:
        return text
    result = text
    for value in _FORBIDDEN:
        start = result.lower().find(value)
        while start != -1:
            result = result[:start] + "[REDACTED]" + result[start + len(value):]
            start = result.lower().find(value, start + len("[REDACTED]"))
    return result


def _contains_word(haystack: str, needle: str) -> bool:
    """Match a short alias like 'apple' only as a whole word (so 'pineapple' is fine)."""
    start = haystack.find(needle)
    while start != -1:
        before = haystack[start - 1] if start > 0 else " "
        end = start + len(needle)
        after = haystack[end] if end < len(haystack) else " "
        if not (before.isalnum() or after.isalnum()):
            return True
        start = haystack.find(needle, start + 1)
    return False
