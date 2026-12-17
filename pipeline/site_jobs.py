"""Jobs to apply for on a company website, from job-alert emails (Naukri, Indeed, Foundit, Instahyre, Wellfound,
LinkedIn job alerts, ...) and from LinkedIn posts that say "apply on our site".

The job sites are never browsed by a bot: the agent only reads the alert emails those sites send to Snesha's Gmail
(read-only). Each job is scored like a LinkedIn post; only jobs at or above site_jobs.min_match_score (80) are kept.
For those, a tailored resume and cover letter are built and ready-made answers written. Everything goes into
tracker/apply_on_company_site.xlsx, one sheet per site. She opens the link and submits; nothing is submitted here.
"""
from __future__ import annotations

import base64
import html
import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path

from pydantic import BaseModel, Field

from core.identity import assert_no_discovery_leak
from core.models import FitResult, ParsedJob, RawPost

log = logging.getLogger(__name__)

# sender domain -> sheet name
SITES = {
    "naukri.com": "Naukri", "indeed.com": "Indeed", "foundit.in": "Foundit", "monsterindia.com": "Foundit",
    "instahyre.com": "Instahyre", "wellfound.com": "Wellfound", "angel.co": "Wellfound", "linkedin.com": "LinkedIn",
    "glassdoor.com": "Glassdoor", "glassdoor.co.in": "Glassdoor", "cutshort.io": "Cutshort", "hirist.tech": "Hirist",
    "hirist.com": "Hirist", "internshala.com": "Internshala",
}
SHEET_ORDER = ["LinkedIn", "Naukri", "Indeed", "Foundit", "Instahyre", "Wellfound", "Glassdoor", "Cutshort", "Hirist",
               "Internshala", "Other"]
COLUMNS = ["Found", "Match %", "Role", "Company", "Location", "Experience", "Apply Link", "Tailored Resume",
           "Cover Letter", "Ready Answers", "Why It Matches", "Applied? (Y/N)"]


# ------------------------------------------------------------------ alert emails
class _TextWithLinks(HTMLParser):
    """HTML email -> plain text where every link shows as 'text [url]'."""

    def __init__(self):
        super().__init__()
        self.out: list[str] = []
        self.href: str | None = None
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self.skip += 1
        elif tag == "a":
            self.href = dict(attrs).get("href")
        elif tag in ("br", "p", "div", "tr", "li", "table", "h1", "h2", "h3", "td"):
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self.skip = max(0, self.skip - 1)
        elif tag == "a" and self.href:
            if self.href.startswith("http"):
                self.out.append(f" [{self.href}] ")
            self.href = None

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_text(raw_html: str) -> str:
    p = _TextWithLinks()
    p.feed(raw_html)
    text = html.unescape("".join(p.out))
    text = re.sub(r"[ \t ]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n", text).strip()


def site_of(sender: str) -> str:
    s = sender.lower()
    for domain, name in SITES.items():
        if domain in s:
            return name
    return "Other"


def _body(payload: dict) -> tuple[str, str]:
    """(mime type, decoded text) of the best part: HTML first, else plain text."""
    found = {}

    def walk(part):
        mt = part.get("mimeType", "")
        data = part.get("body", {}).get("data")
        if data and mt in ("text/html", "text/plain") and mt not in found:
            found[mt] = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
        for p in part.get("parts", []) or []:
            walk(p)

    walk(payload)
    if "text/html" in found:
        return "text/html", found["text/html"]
    return "text/plain", found.get("text/plain", "")


def alert_query(cfg: dict) -> str:
    senders = cfg.get("site_jobs", {}).get("alert_senders") or sorted(SITES)
    days = int(cfg.get("site_jobs", {}).get("lookback_days", 3))
    return f"newer_than:{days}d from:(" + " OR ".join(senders) + ")"


def fetch_alert_emails(mailer, cfg: dict, seen: set[str]) -> list[dict]:
    """Read-only. Alert emails not processed before: [{"id", "site", "subject", "text"}]."""
    svc = mailer.service.users().messages()
    res = svc.list(userId="me", q=alert_query(cfg), maxResults=50).execute()
    out = []
    for m in res.get("messages", []):
        if m["id"] in seen:
            continue
        full = svc.get(userId="me", id=m["id"], format="full").execute()
        headers = {h["name"].lower(): h["value"] for h in full.get("payload", {}).get("headers", [])}
        mt, body = _body(full.get("payload", {}))
        text = html_to_text(body) if mt == "text/html" else body
        out.append({"id": m["id"], "site": site_of(headers.get("from", "")), "subject": headers.get("subject", ""),
                    "text": text})
    return out


