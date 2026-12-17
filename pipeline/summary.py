"""Phase 5: the daily summary email to Snesha (plain text, fixed wording, no model)."""
from __future__ import annotations

from datetime import date

from core.identity import assert_no_discovery_leak
from core.report import Report

HEADINGS = {
    "Replies": "Replies from recruiters",
    "Sent": "Sent today",
    "New drafts to approve": "New applications waiting for your approval (put Y in Approve)",
    "Held back (not sent)": "Drafted but held back, not sent (put Y in Approve to send anyway)",
    "Follow-ups to approve": "Follow-ups waiting for your approval (put Y in Approve_Follow_Up)",
    "Apply on company site": "Ready to apply on the company site (resume, cover letter and answers in tracker\\apply_on_company_site.xlsx)",
    "Alerts": "Needs your attention",
    "Run": "About this run",
}
ORDER = ["Alerts", "Replies", "Sent", "Held back (not sent)", "New drafts to approve", "Follow-ups to approve", "Apply on company site", "Run"]


def tracker_totals(tracker) -> dict[str, int]:
    totals: dict[str, int] = {}
    for app in tracker.applications():
        status = app.get("Status") or ""
        if status == "Pending" and (app.get("Approve") or "").upper() != "Y":
            status = "Pending (waiting for you)"
        totals[status] = totals.get(status, 0) + 1
    return totals


def build_summary(report: Report, totals: dict[str, int], day: date | None = None) -> tuple[str, str]:
    """(subject, body)."""
    day = day or date.today()
    n_drafts = len(report.lines("New drafts to approve"))
    n_follow = len(report.lines("Follow-ups to approve"))
    n_replies = len(report.lines("Replies"))
    n_alerts = len(report.lines("Alerts"))
    bits = [f"{n_drafts} new draft{'s' if n_drafts != 1 else ''}"]
    if n_follow:
        bits.append(f"{n_follow} follow-up{'s' if n_follow != 1 else ''} to approve")
    if n_replies:
        bits.append(f"{n_replies} repl{'ies' if n_replies != 1 else 'y'}")
    if n_alerts:
        bits.append(f"{n_alerts} alert{'s' if n_alerts != 1 else ''}")
    subject = f"Job agent daily summary, {day:%d %b}: " + ", ".join(bits)

    parts = [f"Daily job agent run, {day:%A %d %B %Y}."]
    for section in ORDER:
        lines = report.lines(section)
        if lines:
            parts.append(f"{HEADINGS[section]}:\n" + "\n".join(f"- {x}" for x in lines))
    if not any(report.lines(s) for s in ORDER if s != "Run"):
        parts.append("Nothing new today.")
    if totals:
        parts.append("Tracker so far:\n" + "\n".join(f"- {k}: {v}" for k, v in sorted(totals.items())))
    parts.append("Drafts are in outputs\\drafts and the tracker is tracker\\applications.xlsx. "
                 "Nothing is sent to a recruiter unless you put Y next to it.")
    body = "\n\n".join(parts) + "\n"
    for text in (subject, body):
        assert_no_discovery_leak(text, where="summary email")
    return subject, body
