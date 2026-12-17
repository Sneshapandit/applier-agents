"""Collects what a run did, so the daily summary email can list it. Every line is also printed."""
from __future__ import annotations

from core.identity import redact_discovery

SECTIONS = [
    "Replies",
    "Sent",
    "Follow-ups to approve",
    "Held back (not sent)",
    "New drafts to approve",
    "Apply on company site",
    "Alerts",
    "Run",
]


class Report:
    def __init__(self) -> None:
        self.items: list[tuple[str, str]] = []

    def add(self, section: str, text: str, echo: bool = True) -> None:
        text = redact_discovery(text)
        if echo:
            print(text)
        self.items.append((section, text.strip()))

    def lines(self, section: str) -> list[str]:
        return [t for s, t in self.items if s == section]