# ------------------------------------------------------------------ extraction
class AlertJob(BaseModel):
    title: str
    company: str = ""
    location: str = ""
    experience: str = Field(default="", description="As written, e.g. '0-2 Yrs'")
    min_years_required: int | None = None
    url: str = Field(description="The link for this job, copied exactly from the [..] links in the email")
    skills: list[str] = Field(default_factory=list, description="Skills named for this job, if any")
    summary: str = Field(default="", description="One or two sentences on the job, only from the email")


class AlertJobs(BaseModel):
    jobs: list[AlertJob] = Field(default_factory=list)


EXTRACT_SYSTEM = (
    "You read a job-alert email from a job website and list every job advertised in it. "
    "Copy titles, companies, locations, experience and links exactly as written; never invent any of them. "
    "url must be copied from one of the [https://...] links next to that job. Skip ads, settings and unsubscribe links. "
    "Reply with JSON matching the schema."
)


def extract_jobs(email: dict, llm) -> list[AlertJob]:
    text = email["text"][:16000]
    out = llm.complete("parse_post", EXTRACT_SYSTEM, f"Subject: {email['subject']}\n\n{text}", AlertJobs)
    links = set(re.findall(r"\[(https?://[^\]\s]+)\]", text))
    jobs = []
    for j in out.data.jobs:
        if j.title and j.url in links:          # a link the model did not copy exactly is dropped
            jobs.append(j)
    return jobs


# ------------------------------------------------------------------ filtering + scoring
_ROLE_WORDS = re.compile(
    r"\b(ai|ml|machine learning|data engineer\w*|data scien\w*|data analyst|software|developer|engineer|python|sde|"
    r"genai|gen ai|llm|backend|back end|nlp|deep learning|programmer|full stack|fullstack|mlops|computer vision)\b", re.I)
_TOO_SENIOR = re.compile(r"\b(senior|sr\.?|lead|principal|manager|head|director|architect|staff|vp)\b", re.I)


def title_fits(title: str) -> bool:
    """Cheap check before any AI call: one of her kinds of role (0-2 years), not a senior one."""
    return bool(_ROLE_WORDS.search(title or "")) and not _TOO_SENIOR.search(title or "")


def to_parsed(j: AlertJob) -> ParsedJob:
    return ParsedJob(is_job_post=True, company_name=j.company, role_title=j.title, location=j.location,
                     experience_required=j.experience, min_years_required=j.min_years_required,
                     required_skills=j.skills, job_summary=j.summary, application_instructions=f"Apply at {j.url}")


def site_score(job: ParsedJob, resume, portfolio, llm, cfg, synonyms) -> FitResult:
    """Like LinkedIn scoring. Alert emails often list no skills: then the score uses only project fit and seniority
    (a neutral skills score would cap every such job below 80)."""
    from pipeline.score import score_job
    fit = score_job(job, resume, portfolio, llm, cfg, synonyms)
    if fit.provider != "rules" and not job.required_skills and not job.nice_to_have_skills:
        w = cfg["matching"]["weights"]
        score = round((fit.projects_experience_score * w["projects_experience"] + fit.seniority_score * w["seniority"])
                      / (w["projects_experience"] + w["seniority"]))
        fit = fit.model_copy(update={"match_score": score, "reasoning": fit.reasoning + " (no skills listed; scored on fit and level)"})
    return fit


