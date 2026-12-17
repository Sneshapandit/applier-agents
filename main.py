"""Automated Job Application Agent - entry point.

    python main.py --mode discover-only     # Phase 1: find posts, save them, no LLM, no email
    python main.py --mode score-only        # Phase 2: find + parse + score, no email
    python main.py --mode score-only --input outputs/discovered/<file>.json   # score saved posts, no LinkedIn
    python main.py --mode compare --input outputs/discovered/<file>.json      # Qwen vs Llama side by side
    python main.py --mode tailor-preview --input outputs/scored/<file>.json [--pick N]  # Phase 3 dry run: tailored resume PDF, sends nothing
    python main.py --mode linkedin-login    # open the discovery account's browser profile to sign in once
    python main.py --mode gmail-login       # sign in to your Gmail once so approved applications can be sent
    python main.py --mode gmail-check       # check the Gmail sign-in works (sends nothing)
    python main.py --mode send-approved     # send ONLY the drafts you marked Approve = Y in tracker/applications.xlsx
    python main.py --mode check-replies     # read-only: mark replies/bounces, write follow-up drafts that are due, send nothing
    python main.py --mode followup          # check-replies, then send ONLY follow-ups marked Approve_Follow_Up = Y
    python main.py --mode site-jobs         # read job-alert emails (Naukri, Indeed, ...), prepare 80%+ matches in apply_on_company_site.xlsx
    python main.py --mode daily             # Phase 5: replies, approved sends, new jobs + drafts, summary email to you
    python main.py --mode daily --no-send --no-email --input outputs/discovered/<file>.json   # trial run: sends nothing
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime

from core.config import ConfigError, load_candidate_identity, load_config, load_discovery_identity, check_identity_separation, resolve_path
from core.report import Report
from core.tracker import Tracker
from core.utils import RunLock, setup_logging


def main() -> int:
    parser = argparse.ArgumentParser(description="Automated job application agent")
    parser.add_argument("--mode", choices=["daily", "followup", "discover-only", "score-only", "compare", "tailor-preview", "linkedin-login", "gmail-login", "gmail-check", "send-approved", "check-replies", "site-jobs", "agents"], default="daily")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--input", help="JSON file of saved posts (from discover-only) to use instead of LinkedIn")
    parser.add_argument("--pick", type=int, default=0, help="tailor-preview: which scored job (0 = top ranked, -1 = all)")
    parser.add_argument("--no-send", action="store_true", help="daily: send no applications or follow-ups")
    parser.add_argument("--no-email", action="store_true", help="daily: save the summary but do not email it")
    args = parser.parse_args()

    if args.mode == "linkedin-login":
        return linkedin_login(args.config)

    try:
        cfg = load_config(args.config)
        discovery = load_discovery_identity(cfg)       # registers the leak guard first
        candidate = load_candidate_identity(cfg)
        check_identity_separation(discovery, candidate, cfg)
    except ConfigError as e:
        print(f"Config problem: {e}", file=sys.stderr)
        return 2

    setup_logging(cfg["run"].get("log_level", "INFO"), resolve_path(cfg, "drafts_dir").parent / "logs" / f"{datetime.now():%Y-%m-%d}.log")

    with RunLock(resolve_path(cfg, "lock_file")):
        tracker = Tracker(resolve_path(cfg, "tracker_db"))
        try:
            if args.mode == "discover-only":
                return discover_only(cfg, tracker)
            if args.mode == "score-only":
                score_only(cfg, tracker, args.input)
                return 0
            if args.mode == "compare":
                return compare_models(cfg, args.input)
            if args.mode == "tailor-preview":
                return tailor_preview(cfg, candidate, args.input, args.pick, tracker)
            if args.mode in ("gmail-login", "gmail-check"):
                return gmail_setup(cfg, candidate, login=args.mode == "gmail-login")
            if args.mode == "send-approved":
                return send_approved(cfg, candidate, tracker)
            if args.mode in ("check-replies", "followup"):
                return followup(cfg, candidate, tracker, send=args.mode == "followup")
            if args.mode == "site-jobs":
                return site_jobs(cfg, candidate, tracker)
            if args.mode == "agents":
                from agents.coordinator import run_team
                run_team(cfg, candidate, tracker, args.input, no_send=args.no_send, no_email=args.no_email)
                return 0
            if args.mode == "daily":
                return daily(cfg, candidate, tracker, args.input, no_send=args.no_send, no_email=args.no_email)
            print(f"Unknown mode {args.mode}")
            return 2
        finally:
            tracker.export_xlsx(resolve_path(cfg, "tracker_xlsx"))
            if cfg["paths"].get("shared_tracker"):
                if tracker.export_shared(resolve_path(cfg, "shared_tracker")) is None:
                    print("Could not update your OneDrive Jobs Tracker (open in Excel?). It updates on the next run.")
            tracker.close()


def rank_key(cfg: dict, role_title: str, score: int) -> tuple[int, int]:
    """AI/ML roles first (search.priority_roles), then highest match score."""
    title = (role_title or "").lower()
    priority = any(p.lower() in title for p in cfg["search"].get("priority_roles", []))
    return (0 if priority else 1, -int(score))


def tailor_preview(cfg: dict, candidate, input_file: str | None, pick: int, tracker: Tracker | None = None,
                   report=None, limit: int | None = None, auto: bool = False) -> int:
    """Tailor the resume and draft the application for scored jobs. Sends nothing itself.

    auto=True (run.mode live): drafts that pass every hard check get Approve = Y so the next send step sends them;
    the others stay Pending with the reason in Notes and in the summary."""
    from core.config import PROJECT_ROOT, load_master_resume
    from core.models import FitResult, ParsedJob, RawPost
    from pipeline.tailor import tailor_resume

    if not input_file:
        scored = sorted((resolve_path(cfg, "drafts_dir").parent / "scored").glob("*.json"))
        if not scored:
            print("No scored jobs yet. Run --mode score-only first.")
            return 1
        input_file = str(scored[-1])
    items = json.loads(open(input_file, encoding="utf-8").read())
    if not items:
        print(f"No jobs above the threshold in {input_file}.")
        return 1
    items.sort(key=lambda i: rank_key(cfg, i["job"]["role_title"], i["fit"]["match_score"]))
    chosen = items if pick < 0 else [items[min(pick, len(items) - 1)]]
    if limit is not None:
        chosen = chosen[:limit]
    report = report or Report()

    from pipeline.draft import draft_application
    llm, _ = _make_llm(cfg)
    resume = load_master_resume(cfg)
    template = PROJECT_ROOT / resume["meta"].get("paired_latex_template", "data/master_resume_template.tex")
    if not template.exists():
        template = PROJECT_ROOT / "data" / "master_resume_template.tex"
    if not auto:
        print("DRY RUN - nothing is sent.")
    ok = 0
    for n, item in enumerate(chosen, 1):
        post, job, fit = RawPost.model_validate(item["post"]), ParsedJob.model_validate(item["job"]), FitResult.model_validate(item["fit"])
        company = "".join(ch for ch in job.company_name if ch.isalnum()) or "Company"
        stem = f"{candidate.file_name_part}_Resume_{company}_{datetime.now():%Y%m%d}"
        try:
            out = tailor_resume(job, resume, template, resolve_path(cfg, "resumes_dir"), llm, stem)
            d = draft_application(post, job, fit, resume, llm, resolve_path(cfg, "drafts_dir"), stem, out.pdf_path,
                                  headline_tex=out.headline, letter_dir=resolve_path(cfg, "resumes_dir"))
        except Exception as e:
            report.add("Alerts", f"Could not draft {job.role_title} at {job.company_name}: {e}")
            continue
        ok += 1
        print(f"[{n}] {job.role_title} at {job.company_name} ({job.location}) - score {fit.match_score}")
        print(f"     Post:  {post.post_url}")
        print(f"     To:    {d.to or '(none)'}   Subject: {d.draft.subject}")
        print(f"     PDF:   {out.pdf_path} ({out.pages} page(s))")
        print(f"     Cover: {d.cover_pdf or '(not built)'}")
        print(f"     Draft: {d.path}  [{d.provider}]")
        for note in out.notes + d.warnings:
            print(f"     NOTE:  {note}")
        if tracker is not None and d.to and not tracker.is_known_post(post.post_url):
            held = send_blockers(cfg, job, out, d) if auto else []
            approve = "Y" if auto and not held else ""
            app_id = tracker.add_application(
                Date_Applied="", Source_Platform="LinkedIn", Company=job.company_name, Role=job.role_title,
                Location=job.location, Hiring_Manager_Name=job.hiring_manager_name, Recruiter_Email=d.to,
                Post_URL=post.post_url, Match_Score=fit.match_score, Resume_File_Path=out.pdf_path or "",
                Cover_Letter_File_Path=d.cover_pdf or "", Email_Subject=d.draft.subject, Status="Pending", Approve=approve,
                Notes=f"draft: {d.path}" + (f"; checks: {'; '.join(d.warnings)}" if d.warnings else "")
                      + (f"; held: {'; '.join(held)}" if held else ""))
            line = f"{job.role_title} at {job.company_name} ({job.location}), match {fit.match_score}%, to {d.to}"
            if approve:
                print(f"     Added to the tracker ({app_id}); passes every check, so it is sent automatically.")
            elif held:
                report.add("Held back (not sent)", f"{line}. Why: {'; '.join(held)}", echo=False)
                print(f"     HELD ({app_id}): {'; '.join(held)}. Put Y in Approve to send it anyway.")
            else:
                print(f"     Added to tracker/applications.xlsx as Pending ({app_id}). Put Y in Approve to allow sending.")
                checks = f". Check: {'; '.join(d.warnings)}" if d.warnings else ""
                report.add("New drafts to approve", f"{line}{checks}", echo=False)
        elif not d.to:
            report.add("Alerts", f"Drafted {job.role_title} at {job.company_name}, but the post has no email address", echo=False)
    return 0 if ok else 1


def send_blockers(cfg: dict, job, out, d) -> list[str]:
    """Reasons a draft must not be sent automatically (empty list = safe to send). Style notes do not block."""
    from pipeline.discover import location_ok
    held = []
    if not out.pdf_path or not d.cover_pdf:
        held.append("a PDF was not built")
    if out.pages != 1:
        held.append(f"resume is {out.pages or 'an unknown number of'} pages")
    locations = [x.lower() for x in cfg["search"].get("locations", [])]
    if job.location and locations and not location_ok(job.location.lower(), locations):
        held.append(f"location {job.location} is not one of your cities or remote")
    for w in d.warnings:
        if "not in your resume" in w or "post asked for subject" in w or "PDF not built" in w:
            held.append(w)
    return held


def gmail_setup(cfg: dict, candidate, login: bool) -> int:
    from core.mailer import GmailMailer, GmailNotReady, gmail_login

    token_dir = resolve_path(cfg, "gmail_token_dir")
    try:
        addr = gmail_login(token_dir) if login else GmailMailer(token_dir).address()
    except GmailNotReady as e:
        print(e)
        return 1
    print(f"Gmail sign-in works: {addr}. Nothing was sent.")
    if candidate.email and addr.lower() != candidate.email.lower():
        print(f"WARNING: this is not your candidate email ({candidate.email}). Applications would go out from {addr}.")
        return 1
    return 0


def send_approved(cfg: dict, candidate, tracker: Tracker, report=None) -> int:
    """Send only the drafts Snesha marked Approve = Y, within the daily limit. Everything else stays a draft."""
    import random
    import time
    from datetime import date, timedelta
    from pathlib import Path
    from core.mailer import GmailMailer, GmailNotReady, build_message

    report = report or Report()
    tracker.import_approvals(resolve_path(cfg, "tracker_xlsx"))
    if cfg["paths"].get("shared_tracker"):
        tracker.import_approvals(resolve_path(cfg, "shared_tracker"))
    approved = [a for a in tracker.applications("Pending") if (a.get("Approve") or "").upper() == "Y"]
    if not approved:
        print("Nothing approved. Put Y in the Approve column of tracker/applications.xlsx for the drafts you want sent.")
        return 0
    limit = int(cfg["email"].get("daily_send_limit", 20))
    today = date.today().isoformat()
    sent_today = sum(1 for a in tracker.applications() if a.get("Date_Applied") == today and a.get("Gmail_Message_ID"))
    try:
        mailer = GmailMailer(resolve_path(cfg, "gmail_token_dir"))
        sender = mailer.address()
    except GmailNotReady as e:
        print(e)
        return 1
    if candidate.email and sender.lower() != candidate.email.lower():
        print(f"Gmail is signed in as {sender}, not {candidate.email}. Not sending.")
        return 1
    lo, hi = cfg["email"].get("send_delay_seconds", [45, 120])
    sent = 0
    for n, app in enumerate(approved):
        label = f"{app['Role']} at {app['Company']} -> {app['Recruiter_Email']}"
        if sent_today + sent >= limit:
            print(f"Daily limit of {limit} reached; the rest stay approved for tomorrow.")
            break
        dup = tracker.duplicate_reason("", company=app.get("Company", ""))
        if dup:
            print(f"SKIP {label}: {dup}")
            continue
        draft_json = Path((app.get("Notes") or "").split("draft: ", 1)[-1].split(";")[0]).with_suffix(".json")
        if not draft_json.exists():
            print(f"SKIP {label}: draft file {draft_json} not found")
            continue
        e = json.loads(draft_json.read_text(encoding="utf-8"))
        try:
            msg = build_message(candidate.full_name, sender, e["to"], e["subject"], e["body"], [Path(p) for p in e["attachments"]])
            msg_id, thread_id = mailer.send(msg)
        except Exception as err:
            tracker.update_application(app["Application_ID"], Status="Failed", Notes=f"{app.get('Notes', '')}; send failed: {err}")
            report.add("Alerts", f"Sending failed: {label}: {err}")
            continue
        due = (date.today() + timedelta(days=int(cfg["followup"].get("window_days", 3)))).isoformat()
        tracker.update_application(app["Application_ID"], Status="Applied", Date_Applied=today,
                                   Gmail_Message_ID=msg_id, Gmail_Thread_ID=thread_id, Follow_Up_Due_Date=due)
        sent += 1
        report.add("Sent", f"Application: {label}")
        if n < len(approved) - 1:
            time.sleep(random.uniform(lo, hi))
    print(f"Sent {sent} application(s).")
    return 0


def followup(cfg: dict, candidate, tracker: Tracker, send: bool, report=None, auto: bool = False) -> int:
    """Check sent applications for replies, draft follow-ups that are due, and (send=True) send approved ones."""
    import random
    import time
    from datetime import date
    from core.mailer import GmailMailer, GmailNotReady, build_message, reply_headers
    from pipeline.followup import classify_thread, check_replies, write_followups

    report = report or Report()
    try:
        mailer = GmailMailer(resolve_path(cfg, "gmail_token_dir"))
        me = mailer.address()
    except GmailNotReady as e:
        report.add("Alerts", f"Gmail: {e}")
        return 1
    if candidate.email and me.lower() != candidate.email.lower():
        report.add("Alerts", f"Gmail is signed in as {me}, not {candidate.email}. Replies were not checked.")
        return 1

    waiting = tracker.awaiting_reply()
    changed = check_replies(mailer, tracker, me)
    print(f"Checked {len(waiting)} sent application(s) for replies.")
    for app, st in changed:
        word = {"replied": "REPLY", "bounced": "BOUNCED", "auto_reply": "AUTO-REPLY"}[st.kind]
        report.add("Alerts" if st.kind == "bounced" else "Replies",
                   f"{word}: {app['Role']} at {app['Company']} from {st.sender} on {st.when}")
    if not changed:
        print("  No replies yet.")

    max_fu = int(cfg["followup"].get("max_followups", 2))
    drafted = write_followups(tracker, candidate, resolve_path(cfg, "drafts_dir"), max_followups=max_fu)
    for app, path in drafted:
        report.add("Follow-ups to approve", f"{app['Role']} at {app['Company']} ({app['Recruiter_Email']}), applied {app['Date_Applied']}")
    if drafted:
        print("Put Y in the Approve_Follow_Up column of tracker/applications.xlsx for the ones you want sent.")
    if not send:
        print("Nothing was sent.")
        return 0

    tracker.import_approvals(resolve_path(cfg, "tracker_xlsx"))
    if cfg["paths"].get("shared_tracker"):
        tracker.import_approvals(resolve_path(cfg, "shared_tracker"))
    # auto (run.mode live): every due follow-up goes; otherwise only the ones marked Approve_Follow_Up = Y
    approved = [a for a in tracker.followups_due(max_followups=max_fu) if auto or (a.get("Approve_Follow_Up") or "").upper() == "Y"]
    limit = int(cfg["email"].get("daily_send_limit", 20))
    today = date.today().isoformat()
    sent_today = sum(1 for a in tracker.applications()
                     if (a.get("Date_Applied") == today and a.get("Gmail_Message_ID")) or a.get("Follow_Up_Sent_Date") == today)
    lo, hi = cfg["email"].get("send_delay_seconds", [45, 120])
    from datetime import timedelta
    from pipeline.followup import followup_number, followup_path
    sent = 0
    for n, app in enumerate(approved):
        label = f"{app['Role']} at {app['Company']} -> {app['Recruiter_Email']}"
        if sent_today + sent >= limit:
            print(f"Daily limit of {limit} reached; the rest stay approved for tomorrow.")
            break
        draft = followup_path(app, resolve_path(cfg, "drafts_dir")).with_suffix(".json")
        if not draft.exists():
            print(f"SKIP {label}: follow-up draft {draft} not found")
            continue
        thread = mailer.thread_messages(app["Gmail_Thread_ID"])
        if classify_thread(thread, me).kind in ("replied", "bounced"):     # answered since the check above
            print(f"SKIP {label}: the thread changed, not following up")
            continue
        e = json.loads(draft.read_text(encoding="utf-8"))
        original = next((m for m in thread if m["id"] == app.get("Gmail_Message_ID")), thread[0] if thread else {})
        try:
            msg = build_message(candidate.full_name, me, e["to"], e["subject"], e["body"], [])
            msg = reply_headers(msg, original.get("message_id", ""), original.get("subject") or app.get("Email_Subject", ""))
            mailer.send(msg, thread_id=app["Gmail_Thread_ID"])
        except Exception as err:
            report.add("Alerts", f"Follow-up failed: {label}: {err}")
            continue
        n_sent = followup_number(app)
        gap = int(cfg["followup"].get("second_followup_days", 7))
        tracker.update_application(app["Application_ID"], Status="Follow-Up Sent", Follow_Up_Sent_Date=today,
                                   Follow_Ups_Sent=n_sent, Approve_Follow_Up="",
                                   Follow_Up_Due_Date=(date.today() + timedelta(days=gap)).isoformat() if n_sent < max_fu else "")
        sent += 1
        report.add("Sent", f"Follow-up: {label}")
        if n < len(approved) - 1:
            time.sleep(random.uniform(lo, hi))
    print(f"Sent {sent} follow-up(s).")
    return 0


def daily(cfg: dict, candidate, tracker: Tracker, input_file: str | None, no_send: bool = False, no_email: bool = False) -> int:
    """Phase 5: one full run. Each step is independent: a failure is reported in the summary and the run goes on.

    1. replies + follow-up drafts  2. send what Snesha approved (Approve / Approve_Follow_Up = Y; never anything else)
    3. find + score new posts       4. draft the best new jobs     5. summary email to Snesha
    """
    from datetime import date
    from core.mailer import GmailMailer, build_message
    from pipeline.summary import build_summary, tracker_totals

    report = Report()
    mode = cfg["run"].get("mode", "approve")
    may_send = mode in ("approve", "live") and not no_send     # live: new drafts that pass every check are sent too
    if not may_send:
        report.add("Run", "Sending was off for this run" + (" (--no-send)" if no_send else f" (run.mode is {mode})"))

    def step(name, fn):
        try:
            return fn()
        except SystemExit:
            raise
        except Exception as e:                          # keep going; the summary says what failed
            report.add("Alerts", f"{name} failed: {e}")
            return None

    print("== 1. Replies and follow-ups")
    step("Reply check", lambda: followup(cfg, candidate, tracker, send=may_send, report=report,
                                         auto=mode == "live" and may_send))
    if may_send:
        print("== 2. Sending approved applications")
        step("Sending approved applications", lambda: send_approved(cfg, candidate, tracker, report=report))
    print("== 3. Finding and scoring new posts")
    scored = step("Finding new jobs", lambda: score_only(cfg, tracker, input_file, report=report))
    limit = int(cfg.get("daily", {}).get("max_new_drafts", 5))
    auto = mode == "live" and may_send
    if scored and json.loads(open(scored, encoding="utf-8").read()):
        print(f"== 4. Drafting up to {limit} new applications")
        step("Drafting", lambda: tailor_preview(cfg, candidate, scored, -1, tracker, report=report, limit=limit, auto=auto))
        if auto:
            print("== 4b. Sending the new applications that passed every check")
            step("Sending new applications", lambda: send_approved(cfg, candidate, tracker, report=report))

    print("== 5. Job sites and company-site jobs")
    step("Job sites", lambda: site_jobs(cfg, candidate, tracker, report=report))

    print("== 6. Summary")
    subject, body = build_summary(report, tracker_totals(tracker))
    out = resolve_path(cfg, "drafts_dir").parent / "summaries" / f"{date.today():%Y-%m-%d}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(f"# {subject}\n\n{body}", encoding="utf-8")
    print(f"Summary saved to {out}")
    if no_email:
        print("Summary email not sent (--no-email).")
        print("\n" + subject + "\n\n" + body)
        return 0
    to = cfg["email"].get("summary_recipient") or candidate.email
    try:
        mailer = GmailMailer(resolve_path(cfg, "gmail_token_dir"))
        me = mailer.address()
        if to.lower() not in (me.lower(), (candidate.email or "").lower()):
            print(f"Summary recipient {to} is not your own address. Not emailing it.")
            return 0
        mailer.send(build_message(candidate.full_name, me, to, subject, body, []))
        print(f"Summary emailed to {to}.")
    except Exception as e:
        print(f"Could not email the summary ({e}). It is saved in {out}.")
    return 0


def discover_only(cfg: dict, tracker: Tracker) -> int:
    from pipeline.discover import run_discovery

    result = run_discovery(cfg, tracker)
    _save_portal_posts(cfg, tracker, result.portal_posts)
    out_dir = resolve_path(cfg, "drafts_dir").parent / "discovered"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{datetime.now():%Y-%m-%d_%H%M}.json"
    out_file.write_text(json.dumps([p.model_dump() for p in result.posts], indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"Found {result.total_found} posts: {len(result.posts)} new with an email, "
          f"{result.no_email} without email, {result.not_hiring} not hiring posts, {result.already_seen} already seen.")
    print(f"Saved to {out_file}")
    for alert in result.alerts:
        print(f"ALERT: {alert}")
    return 0


def linkedin_login(config_path: str) -> int:
    """Open the discovery account's own browser profile so you can sign in by hand once."""
    from playwright.sync_api import sync_playwright

    cfg = load_config(config_path)
    profile = resolve_path(cfg, "discovery_profile_dir")
    profile.mkdir(parents=True, exist_ok=True)
    print(f"Opening the discovery browser profile ({profile}).")
    print("Sign in to the SECONDARY LinkedIn account only, finish any security check,")
    print("wait until you see the LinkedIn feed, then close the browser window.")
    with sync_playwright() as p:
        channel = cfg["discovery_identity"].get("browser_channel") or None
        ctx = p.chromium.launch_persistent_context(str(profile), headless=False, channel=channel, viewport={"width": 1366, "height": 768})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://www.linkedin.com/login")
        try:
            page.wait_for_event("close", timeout=0)
        except Exception:
            pass
        try:
            ctx.close()
        except Exception:
            pass
    print("Saved. Discovery runs will reuse this sign-in.")
    return 0


