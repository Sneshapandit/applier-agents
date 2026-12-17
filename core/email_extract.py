"""Find recruiter email addresses in post text."""
from __future__ import annotations

import re

# Turn common obfuscations into a normal address first:
#   jane [at] acme [dot] com   ->  jane@acme.com
#   jane(at)acme(dot)com       ->  jane@acme.com
_AT = re.compile(r"\s*[\[\(\{<]\s*at\s*[\]\)\}>]\s*", re.IGNORECASE)
_DOT = re.compile(r"\s*[\[\(\{<]\s*dot\s*[\]\)\}>]\s*", re.IGNORECASE)

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}")

_BLOCKED_LOCAL_PARTS = ("noreply", "no-reply", "donotreply", "do-not-reply", "mailer-daemon", "postmaster")
_BLOCKED_DOMAINS = {"example.com", "example.org", "test.com", "email.com", "domain.com", "yourcompany.com", "company.com"}
_FILE_ENDINGS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")


def extract_emails(text: str) -> list[str]:
    """Return unique, lower-cased, valid-looking addresses in the order found."""
    if not text:
        return []
    cleaned = text.replace("mailto:", " ")
    cleaned = _AT.sub("@", cleaned)
    cleaned = _DOT.sub(".", cleaned)

    found: list[str] = []
    for match in _EMAIL.findall(cleaned):
        email = match.strip(".-_").lower()
        if _is_acceptable(email) and email not in found:
            found.append(email)
    return found


def _is_acceptable(email: str) -> bool:
    if email.count("@") != 1:
        return False
    local, domain = email.split("@")
    if not local or not domain or ".." in email:
        return False
    if any(local.startswith(b) for b in _BLOCKED_LOCAL_PARTS):
        return False
    if domain in _BLOCKED_DOMAINS:
        return False
    if email.endswith(_FILE_ENDINGS):  # e.g. logo@2x.png
        return False
    return True
