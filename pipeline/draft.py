"""Phase 3 (part 2): draft the application email and cover letter for one job. Drafts only: nothing is sent here.

Cover letter style approved by Snesha on 2026-12-17 (Capgemini example, data/approved_examples/capgemini_cover.tex):
about 200 words; two opening sentences; "Here is some of what that work has produced:"; 3-4 bold, results-first
bullets that use only numbers from her resume; one skills line; degree and CGPA; a short close.

Outputs, for review before anything is sent:
  outputs/drafts/<stem>_DRAFT.md                 email + cover letter text + checks
  outputs/resumes/<stem>_CoverLetter.tex/.pdf    cover letter in the approved layout
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from pydantic import BaseModel, Field

from core.identity import assert_no_discovery_leak
from core.models import FitResult, ParsedJob, RawPost


class ResultBullet(BaseModel):
    lead: str = Field(description="2-6 words: the result, led by a number copied from the candidate data, e.g. '5,819,079 flight records' or '94%+ retrieval relevance'")
    detail: str = Field(description="One sentence, first person, saying what she did to get that result. Only facts from the candidate data.")


class CoverLetter(BaseModel):
    opening: str = Field(description="Exactly two sentences: 'I am applying for the <Role> role at <Company>.' then one sentence on what she builds that fits this job.")
    bullets: list[ResultBullet] = Field(description="3-4 bullets, most relevant to this job first, each led by a different number from the candidate data")
    skills_line: str = Field(description="One sentence naming the candidate's other skills this job asks for, only skills in the candidate data")
    close: str = Field(description="One or two short sentences: would welcome a chance to discuss how she can contribute to the team; thanks.")


class EmailDraft(BaseModel):
    subject: str = Field(description="Use the post's requested subject line exactly if it gives one; else 'Application for <Role> - <Full Name>'")
    body: str = Field(description="Plain-text email, 70-120 words: greeting, 2 short paragraphs (role + strongest result with its number; resume and cover letter attached), sign-off with name, phone, LinkedIn")
    cover_letter: CoverLetter


@dataclass
class DraftOutput:
    path: Path
    draft: EmailDraft
    to: str
    provider: str
    warnings: list[str]
    cover_tex: Path | None = None
    cover_pdf: Path | None = None
    cover_text: str = ""


def _facts(resume: dict) -> str:
    keep = {k: resume.get(k) for k in ("personal_info", "skills", "experience", "professional_training", "projects", "education", "publications", "certifications")}
    return json.dumps(keep, ensure_ascii=False)[:14000]


_PLACEHOLDERS = {"", "unknown", "none", "n/a", "na", "not mentioned", "not specified", "null", "(none)"}


def _known(s: str | None) -> str:
    """Model placeholders such as 'unknown' count as empty."""
    return "" if (s or "").strip().lower() in _PLACEHOLDERS else s.strip()


def _numbers(s: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?", s.replace(",", "")))


def _degree_line(resume: dict) -> str:
    ed = (resume.get("education") or [{}])[0]
    field = ed.get("field_of_study", "").replace("Artificial Intelligence", "AI").replace(" and ", " & ")
    deg = "B.E." if "Bachelor of Engineering" in ed.get("degree", "") else ed.get("degree", "")
    cgpa = ed.get("cgpa", "").replace(" ", "")
    return f"I hold a {deg} in {field} (CGPA {cgpa})." if deg and field else ""


def cover_letter_text(c: CoverLetter, job: ParsedJob, resume: dict) -> str:
    name = resume["personal_info"]["full_name"]
    company = _known(job.company_name)
    bullets = "\n".join(f"- **{b.lead.strip().rstrip(':')}:** {b.detail.strip()}" for b in c.bullets)
    return (f"{date.today():%d %B %Y}\n\nHiring Team\n" + (f"{company}\n" if company else "") + f"**Re: {job.role_title}**\n\nDear Hiring Team,\n\n"
            f"{c.opening.strip()} Here is some of what that work has produced:\n\n{bullets}\n\n"
            f"{c.skills_line.strip()} {_degree_line(resume)}\n\n{c.close.strip()}\n\nSincerely,\n{name}\n")


def _esc(s: str) -> str:
    from pipeline.tailor import latex_escape
    return latex_escape(s)


def cover_letter_tex(c: CoverLetter, job: ParsedJob, resume: dict, headline_tex: str) -> str:
    pi = resume["personal_info"]
    loc = ", ".join(x.strip() for x in pi.get("location", "").split(",")[::2][:2]) or pi.get("location", "")
    links = [_esc(loc), _esc(pi["phone"]), rf"\href{{mailto:{pi['primary_email']}}}{{{_esc(pi['primary_email'])}}}"]
    for key in ("linkedin_url", "github_url"):
        if pi.get(key):
            links.append(rf"\href{{{pi[key]}}}{{{_esc(pi[key].replace('https://www.', '').replace('https://', ''))}}}")
    items = "\n".join(rf"  \item \textbf{{{_esc(b.lead.strip().rstrip(':'))}:}} {_esc(b.detail.strip())}" for b in c.bullets)
    company = _esc(_known(job.company_name))
    company_line = company + " \\\\\n" if company else ""
    contact = r" \textperiodcentered{} ".join(links)
    return rf"""\documentclass[11pt,a4paper]{{article}}