def _load_posts(cfg: dict, tracker: Tracker, input_file: str | None, report=None):
    from core.models import RawPost
    from pipeline.discover import run_discovery

    if input_file:
        data = json.loads(open(input_file, encoding="utf-8").read())
        posts = [RawPost.model_validate(p) for p in data]
        return [p for p in posts if not tracker.is_known_post(p.post_url)], []
    result = run_discovery(cfg, tracker)
    _save_portal_posts(cfg, tracker, result.portal_posts, report)
    return result.posts, result.alerts


def _save_portal_posts(cfg: dict, tracker: Tracker, posts, report=None) -> None:
    """Posts with no email but an apply link wait in the tracker; the site-jobs step scores them and, if they match
    well enough, prepares them in tracker/apply_on_company_site.xlsx (LinkedIn sheet)."""
    from pipeline.site_jobs import SiteJobStore
    added = SiteJobStore(tracker.conn).add_posts(posts)
    print(f"{added} new apply-on-company-site posts saved for scoring")


def site_jobs(cfg: dict, candidate, tracker: Tracker, report=None) -> int:
    """Job-alert emails (Naukri, Indeed, ...) + company-site LinkedIn posts -> scored -> the best get a tailored
    resume, cover letter and answers in tracker/apply_on_company_site.xlsx. Reads Gmail only; submits nothing."""
    from core.config import PROJECT_ROOT, load_master_resume
    from core.mailer import GmailMailer
    from pipeline import site_jobs as sj

    report = report or Report()
    llm, _ = _make_llm(cfg)
    resume, portfolio, synonyms = _resume_inputs(cfg)
    template = PROJECT_ROOT / resume["meta"].get("paired_latex_template", "data/master_resume_template.tex")
    if not template.exists():
        template = PROJECT_ROOT / "data" / "master_resume_template.tex"
    try:
        mailer = GmailMailer(resolve_path(cfg, "gmail_token_dir"))
    except Exception as e:
        mailer = None
        report.add("Alerts", f"Gmail: job alert emails not read ({e})")
    path = resolve_path(cfg, "portal_sheet")
    res = sj.run(cfg, candidate, tracker, mailer, llm, resume, portfolio, synonyms, template,
                 resolve_path(cfg, "resumes_dir"), resolve_path(cfg, "drafts_dir"), path)
    threshold = cfg.get("site_jobs", {}).get("min_match_score", 80)
    report.add("Run", f"Job sites: {res.emails} new alert email(s), {res.found} jobs, {res.scored} scored, "
                      f"{res.kept} at {threshold}%+, {len(res.prepared)} prepared")
    for r in res.prepared:
        report.add("Apply on company site", f"{r['Role']} at {r['Company']} ({r['Location']}), {r['Site']}, match {r['Match']}%")
    for e in res.errors:
        report.add("Alerts", e)
    print(f"Workbook: {res.workbook}")
    return 0


