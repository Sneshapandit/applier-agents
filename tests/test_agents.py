"""The agent team: order, hand-offs, a failing agent does not stop the rest, and the safety rules hold."""
from types import SimpleNamespace

from agents.base import Agent, Draft
from agents.coordinator import run_team
from agents.team import PIPELINE, MailerAgent, ReviewerAgent

CFG = {"run": {"mode": "live"}, "matching": {"min_match_score": 70}}


class Boom(Agent):
    name = "Boom"

    def run(self, bb):
        raise RuntimeError("no network")


class Note(Agent):
    name = "Note"

    def run(self, bb):
        bb.handoff("Note", "Next", "1 thing")
        return "done"


def test_pipeline_order():
    names = [cls.name for cls in PIPELINE]
    assert names == ["Inbox", "Mailer", "Scout", "Reader", "Scorer", "Writer", "Reviewer", "Mailer",
                     "Company-Site", "Reporter"]


def test_failing_agent_does_not_stop_the_team():
    bb = run_team(CFG, None, None, pipeline=[Boom, Note])
    assert any("Boom agent failed: no network" in t for s, t in bb.report.items if s == "Alerts")
    assert "Note agent: done" in bb.report.lines("Run") and bb.handoffs == ["Note -> Next: 1 thing"]


def test_no_send_turns_off_mailer_and_auto():
    bb = run_team(CFG, None, None, no_send=True, pipeline=[MailerAgent])
    assert not bb.may_send and not bb.auto
    assert "Mailer agent: sending is off this run" in bb.report.lines("Run")
    approve = run_team({"run": {"mode": "approve"}}, None, None, pipeline=[])
    assert approve.may_send and not approve.auto


class FakeTracker:
    def __init__(self):
        self.rows = []

    def is_known_post(self, url):
        return False

    def add_application(self, **f):
        self.rows.append(f)
        return f"A{len(self.rows)}"


def _draft(location, subject="SDE – Jane Doe"):
    job = SimpleNamespace(role_title="SDE", company_name="Acme", location=location, hiring_manager_name="",
                          remote_status="remote" if location == "Remote" else "onsite")
    d = SimpleNamespace(to="hr@acme.com", path="x_DRAFT.md", warnings=[], cover_pdf="c.pdf",
                        draft=SimpleNamespace(subject=subject))
    return Draft(post=SimpleNamespace(post_url=location), job=job, fit=SimpleNamespace(match_score=90),
                 out=SimpleNamespace(pdf_path="r.pdf", pages=1), d=d)


def test_reviewer_passes_good_drafts_and_holds_the_rest(monkeypatch):
    import main
    monkeypatch.setattr(main, "send_blockers", lambda cfg, job, out, d: [] if job.location == "Remote" else ["city"])
    bb = run_team(CFG, None, FakeTracker(), pipeline=[])
    bb.drafts = [_draft("Remote"), _draft("Chennai")]
    ReviewerAgent().run(bb)
    assert [r["Approve"] for r in bb.tracker.rows] == ["Y", ""]
    assert "Reviewer -> Mailer: 1 drafts passed every check" in bb.handoffs
    assert len(bb.report.lines("Held back (not sent)")) == 1
    bb2 = run_team({"run": {"mode": "approve"}}, None, FakeTracker(), pipeline=[])
    bb2.drafts = [_draft("Remote")]
    ReviewerAgent().run(bb2)
    assert bb2.tracker.rows[0]["Approve"] == ""          # approve mode: waits for Snesha's Y