\usepackage[top=0.8in, bottom=0.8in, left=0.9in, right=0.9in]{{geometry}}
\usepackage[hidelinks]{{hyperref}}
\usepackage{{xcolor}}
\usepackage{{enumitem}}
\setlist[itemize]{{label=\textbullet, leftmargin=1.4em, topsep=2pt}}
\usepackage{{fontspec}}
\setmainfont{{Arial}}
\setsansfont{{Arial}}
\renewcommand{{\familydefault}}{{\sfdefault}}
\definecolor{{primary}}{{HTML}}{{1D4ED8}}
\pagestyle{{empty}}
\frenchspacing
\setlength{{\parindent}}{{0pt}}
\setlength{{\parskip}}{{9pt}}
\hyphenpenalty=10000
\exhyphenpenalty=10000
\emergencystretch=3em
\begin{{document}}
\begin{{center}}
  {{\LARGE\bfseries {_esc(pi['full_name'].upper())}}} \\[3pt]
  {{\small\bfseries\color{{primary}} {headline_tex}}} \\[3pt]
  {{\scriptsize
    {contact}
  }}
\end{{center}}
\noindent{{\color{{primary}}\rule{{\linewidth}}{{0.6pt}}}}
\vspace{{6pt}}

{date.today():%d %B %Y}

Hiring Team \\
{company_line}\textbf{{Re: {_esc(job.role_title)}}}

Dear Hiring Team,

{_esc(c.opening.strip())} Here is some of what that work has produced:

\begin{{itemize}}\setlength{{\itemsep}}{{3pt}}
{items}
\end{{itemize}}

{_esc(c.skills_line.strip())} {_esc(_degree_line(resume))}

{_esc(c.close.strip())}

Sincerely, \\
{_esc(pi['full_name'])}
\end{{document}}
"""


def check_cover_letter(c: CoverLetter, resume: dict) -> list[str]:
    """Style and honesty checks. Numbers must come from her resume (not the post)."""
    warnings: list[str] = []
    resume_nums = _numbers(json.dumps(resume, ensure_ascii=False))
    for b in c.bullets:
        lead_nums = _numbers(b.lead)
        if not lead_nums:
            warnings.append(f"bullet '{b.lead}' does not lead with a number")
        if len(b.lead.split()) > 7:
            warnings.append(f"bullet lead '{b.lead}' is long (style is 2-6 words)")
        bad = (lead_nums | _numbers(b.detail)) - resume_nums
        if bad:
            warnings.append(f"bullet '{b.lead}' has numbers not in your resume: {sorted(bad)}")
    if not 3 <= len(c.bullets) <= 4:
        warnings.append(f"{len(c.bullets)} bullets (style is 3-4)")
    sentences = [x for x in re.split(r"(?<=[.!?])\s+", c.opening.strip()) if x]
    if len(sentences) != 2:
        warnings.append(f"opening has {len(sentences)} sentences (style is 2)")
    words = len(" ".join([c.opening, c.skills_line, c.close, *(b.lead + " " + b.detail for b in c.bullets)]).split()) + 25
    if not 150 <= words <= 260:
        warnings.append(f"cover letter is about {words} words (style is about 200)")
    return warnings


def draft_application(post: RawPost, job: ParsedJob, fit: FitResult, resume: dict, llm, out_dir: Path,
                      file_stem: str, resume_pdf: Path | None, app_id: str | None = None,
                      headline_tex: str = "", letter_dir: Path | None = None) -> DraftOutput:
    pi = resume["personal_info"]
    name = pi.get("full_name") or pi.get("display_name")
    system = (
        "You write short, specific job applications for a fresher/early-career candidate. "
        "Use ONLY facts from the candidate data. Never invent skills, employers, titles, dates or numbers. "
        "Every number you write must appear in the candidate data. Plain, direct sentences, no flattery or clichés "
        "('passionate', 'thrilled', 'esteemed'). Return JSON matching the schema."
    )
    example = (
        "STYLE EXAMPLE (approved; copy the shape, not the facts unless they fit this job):\n"
        "opening: I am applying for the Python Backend Developer role at Capgemini Engineering. I build Python services "
        "that connect to databases and third-party APIs, and I focus on making them reliable.\n"
        "bullets:\n"
        "- 13,000+ legal PDFs, scaling to 20,000+: At Lexabari, I built automated Python ETL pipelines that ingest, validate "
        "and structure these documents, and used batched database upserts to cut ingestion latency.\n"
        "- 94%+ retrieval relevance: I integrated the OpenAI and Mistral APIs with Supabase PostgreSQL, adding query routing, "
        "fallback handling and performance monitoring.\n"
        "- 5,819,079 flight records: I built a Python and SQL pipeline that cleaned this data, confirmed zero duplicates and "
        "validated 486,165 airport IDs.\n"
        "- 90% accuracy: I fine-tuned DenseNet-121 and ResNet-50 models for a published chest X-ray study.\n"
        "skills_line: I also built a Django web application during my Codenera training, and I work with FastAPI, REST APIs, Git and Docker.\n"
        "close: I would welcome the chance to discuss how I can contribute to your backend team. Thank you for your time.\n"
    )
    prompt = f"""JOB POST
