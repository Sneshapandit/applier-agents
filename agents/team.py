"""The ten agents. Each reuses the same tested code as the single-program run, so they work the same way."""
from __future__ import annotations

import json
from datetime import date, datetime

from agents.base import Agent, Blackboard, Draft
from core.config import resolve_path


class InboxAgent(Agent):
    name, role = "Inbox", "Reads Gmail for replies and bounces; writes and sends due follow-ups in the same thread"

    def run(self, bb: Blackboard) -> str:
        from main import followup
        before = len(bb.report.items)
        followup(bb.cfg, bb.candidate, bb.tracker, send=bb.may_send, report=bb.report, auto=bb.auto)
        new = bb.report.items[before:]
        replies = sum(1 for s, _ in new if s == "Replies")
        sent = sum(1 for s, t in new if s == "Sent" and t.startswith("Follow-up"))
        return f"{replies} replies, {sent} follow-ups sent"


class MailerAgent(Agent):
    name, role = "Mailer", "Sends applications marked Approve = Y (by Snesha or the Reviewer), within the daily limit"

    def run(self, bb: Blackboard) -> str:
        if not bb.may_send:
            return "sending is off this run"
        from main import send_approved
        before = len(bb.report.items)
        send_approved(bb.cfg, bb.candidate, bb.tracker, report=bb.report)
        sent = sum(1 for s, t in bb.report.items[before:] if s == "Sent" and t.startswith("Application"))
        return f"{sent} applications sent"


class ScoutAgent(Agent):
    name, role = "Scout", "Finds new LinkedIn hiring posts on the discovery account (or loads saved posts)"

    def run(self, bb: Blackboard) -> str:
        from core.models import RawPost
        from pipeline.discover import run_discovery
        if bb.input_file:
            data = json.loads(open(bb.input_file, encoding="utf-8").read())
            bb.posts = [p for p in (RawPost.model_validate(x) for x in data) if not bb.tracker.is_known_post(p.post_url)]
        else:
            result = run_discovery(bb.cfg, bb.tracker)
            bb.posts, bb.portal_posts = result.posts, result.portal_posts
            for alert in result.alerts:
                bb.report.add("Alerts", alert)
        bb.handoff(self.name, "Reader", f"{len(bb.posts)} new posts with an email")
        if bb.portal_posts:
            bb.handoff(self.name, "Company-Site", f"{len(bb.portal_posts)} posts that say apply on the company site")
        return f"{len(bb.posts)} posts with an email, {len(bb.portal_posts)} company-site posts"


class ReaderAgent(Agent):
    name, role = "Reader", "Reads each post with the AI: role, company, skills, years, contact email; drops duplicates"

    def run(self, bb: Blackboard) -> str:
        from pipeline.parse import parse_posts
        if not bb.posts:
            return "nothing to read"
        res = parse_posts(bb.posts, bb.llm(), bb.tracker, bb.cfg)
        bb.parsed = res.jobs
        for e in res.errors:
            bb.report.add("Alerts", e)
        bb.handoff(self.name, "Scorer", f"{len(bb.parsed)} jobs")
        return f"{len(bb.parsed)} jobs, {res.skipped} skipped (duplicates or not jobs)"


class ScorerAgent(Agent):
    name, role = "Scorer", "Scores each job against the resume (skills by code, fit and level by the AI) and ranks them"

    def run(self, bb: Blackboard) -> str:
        from main import rank_key
        from pipeline.score import score_jobs
        if not bb.parsed:
            return "nothing to score"
        resume, portfolio, synonyms = bb.resume_inputs()
        to_apply, errors = score_jobs(bb.parsed, resume, portfolio, bb.llm(), bb.tracker, bb.cfg, synonyms)
        for e in errors:
            bb.report.add("Alerts", e)
        bb.ranked = sorted(to_apply, key=lambda x: rank_key(bb.cfg, x[0].job.role_title, x[1].match_score))
        out_dir = resolve_path(bb.cfg, "drafts_dir").parent / "scored"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"{datetime.now():%Y-%m-%d_%H%M}.json"
        out.write_text(json.dumps([{"post": i.post.model_dump(), "job": i.job.model_dump(), "fit": f.model_dump()}
                                   for i, f in bb.ranked], indent=2, ensure_ascii=False), encoding="utf-8")
        bb.scored_file = str(out)
        threshold = bb.cfg["matching"]["min_match_score"]
        bb.report.add("Run", f"{len(bb.posts)} new posts -> {len(bb.parsed)} jobs, {len(bb.ranked)} scored above {threshold}%",
                      echo=False)
        bb.handoff(self.name, "Writer", f"{len(bb.ranked)} jobs above {threshold}%, best first")
        return f"{len(bb.ranked)} of {len(bb.parsed)} above {threshold}%"