# ------------------------------------------------------------------ storage
class SiteJobStore:
    """Table site_jobs in the tracker database: every job seen, its score and the prepared files."""

    COLS = ["Key", "Site", "Found", "Match", "Role", "Company", "Location", "Experience", "Url", "Resume", "Cover",
            "Answers", "Reasoning", "Applied", "State", "Job", "Fit"]

    def __init__(self, conn):
        self.conn = conn
        cols = ", ".join(f'"{c}" TEXT' for c in self.COLS[1:])
        conn.execute(f'CREATE TABLE IF NOT EXISTS site_jobs ("Key" TEXT PRIMARY KEY, {cols})')
        conn.execute('CREATE TABLE IF NOT EXISTS site_alert_emails ("Id" TEXT PRIMARY KEY, "Site" TEXT, "Read" TEXT)')
        conn.execute('CREATE TABLE IF NOT EXISTS site_posts ("Url" TEXT PRIMARY KEY, "Json" TEXT, "Done" TEXT)')
        conn.commit()

    def add_posts(self, posts: list[RawPost]) -> int:
        """LinkedIn posts that say apply on the company site, waiting to be scored."""
        n = 0
        for p in posts:
            cur = self.conn.execute('INSERT OR IGNORE INTO site_posts VALUES (?, ?, ?)', (p.post_url, p.model_dump_json(), ""))
            n += cur.rowcount
        self.conn.commit()
        return n

    def waiting_posts(self) -> list[RawPost]:
        rows = self.conn.execute('SELECT "Json" FROM site_posts WHERE "Done" = \'\'').fetchall()
        return [RawPost.model_validate_json(r[0]) for r in rows]

    def post_done(self, url: str) -> None:
        self.conn.execute('UPDATE site_posts SET "Done" = ? WHERE "Url" = ?', (date.today().isoformat(), url))
        self.conn.commit()

    @staticmethod
    def key(site: str, role: str, company: str, url: str) -> str:
        if role and company:
            return f"{site}|{role.strip().lower()}|{company.strip().lower()}"
        return f"{site}|{url.split('?')[0].lower()}"

    def seen_emails(self) -> set[str]:
        return {r[0] for r in self.conn.execute('SELECT "Id" FROM site_alert_emails')}

    def mark_email(self, msg_id: str, site: str) -> None:
        self.conn.execute('INSERT OR IGNORE INTO site_alert_emails VALUES (?, ?, ?)', (msg_id, site, date.today().isoformat()))
        self.conn.commit()

    def has(self, key: str) -> bool:
        return self.conn.execute('SELECT 1 FROM site_jobs WHERE "Key" = ?', (key,)).fetchone() is not None

    def put(self, **f) -> None:
        for v in f.values():
            assert_no_discovery_leak(str(v or ""), where="site job")
        cols = ", ".join(f'"{c}"' for c in f)
        self.conn.execute(f'INSERT OR REPLACE INTO site_jobs ({cols}) VALUES ({", ".join("?" for _ in f)})',
                          [str(v) if v is not None else "" for v in f.values()])
        self.conn.commit()

    def update(self, key: str, **f) -> None:
        sets = ", ".join(f'"{c}" = ?' for c in f)
        self.conn.execute(f'UPDATE site_jobs SET {sets} WHERE "Key" = ?', [str(v) for v in f.values()] + [key])
        self.conn.commit()

    def rows(self, state: str) -> list[dict]:
        cur = self.conn.execute('SELECT * FROM site_jobs WHERE "State" = ?', (state,))
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]


# ------------------------------------------------------------------ ready answers
def load_answers(cfg: dict) -> dict:
    """config.yaml application_answers, overridden by the private data/application_answers.yaml (not in git)."""
    import yaml
    from core.config import PROJECT_ROOT
    a = dict(cfg.get("application_answers", {}) or {})
    private = PROJECT_ROOT / "data" / "application_answers.yaml"
    if private.exists():
        a.update({k: v for k, v in (yaml.safe_load(private.read_text(encoding="utf-8")) or {}).items() if v})
    return a


def ready_answers(cfg: dict, job: ParsedJob, opening: str, resume: dict) -> str:
    a = load_answers(cfg)

    def val(k, fallback="(add to config.yaml application_answers)"):
        v = str(a.get(k) or "").strip()
        return v or fallback

    exp = resume.get("experience") or []
    work = ", ".join(f"{e.get('title') or e.get('role') or ''} at {e.get('company')} ({e.get('start_date')} to {e.get('end_date')})".replace(" at ", " at ", 1)
                     for e in exp if e.get("company"))
    ed = (resume.get("education") or [{}])[0]
    lines = [
        f"Why this role: {opening.strip()}",
        f"Experience: " + (f"{a['total_experience']}. " if a.get("total_experience") else "") + work,
        f"Education: {ed.get('degree', '')} in {ed.get('field_of_study', '')}, {ed.get('institution', '')} (CGPA {ed.get('cgpa', '')})",
        f"Notice period: {val('notice_period')}",
        f"Current CTC: {val('current_ctc')}",
        f"Expected CTC: {val('expected_ctc')}",
        f"Willing to relocate: {val('relocate')}",
    ]
    text = "\n".join(lines)
    assert_no_discovery_leak(text, where="ready answers")
    return text