def _make_llm(cfg: dict, local_model: str | None = None, routing: dict | None = None):
    from core.config import PROJECT_ROOT
    from core.hardware import choose_local_model
    from core.llm_client import LLMClient

    if local_model is None:
        local_model, why = choose_local_model(cfg["llm"])
        print(f"Local model: {local_model} ({why})")
    llm = LLMClient.from_config(cfg, local_model, PROJECT_ROOT)
    if routing:
        llm.routing = routing
    return llm, local_model


def _resume_inputs(cfg: dict):
    from core.config import PROJECT_ROOT, load_master_resume
    from pipeline.score import load_synonyms

    resume = load_master_resume(cfg)
    pf = resolve_path(cfg, "portfolio_context")
    portfolio = pf.read_text(encoding="utf-8") if pf.exists() else ""
    synonyms = load_synonyms(PROJECT_ROOT / cfg["matching"].get("skill_synonyms_file", "data/skill_synonyms.yaml"))
    return resume, portfolio, synonyms


def score_only(cfg: dict, tracker: Tracker, input_file: str | None, report=None) -> str:
    """Find (or load) posts, parse and score them. Saves outputs/scored/<time>.json and returns its path."""
    from pipeline.parse import parse_posts
    from pipeline.score import score_jobs

    report = report or Report()
    posts, alerts = _load_posts(cfg, tracker, input_file, report)
    llm, _ = _make_llm(cfg)
    resume, portfolio, synonyms = _resume_inputs(cfg)

    parsed = parse_posts(posts, llm, tracker, cfg)
    to_apply, errors = score_jobs(parsed.jobs, resume, portfolio, llm, tracker, cfg, synonyms)

    to_apply = sorted(to_apply, key=lambda x: rank_key(cfg, x[0].job.role_title, x[1].match_score))
    out_dir = resolve_path(cfg, "drafts_dir").parent / "scored"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{datetime.now():%Y-%m-%d_%H%M}.json"
    out_file.write_text(json.dumps([
        {"post": item.post.model_dump(), "job": item.job.model_dump(), "fit": fit.model_dump()}
        for item, fit in to_apply
    ], indent=2, ensure_ascii=False), encoding="utf-8")

    report.add("Run", f"{len(posts)} new posts -> {len(parsed.jobs)} parsed jobs ({parsed.skipped} skipped as duplicates/not jobs), "
                      f"{len(to_apply)} scored above {cfg['matching']['min_match_score']}%")
    print(f"{len(to_apply)} jobs scored above {cfg['matching']['min_match_score']}:")
    for item, fit in to_apply:
        print(f"  {fit.match_score:>3}  {item.job.company_name} - {item.job.role_title} ({item.job.contact_email}) [{fit.provider}]")
    print(f"Saved to {out_file}")
    print(f"Budget: {llm.budget.summary()}")
    for msg in alerts + parsed.errors + errors:
        report.add("Alerts", str(msg))
    return str(out_file)