class WriterAgent(Agent):
    name, role = "Writer", "Tailors the one-page resume and writes the cover letter (AI) and the email (approved template)"

    def run(self, bb: Blackboard) -> str:
        from pipeline.draft import draft_application
        from pipeline.tailor import tailor_resume
        limit = int(bb.cfg.get("daily", {}).get("max_new_drafts", 5))
        resume = bb.resume_inputs()[0]
        for item, fit in bb.ranked[:limit]:
            post, job = item.post, item.job
            company = "".join(ch for ch in job.company_name if ch.isalnum()) or "Company"
            stem = f"{bb.candidate.file_name_part}_Resume_{company}_{datetime.now():%Y%m%d}"
            try:
                out = tailor_resume(job, resume, bb.template(), resolve_path(bb.cfg, "resumes_dir"), bb.llm(), stem)
                d = draft_application(post, job, fit, resume, bb.llm(), resolve_path(bb.cfg, "drafts_dir"), stem,
                                      out.pdf_path, headline_tex=out.headline, letter_dir=resolve_path(bb.cfg, "resumes_dir"))
            except Exception as e:
                bb.report.add("Alerts", f"Writer could not draft {job.role_title} at {job.company_name}: {e}")
                continue
            if not d.to:
                bb.report.add("Alerts", f"Drafted {job.role_title} at {job.company_name}, but the post has no email address",
                              echo=False)
                continue
            bb.drafts.append(Draft(post, job, fit, out, d))
        bb.handoff(self.name, "Reviewer", f"{len(bb.drafts)} drafts")
        return f"{len(bb.drafts)} drafts written"


class ReviewerAgent(Agent):
    name, role = "Reviewer", "Checks every draft (1-page resume, PDFs, no invented numbers, subject, city) and decides send or hold"

    def run(self, bb: Blackboard) -> str:
        from main import send_blockers
        passed = held = waiting = 0
        for dr in bb.drafts:
            if bb.tracker.is_known_post(dr.post.post_url):
                continue
            dr.held = send_blockers(bb.cfg, dr.job, dr.out, dr.d)
            ok = bb.auto and not dr.held
            line = f"{dr.job.role_title} at {dr.job.company_name} ({dr.job.location}), match {dr.fit.match_score}%, to {dr.d.to}"
            dr.app_id = bb.tracker.add_application(
                Date_Applied="", Source_Platform="LinkedIn", Company=dr.job.company_name, Role=dr.job.role_title,
                Location=dr.job.location, Hiring_Manager_Name=dr.job.hiring_manager_name, Recruiter_Email=dr.d.to,
                Post_URL=dr.post.post_url, Match_Score=dr.fit.match_score, Resume_File_Path=dr.out.pdf_path or "",
                Cover_Letter_File_Path=dr.d.cover_pdf or "", Email_Subject=dr.d.draft.subject, Status="Pending",
                Approve="Y" if ok else "",
                Notes=f"draft: {dr.d.path}" + (f"; checks: {'; '.join(dr.d.warnings)}" if dr.d.warnings else "")
                      + (f"; held: {'; '.join(dr.held)}" if dr.held else "") + "; reviewed by Reviewer agent")
            if ok:
                passed += 1
            elif dr.held:
                held += 1
                bb.report.add("Held back (not sent)", f"{line}. Why: {'; '.join(dr.held)}", echo=False)
            else:
                waiting += 1
                bb.report.add("New drafts to approve", line, echo=False)
        if passed:
            bb.handoff(self.name, "Mailer", f"{passed} drafts passed every check")
        note = "" if bb.auto else (" (sending is off this run)" if not bb.may_send else " (approve mode: waiting for your Y)")
        return f"{passed} passed, {held} held back, {waiting} waiting for your Y{note}"


class CompanySiteAgent(Agent):
    name, role = "Company-Site", "Reads job-alert emails (Naukri, Indeed, ...), scores them, prepares 80%+ jobs in the workbook"

    def run(self, bb: Blackboard) -> str:
        from main import site_jobs
        from pipeline.site_jobs import SiteJobStore
        if bb.portal_posts:
            SiteJobStore(bb.tracker.conn).add_posts(bb.portal_posts)
        before = len(bb.report.items)
        site_jobs(bb.cfg, bb.candidate, bb.tracker, report=bb.report)
        ready = sum(1 for s, _ in bb.report.items[before:] if s == "Apply on company site")
        if ready:
            bb.handoff(self.name, "Reporter", f"{ready} company-site jobs ready")
        return f"{ready} jobs prepared in tracker/apply_on_company_site.xlsx"


class ReporterAgent(Agent):
    name, role = "Reporter", "Writes the daily summary, saves it, and emails it to Snesha only"

    def run(self, bb: Blackboard) -> str:
        from core.mailer import GmailMailer, build_message
        from pipeline.summary import build_summary, tracker_totals
        for line in bb.handoffs:
            bb.report.add("Run", f"Hand-off {line}", echo=False)
        subject, body = build_summary(bb.report, tracker_totals(bb.tracker))
        out = resolve_path(bb.cfg, "drafts_dir").parent / "summaries" / f"{date.today():%Y-%m-%d}_agents.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(f"# {subject}\n\n{body}", encoding="utf-8")
        if bb.no_email:
            print("\n" + subject + "\n\n" + body)
            return f"summary saved to {out.name}, not emailed (--no-email)"
        to = bb.cfg["email"].get("summary_recipient") or bb.candidate.email
        mailer = GmailMailer(resolve_path(bb.cfg, "gmail_token_dir"))
        me = mailer.address()
        if to.lower() not in (me.lower(), (bb.candidate.email or "").lower()):
            return f"summary saved; {to} is not your own address, so it was not emailed"
        mailer.send(build_message(bb.candidate.full_name, me, to, subject, body, []))
        return f"summary saved and emailed to {to}"


# Run order. The Mailer runs twice: first for what Snesha approved earlier, then for what the Reviewer just passed.
PIPELINE = [InboxAgent, MailerAgent, ScoutAgent, ReaderAgent, ScorerAgent, WriterAgent, ReviewerAgent, MailerAgent,
            CompanySiteAgent, ReporterAgent]
