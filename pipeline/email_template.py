"""Snesha's approved recruiter email (2026-12-17): built from a fixed template, not written by a model.

Subject: "Role (Job ID) – Snesha Pandit[, B.E. AI & DS (9.01 CGPA)]", under 60 characters, or exactly the subject the
post asks for. Body 50-125 words: greeting by name or "Hiring Team"; one line with role, degree and CGPA and a value
statement for the role type; 2-3 number-first proof lines for that role type; attachments + one question; signature
with phone, LinkedIn, GitHub and portfolio. Follow-ups: two at most, short, in the same thread.

Her facts live in data/email_template.yaml (kept out of git; data/email_template.example.yaml shows the shape).
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

SUBJECT_MAX = 60
_ROLE_TYPES = [
    ("analyst", r"\b(data analyst|business intelligence|bi developer|power bi|analytics)\b"),
    ("data_eng", r"\b(data engineer\w*|etl|data pipeline|big data|databricks|spark)\b"),
    ("ai", r"\b(ai|ml|machine learning|genai|gen ai|llm|nlp|deep learning|data scien\w*|computer vision|rag|mlops)\b"),
    ("backend", r"\b(python|backend|back end|software|developer|sde|full stack|fullstack|engineer)\b"),
]
AREA = {"ai": "AI/ML", "data_eng": "data", "backend": "Python", "analyst": "data"}


def load_template(project_root: Path) -> dict:
    for name in ("email_template.yaml", "email_template.example.yaml"):
        p = project_root / "data" / name
        if p.exists():
            return yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    raise FileNotFoundError("data/email_template.yaml missing")


def role_type(role: str, skills: list[str] | None = None) -> str:
    text = f"{role} {' '.join(skills or [])}".lower()
    for kind, pattern in _ROLE_TYPES:
        if re.search(pattern, role.lower()):
            return kind
    for kind, pattern in _ROLE_TYPES:
        if re.search(pattern, text):
            return kind
    return "backend"


def job_id(*texts: str) -> str:
    for t in texts:
        m = re.search(r"\b(?:job|req(?:uisition)?|ref(?:erence)?)\s*(?:id|no\.?|number|code)?\s*[:#-]?\s*([A-Z0-9][A-Z0-9-]{3,})\b",
                      t or "", re.I)
        if m and any(ch.isdigit() for ch in m.group(1)):
            return m.group(1)
    return ""


def short_name(full_name: str) -> str:
    parts = full_name.split()
    return f"{parts[0]} {parts[-1]}" if len(parts) > 1 else full_name


def short_role(role: str) -> str:
    """A post listing many roles ('GenAI Engineer, Python Developer, ...') -> the first one."""
    return re.split(r"\s*(?:,|;|\||/(?=\s))\s*", role.strip())[0] or role.strip()


def subject(role: str, jid: str, name: str, tpl: dict, requested: str = "") -> str:
    if requested:
        return requested.strip()
    base = f"{short_role(role)}{f' ({jid})' if jid else ''} – {short_name(name)}"
    with_suffix = f"{base}, {tpl.get('subject_suffix', '')}" if tpl.get("subject_suffix") else base
    if len(with_suffix) <= SUBJECT_MAX:
        return with_suffix
    if len(base) <= SUBJECT_MAX:
        return base
    room = SUBJECT_MAX - len(base) + len(short_role(role)) - 1
    return f"{short_role(role)[:room].rstrip()}…{f' ({jid})' if jid else ''} – {short_name(name)}"


def greeting(manager: str) -> str:
    m = (manager or "").strip()
    if not m or m.lower() in ("hiring team", "unknown", "hr", "recruiter", "none", "hiring manager"):
        return "Hi Hiring Team,"
    first = re.sub(r"^(mr|mrs|ms|miss|dr)\.?\s+", "", m, flags=re.I).split()[0]
    return f"Hi {first},"


def signature(personal: dict) -> str:
    def bare(url: str) -> str:
        return re.sub(r"^https?://(www\.)?", "", url or "").rstrip("/")
    bits = [personal.get("phone", "")] + [bare(personal.get(k, "")) for k in ("linkedin_url", "github_url", "portfolio_url")]
    return f"Thank you,\n{personal.get('full_name', '')}\n" + " · ".join(b for b in bits if b)


def pick_proofs(tpl: dict, kind: str, n: int = 2) -> list[str]:
    own = [p["text"] for p in tpl.get("proofs", []) if kind in p.get("tags", [])]
    rest = [p["text"] for p in tpl.get("proofs", []) if kind not in p.get("tags", [])]
    return (own + rest)[:n]


def application_email(job, personal: dict, tpl: dict, post_text: str = "", requested_subject: str = "",
                      proofs: int = 2) -> tuple[str, str]:
    """(subject, body) for one application."""
    role = short_role(job.role_title) or "open"
    kind = role_type(job.role_title, job.required_skills)
    jid = job_id(job.application_instructions, job.job_summary, post_text)
    company = (job.company_name or "").strip()
    at = f" at {company}" if company and company.lower() not in ("unknown", "none", "n/a") else ""
    lines = "\n".join(f"• {p}" for p in pick_proofs(tpl, kind, proofs))
    body = (
        f"{greeting(job.hiring_manager_name)}\n\n"
        f"I'm applying for the {role} role{at}{f' (Job ID {jid})' if jid else ''}. "
        f"{tpl['degree_line']}, and I {tpl['value_statements'][kind]}.\n\n"
        f"A few results that fit this role:\n{lines}\n\n"
        f"My resume and cover letter are attached. {tpl['closing_question']}\n\n"
        f"{signature(personal)}"
    )
    return subject(role, jid, personal.get("full_name", ""), tpl, requested_subject), body


def body_words(body: str) -> int:
    """Words before the signature (the template's 50-125 word rule)."""
    return len(body.split("\nThank you,")[0].split())


def followup_email(n: int, app: dict, personal: dict, tpl: dict) -> str:
    role = short_role(app.get("Role") or "") or "open"
    m = re.search(r"\(([A-Za-z0-9][A-Za-z0-9-]{2,})\)\s*[–-]", app.get("Email_Subject") or "")   # "Role (ID) – Name"
    jid = m.group(1) if m and any(ch.isdigit() for ch in m.group(1)) else job_id(app.get("Email_Subject") or "")
    text = tpl[f"followup_{n}"].format(role=role, job_id=f" (Job ID {jid})" if jid else "",
                                       area=AREA[role_type(app.get("Role") or "")])
    sign = "Thank you" if n == 1 else "Thank you for your time"
    return f"{greeting(app.get('Hiring_Manager_Name') or '')}\n\n{text}\n\n{sign},\n{short_name(personal.get('full_name', ''))}"