# ------------------------------------------------------------------ preparing one job
def prepare(cfg: dict, candidate, store: SiteJobStore, row: dict, job: ParsedJob, fit: FitResult, resume: dict, llm,
            template: Path, resumes_dir: Path, drafts_dir: Path) -> None:
    """Tailored resume + cover letter + answers for one kept job. Sends and submits nothing."""
    from pipeline.draft import draft_application
    from pipeline.tailor import tailor_resume

    company = "".join(ch for ch in job.company_name if ch.isalnum()) or "Company"
    stem = f"{candidate.file_name_part}_Resume_{company}_{datetime.now():%Y%m%d}"
    out = tailor_resume(job, resume, template, resumes_dir, llm, stem)
    post = RawPost(source_platform=row["Site"], post_url=row["Url"], post_text=job.job_summary or job.role_title, emails=[])
    d = draft_application(post, job, fit, resume, llm, drafts_dir, stem, out.pdf_path,
                          headline_tex=out.headline, letter_dir=resumes_dir)
    store.update(row["Key"], Resume=out.pdf_path or "", Cover=d.cover_pdf or "",
                 Answers=ready_answers(cfg, job, d.draft.cover_letter.opening, resume), State="ready")


# ------------------------------------------------------------------ the workbook
def write_workbook(store: SiteJobStore, path: Path) -> Path:
    """Rebuild tracker/apply_on_company_site.xlsx: one sheet per site, only ready jobs (>= threshold), best first.
    Keeps the Applied? marks typed into the old file."""
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Alignment, Font

    applied: dict[tuple[str, str], str] = {}
    if path.exists():
        try:
            old = load_workbook(path, read_only=True)
            for ws in old.worksheets:
                rows = ws.iter_rows(values_only=True)
                head = next(rows, None) or ()
                if "Apply Link" in head and "Applied? (Y/N)" in head:
                    li, ai = head.index("Apply Link"), head.index("Applied? (Y/N)")
                    for r in rows:
                        if r and r[li] and r[ai]:
                            applied[(ws.title, str(r[li]))] = str(r[ai])
            old.close()
        except Exception as e:
            log.warning("Could not read Applied? marks from %s: %s", path, e)

    by_site: dict[str, list[dict]] = {}
    for r in store.rows("ready"):
        by_site.setdefault(r["Site"], []).append(r)

    wb = Workbook()
    wb.remove(wb.active)
    for site in [s for s in SHEET_ORDER if s in by_site] + [s for s in by_site if s not in SHEET_ORDER]:
        ws = wb.create_sheet(site)
        ws.append(COLUMNS)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in sorted(by_site[site], key=lambda r: (-int(r["Match"] or 0), r["Found"])):
            mark = applied.get((site, r["Url"]), r.get("Applied") or "")
            ws.append([r["Found"], int(r["Match"] or 0), r["Role"], r["Company"], r["Location"], r["Experience"],
                       r["Url"], Path(r["Resume"]).name if r["Resume"] else "", Path(r["Cover"]).name if r["Cover"] else "",
                       r["Answers"], r["Reasoning"], mark])
            row = ws.max_row
            for col, target in ((7, r["Url"]), (8, r["Resume"]), (9, r["Cover"])):
                if target:
                    cell = ws.cell(row=row, column=col)
                    cell.hyperlink = target if target.startswith("http") else Path(target).as_uri()
                    cell.font = Font(color="1D4ED8", underline="single")
            ws.cell(row=row, column=10).alignment = Alignment(wrap_text=True, vertical="top")
            ws.cell(row=row, column=11).alignment = Alignment(wrap_text=True, vertical="top")
        for i, width in enumerate((11, 9, 32, 24, 20, 12, 40, 34, 34, 70, 50, 14), start=1):
            ws.column_dimensions[chr(64 + i)].width = width
        ws.freeze_panes = "A2"
    if not wb.sheetnames:
        ws = wb.create_sheet("No jobs yet")
        ws.append(["Jobs at or above the match threshold will appear here, one sheet per site."])
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        wb.save(path)
        return path
    except PermissionError:
        alt = path.with_name(f"{path.stem}_{datetime.now():%Y%m%d_%H%M%S}.xlsx")
        wb.save(alt)
        return alt


@dataclass
class SiteRunResult:
    emails: int = 0
    found: int = 0
    scored: int = 0
    kept: int = 0
    prepared: list[dict] = None
    errors: list[str] = None
    workbook: Path | None = None

    def __post_init__(self):
        self.prepared = self.prepared or []
        self.errors = self.errors or []


