"""Phase 4 (part 2): reply checks and follow-ups.

1. check_replies   read-only: looks at the Gmail thread of every sent application. A message from anyone
                   but Snesha marks it Replied; a bounce marks it Failed; an out-of-office reply is only noted.
2. write_followups for applications with no reply once Follow_Up_Due_Date has come, writes the next follow-up
                   from her template: #1 after followup.window_days, a final #2 after second_followup_days more.
3. main.py --mode followup sends only the follow-ups Snesha marked Approve_Follow_Up = Y, as a reply in the
   same Gmail thread, after checking again that the recruiter has not answered in the meantime.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from email.utils import parseaddr, parsedate_to_datetime
from pathlib import Path

from core.identity import assert_no_discovery_leak

BOUNCE_SENDERS = ("mailer-daemon", "postmaster", "mail delivery")
AUTO_REPLY_WORDS = ("out of office", "automatic reply", "auto reply", "autoreply", "auto-reply", "away from")


@dataclass
class ThreadState:
    kind: str            # "replied" | "bounced" | "auto_reply" | "none"
    sender: str = ""
    when: str = ""       # YYYY-MM-DD of that message
    subject: str = ""


def _day(raw: str) -> str:
    try:
        return parsedate_to_datetime(raw).date().isoformat()
    except Exception:
        return ""


def classify_thread(messages: list[dict], my_address: str) -> ThreadState:
    """What came back in this thread, judged from the message headers only."""
    me = my_address.lower()
    state = ThreadState("none")
    for m in messages:
        name, addr = parseaddr(m.get("from", ""))
        addr = addr.lower()
        if not addr or addr == me:
            continue
        who = f"{name} <{addr}>" if name else addr
        subject = m.get("subject", "")
        if any(b in addr or b in name.lower() for b in BOUNCE_SENDERS) or "delivery status notification" in subject.lower():
            kind = "bounced"
        elif (m.get("auto_submitted", "").lower() not in ("", "no")
              or any(w in subject.lower() for w in AUTO_REPLY_WORDS)):
            kind = "auto_reply"
        else:
            return ThreadState("replied", who, _day(m.get("date", "")), subject)    # a real answer wins
        if state.kind == "none" or kind == "bounced":
            state = ThreadState(kind, who, _day(m.get("date", "")), subject)
    return state


def _add_note(app: dict, note: str) -> str:
    old = app.get("Notes") or ""
    return note if not old else (old if note in old else f"{old}; {note}")


def check_replies(mailer, tracker, my_address: str, today: date | None = None) -> list[tuple[dict, ThreadState]]:
    """Read-only on Gmail. Updates Status / Notes / Last_Checked_Date in the tracker. Returns what changed."""
    today_s = (today or date.today()).isoformat()
    changed = []
    for app in tracker.awaiting_reply():
        st = classify_thread(mailer.thread_messages(app["Gmail_Thread_ID"]), my_address)
        fields = {"Last_Checked_Date": today_s}
        if st.kind == "replied":
            fields.update(Status="Replied", Notes=_add_note(app, f"reply from {st.sender} on {st.when}"))
        elif st.kind == "bounced":
            fields.update(Status="Failed", Notes=_add_note(app, f"email bounced ({st.when}): check the address"))
        elif st.kind == "auto_reply":
            fields.update(Notes=_add_note(app, f"automatic reply from {st.sender} on {st.when}"))
        tracker.update_application(app["Application_ID"], **fields)
        if st.kind != "none":
            changed.append((app, st))
    return changed


def followup_number(app: dict) -> int:
    """1 for the first follow-up, 2 for the final note."""
    try:
        return int(app.get("Follow_Ups_Sent") or 0) + 1
    except ValueError:
        return 1


def followup_email(app: dict, candidate, tpl: dict | None = None) -> tuple[str, str]:
    """(subject, body) of the next follow-up, from Snesha's approved template (fixed wording, no model)."""
    from core.config import PROJECT_ROOT
    from pipeline.email_template import followup_email as template_followup, load_template

    tpl = tpl or load_template(PROJECT_ROOT)
    body = template_followup(followup_number(app), app, {"full_name": candidate.full_name}, tpl)
    subject = app.get("Email_Subject") or ""
    subject = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    for text in (subject, body):
        assert_no_discovery_leak(text, where="follow-up")
    return subject, body


def followup_path(app: dict, drafts_dir: Path) -> Path:
    """outputs/drafts/<same stem as the application draft>_FOLLOWUP<n>.md (+ .json)."""
    n = followup_number(app)
    note = (app.get("Notes") or "").split("draft: ", 1)
    if len(note) == 2:
        p = Path(note[1].split(";")[0].strip())
        return drafts_dir / p.name.replace("_DRAFT.md", f"_FOLLOWUP{n}.md")
    return drafts_dir / f"{app['Application_ID']}_FOLLOWUP{n}.md"


def write_followups(tracker, candidate, drafts_dir: Path, today: date | None = None, max_followups: int = 2,
                    tpl: dict | None = None) -> list[tuple[dict, Path]]:
    """Write a follow-up draft for every application that is due. Sends nothing."""
    out = []
    drafts_dir.mkdir(parents=True, exist_ok=True)
    for app in tracker.followups_due(today, max_followups):
        path = followup_path(app, drafts_dir)
        if path.exists():                 # already drafted on an earlier run
            out.append((app, path))
            continue
        subject, body = followup_email(app, candidate, tpl)
        path.write_text(
            f"# FOLLOW-UP {followup_number(app)} DRAFT - not sent\n\n"
            f"**Job:** {app.get('Role')} at {app.get('Company')}\n\n"
            f"**To:** {app.get('Recruiter_Email')}\n\n"
            f"**Subject:** {subject}\n\n"
            f"Goes as a reply in the same Gmail thread as the application sent on {app.get('Date_Applied')}. "
            f"Put Y in Approve_Follow_Up to send it.\n\n---\n\n{body}\n",
            encoding="utf-8",
        )
        path.with_suffix(".json").write_text(json.dumps(
            {"to": app.get("Recruiter_Email"), "subject": subject, "body": body,
             "thread_id": app.get("Gmail_Thread_ID")}, ensure_ascii=False, indent=2), encoding="utf-8")
        out.append((app, path))
    return out