def compare_models(cfg: dict, input_file: str | None) -> int:
    """Run the same saved posts through Qwen and Llama (local only) and save scores side by side."""
    import csv

    from pipeline.parse import build_prompt, clean_job, SYSTEM as PARSE_SYSTEM
    from pipeline.score import score_job
    from core.models import ParsedJob, RawPost

    if not input_file:
        print("compare needs --input with a file from outputs/discovered/")
        return 2
    posts = [RawPost.model_validate(p) for p in json.loads(open(input_file, encoding="utf-8").read())]
    resume, portfolio, synonyms = _resume_inputs(cfg)
    local_only = {task: ["local"] for task in cfg["llm"]["routing"]}
    models = cfg["llm"]["local_models"]

    rows = []
    for key in ("qwen", "llama_small"):
        llm, model = _make_llm(cfg, models[key], local_only)
        for post in posts:
            row = {"model": model, "post_url": post.post_url}
            try:
                job = clean_job(llm.complete("parse_post", PARSE_SYSTEM, build_prompt(post), ParsedJob).data, post)
                fit = score_job(job, resume, portfolio, llm, cfg, synonyms)
                row.update(company=job.company_name, role=job.role_title, score=fit.match_score,
                           skills=fit.skills_score, projects=fit.projects_experience_score,
                           seniority=fit.seniority_score, decision=fit.decision)
            except Exception as e:  # keep going; this is a comparison run
                row.update(error=str(e)[:200])
            rows.append(row)
            print(row)

    out = resolve_path(cfg, "drafts_dir").parent / "compare" / f"{datetime.now():%Y-%m-%d_%H%M}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    fields = ["model", "post_url", "company", "role", "score", "skills", "projects", "seniority", "decision", "error"]
    with open(out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    print(f"Saved to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