def run(cfg: dict, candidate, tracker, mailer, llm, resume: dict, portfolio: str, synonyms: dict,
        template: Path, resumes_dir: Path, drafts_dir: Path, workbook: Path) -> SiteRunResult:
    """Read new alert emails + waiting LinkedIn company-site posts, score, prepare the best, rebuild the workbook."""
    from pipeline.discover import apply_links, location_ok
    from pipeline.parse import SYSTEM as PARSE_SYSTEM, build_prompt, clean_job

    sc = cfg.get("site_jobs", {})
    threshold = int(sc.get("min_match_score", 80))
    max_scored = int(sc.get("max_scored_per_run", 30))
    max_prepared = int(sc.get("max_prepared_per_run", 5))
    max_years = cfg["matching"].get("max_years_required")
    locations = [x.lower() for x in cfg["search"].get("locations", [])]
    store = SiteJobStore(tracker.conn)
    res = SiteRunResult()
    today = date.today().isoformat()

    # 1. candidates: (key, site, url, ParsedJob)
    candidates: list[tuple[str, str, str, ParsedJob]] = []
    if mailer is not None:
        try:
            emails = fetch_alert_emails(mailer, cfg, store.seen_emails())
        except Exception as e:
            emails = []
            res.errors.append(f"Could not read job alert emails: {e}")
        res.emails = len(emails)
        for em in emails:
            try:
                jobs = extract_jobs(em, llm)
            except Exception as e:
                res.errors.append(f"Could not read the {em['site']} alert '{em['subject'][:60]}': {e}")
                continue
            store.mark_email(em["id"], em["site"])
            for j in jobs:
                candidates.append((store.key(em["site"], j.title, j.company, j.url), em["site"], j.url, to_parsed(j)))
    for post in store.waiting_posts():
        links = apply_links(post.post_text)
        try:
            job = clean_job(llm.complete("parse_post", PARSE_SYSTEM, build_prompt(post), ParsedJob).data, post)
        except Exception as e:
            res.errors.append(f"Could not read the LinkedIn post {post.post_url}: {e}")
            continue
        store.post_done(post.post_url)
        if job.is_job_post:
            url = links[0] if links else post.post_url
            candidates.append((store.key("LinkedIn", job.role_title, job.company_name, url), "LinkedIn", url, job))
    res.found = len(candidates)

    # 2. cheap filters, then scoring (best-looking first is not knowable yet, so in order found)
    later = {r["Key"] for r in store.rows("unscored")}            # over the cap on an earlier run
    candidates += [(r["Key"], r["Site"], r["Url"], ParsedJob.model_validate_json(r["Job"])) for r in store.rows("unscored")]
    for key, site, url, job in candidates:
        if store.has(key) and key not in later:
            continue
        later.discard(key)
        base = dict(Key=key, Site=site, Found=today, Role=job.role_title, Company=job.company_name,
                    Location=job.location, Experience=job.experience_required, Url=url, Applied="")
        why = None
        if not title_fits(job.role_title):
            why = "not one of your kinds of role"
        elif job.location and locations and not location_ok(job.location.lower(), locations):
            why = "location"
        elif job.min_years_required is not None and max_years is not None and job.min_years_required > max_years:
            why = f"asks for {job.min_years_required}+ years"
        if why:
            store.put(**base, Match="", Reasoning=why, State="filtered")
            continue
        if res.scored >= max_scored:       # scored on the next run
            store.put(**base, Match="", Reasoning="", State="unscored", Job=job.model_dump_json())
            continue
        try:
            fit = site_score(job, resume, portfolio, llm, cfg, synonyms)
        except Exception as e:                # e.g. AI budget used up: keep it and score it on the next run
            store.put(**base, Match="", Reasoning="", State="unscored", Job=job.model_dump_json())
            res.errors.append(f"Could not score {job.role_title} at {job.company_name}: {str(e)[:150]}")
            if "budget" in str(e).lower():
                res.scored = max_scored       # no point trying the rest now
            continue
        res.scored += 1
        state = "kept" if fit.match_score >= threshold else "low"
        store.put(**base, Match=fit.match_score, Reasoning=fit.reasoning, State=state,
                  Job=job.model_dump_json(), Fit=fit.model_dump_json())
        res.kept += state == "kept"

    # 3. prepare the best kept ones (this run's and any left from earlier runs): resume, cover letter, answers
    waiting = sorted(store.rows("kept"), key=lambda r: -int(r["Match"] or 0))
    for row in waiting[:max_prepared]:
        job, fit = ParsedJob.model_validate_json(row["Job"]), FitResult.model_validate_json(row["Fit"])
        try:
            prepare(cfg, candidate, store, row, job, fit, resume, llm, template, resumes_dir, drafts_dir)
            res.prepared.append(row)
        except Exception as e:
            res.errors.append(f"Could not prepare {job.role_title} at {job.company_name}: {e}")
    res.workbook = write_workbook(store, workbook)
    return res