Role: {job.role_title}
Company: {_known(job.company_name) or '(not named in the post: write "I am applying for the <Role> role." with no company)'}
Hiring manager: {job.hiring_manager_name}
Location: {job.location}
Experience asked: {job.experience_required}
Required skills: {', '.join(job.required_skills)}
Nice to have: {', '.join(job.nice_to_have_skills)}
Summary: {job.job_summary}
How to apply: {job.application_instructions}
Requested subject line: {_known(job.subject_line_instruction) or '(none)'}

MATCHED SKILLS: {', '.join(fit.matched_skills)}

CANDIDATE DATA (the only facts you may use)
{_facts(resume)}

{example}
Candidate name to sign with: {name}
Phone: {pi.get('phone', '')}
LinkedIn: {pi.get('linkedin_url', '')}
The tailored resume PDF and the cover letter PDF are attached; say so in the email.
Do not mention the degree or CGPA in the cover letter; it is added automatically.
"""
    result = llm.complete("cold_email", system, prompt, EmailDraft, app_id=app_id)
    d: EmailDraft = result.data
    # Email subject + body follow Snesha's approved template (fixed wording); the model writes only the cover letter.
    from core.config import PROJECT_ROOT
    from pipeline.email_template import application_email, load_template
    subj, body = application_email(job, pi, load_template(PROJECT_ROOT), post.post_text,
                                   requested_subject=_known(job.subject_line_instruction))
    d = d.model_copy(update={"subject": subj, "body": body})
    c = d.cover_letter
    letter = cover_letter_text(c, job, resume)

    warnings = check_cover_letter(c, resume)
    allowed = _numbers(json.dumps(resume, ensure_ascii=False)) | _numbers(post.post_text) | _numbers(prompt)
    for label, text in (("subject", d.subject), ("email", d.body), ("cover letter", letter)):
        assert_no_discovery_leak(text, where=f"draft {label}")
        extra = _numbers(text) - allowed - _numbers(f"{date.today():%d %B %Y}")
        if extra:
            warnings.append(f"{label} has numbers not in your resume or the post: {sorted(extra)}")
    if _known(job.subject_line_instruction) and job.subject_line_instruction.strip() not in d.subject:
        warnings.append(f"post asked for subject '{job.subject_line_instruction}'")

    cover_tex = cover_pdf = None
    if letter_dir is not None:
        from pipeline.tailor import compile_pdf
        letter_dir.mkdir(parents=True, exist_ok=True)
        cover_tex = letter_dir / f"{file_stem.replace('_Resume_', '_CoverLetter_')}.tex"
        cover_tex.write_text(cover_letter_tex(c, job, resume, headline_tex or _esc(job.role_title)), encoding="utf-8")
        cover_pdf, pages, err = compile_pdf(cover_tex)
        if cover_pdf is None:
            warnings.append(f"cover letter PDF not built: {err[:200]}")
        elif pages and pages > 1:
            warnings.append(f"cover letter is {pages} pages")

    to = job.contact_email or (post.emails[0] if post.emails else "")
    attach = [p.name for p in (resume_pdf, cover_pdf) if p]
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{file_stem}_DRAFT.md"
    path.write_text(
        f"# DRAFT - not sent\n\n"
        f"**Post:** {post.post_url}\n\n"
        f"**Job:** {job.role_title} at {job.company_name} ({job.location}) - match {fit.match_score}%\n\n"
        f"**To:** {to or '(no email found)'}\n\n"
        f"**Subject:** {d.subject}\n\n"
        f"**Attachments:** {', '.join(attach) or '(PDFs not built)'}\n\n"
        f"---\n\n{d.body}\n\n---\n\n## Cover letter\n\n{letter}"
        + (f"\n---\n\n**Checks:** " + "; ".join(warnings) + "\n" if warnings else ""),
        encoding="utf-8",
    )
    # exactly what will be sent if Snesha approves it (main.py --mode send-approved reads this file)
    path.with_suffix(".json").write_text(json.dumps({
        "to": to, "subject": d.subject, "body": d.body, "post_url": post.post_url,
        "attachments": [str(p) for p in (resume_pdf, cover_pdf) if p],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return DraftOutput(path, d, to, result.provider, warnings, cover_tex, cover_pdf, letter)
