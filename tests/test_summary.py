from datetime import date

from core.report import Report
from core.tracker import Tracker
from pipeline.summary import build_summary, tracker_totals


def test_summary_lists_what_needs_her(capsys):
    r = Report()
    r.add("New drafts to approve", "SDE at Acme (Pune), match 72%, to hr@acme.com")
    r.add("Follow-ups to approve", "Data Engineer at Beta (hr@beta.in), applied 2026-12-17")
    r.add("Replies", "REPLY: SDE at Gamma from hr@gamma.com on 2026-12-18")
    r.add("Alerts", "BOUNCED: Intern at Delta")
    r.add("Run", "12 new posts -> 4 parsed jobs")
    subject, body = build_summary(r, {"Applied": 2}, day=date(2026, 12, 18))
    assert subject == "Job agent daily summary, 18 Dec: 1 new draft, 1 follow-up to approve, 1 reply, 1 alert"
    assert body.index("Needs your attention") < body.index("Replies from recruiters") < body.index("New applications waiting")
    assert "- SDE at Acme (Pune), match 72%, to hr@acme.com" in body and "- Applied: 2" in body
    assert "Nothing is sent to a recruiter unless you put Y" in body
    assert "SDE at Acme" in capsys.readouterr().out          # lines are also printed


def test_quiet_day():
    subject, body = build_summary(Report(), {}, day=date(2026, 12, 18))
    assert subject.endswith("0 new drafts") and "Nothing new today." in body


def test_totals_separate_waiting_drafts(tmp_path):
    t = Tracker(tmp_path / "a.db")
    t.add_application(Post_URL="1", Status="Pending", Approve="")
    t.add_application(Post_URL="2", Status="Pending", Approve="Y")
    t.add_application(Post_URL="3", Status="Applied")
    assert tracker_totals(t) == {"Pending (waiting for you)": 1, "Pending": 1, "Applied": 1}
