"""Phase 3 (part 1): tailor the one-page LaTeX resume to one job. Dry run only: writes files, sends nothing.

Safety rules (from data/master_resume.json -> meta.anti_hallucination_rules):
- Experience, training, education and dates are copied verbatim from the master template.
- The model may only pick a headline, rewrite the summary, reorder skills inside each line,
  and choose/reorder projects. Everything it returns is checked in Python; anything that
  fails a check falls back to the master text.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field

from core.models import ParsedJob

log = logging.getLogger(__name__)

PROJECT_BLOCK_SEP = "\n\\vspace{2pt}\n"
ALWAYS_PROJECTS = ("legal ai", "legal document", "chest x-ray")   # Snesha: always include these two


# ------------------------------------------------------------------ LLM output
class SkillLine(BaseModel):
    label: str = Field(description="The line's label, copied exactly")
    skills: list[str] = Field(description="The SAME skills as given for this line, reordered most relevant first")


class TailoredResume(BaseModel):
    role_profile: str = Field(description="One of the given role_profile keys")
    headline: str = Field(description="The role title shown under the name, 2-5 words, e.g. 'Python Backend Developer'. "
                                      "Use the job's title if the candidate fits it, else the closest target title given. No company name.")
    summary: str = Field(description="3 sentences, max 75 words. No new numbers, companies or skills.")
    skill_lines: list[SkillLine] = Field(description="Every skills line, in the order to show them")
    project_titles: list[str] = Field(description="All project titles copied exactly, most relevant to this job first")
    training_bullets: list[int] = Field(default_factory=list, description="Numbers of the 2-3 training bullets most relevant to this job")
    matched_keywords: list[str] = Field(default_factory=list, description="JD keywords the resume now covers")


@dataclass
class TemplateParts:
    text: str
    headline: str
    summary: str
    skill_lines: list[tuple[str, list[str]]]
    projects: list[tuple[str, str]]            # (title, block)
    projects_span: tuple[int, int]
    skills_span: tuple[int, int]
    training: list[str] = field(default_factory=list)   # training \item lines


@dataclass
class TailorOutput:
    tex_path: Path
    pdf_path: Path | None
    pages: int | None
    notes: list[str] = field(default_factory=list)
    tailored: TailoredResume | None = None
    headline: str = ""                         # role title shown under the name (LaTeX)


# ------------------------------------------------------------------ template parsing
def parse_template(text: str) -> TemplateParts:
    head = re.search(r"\{\\small\\bfseries\\color\{primary\} (.+?)\} \\\\\[3pt\]", text)
    summ = re.search(r"\\section\{(?:Professional )?Summary\}\n\{\\small\\color\{ink\}\n(.+?)\n\}", text, re.S)
    skills = re.search(r"\\section\{Technical Skills\}\n\{\\small\n(.+?)\n\}", text, re.S)
    projs = re.search(r"\\section\{(?:Selected )?Projects\}\n\n(.+?)\n\n% -", text, re.S)
    if not (head and summ and skills and projs):
        raise ValueError("Resume template layout not recognised (headline/summary/skills/projects)")

    lines = []
    for raw in skills.group(1).split("\n"):
        m = re.match(r"\\textbf\{(.+?):\} (.+?)( \\\\)?$", raw.strip())
        if m:
            lines.append((m.group(1), [s.strip() for s in m.group(2).split(", ")]))

    projects = []
    for block in projs.group(1).split(PROJECT_BLOCK_SEP):
        t = re.match(r"\\textbf\{(.+?)\}", block.strip())
        if t:
            projects.append((t.group(1), block.strip()))

    tr = re.search(r"\\section\{(?:Professional )?Training\}.*?\\begin\{itemize\}\\small\n(.+?)\n\\end\{itemize\}", text, re.S)
    training = [l.strip() for l in tr.group(1).split("\n") if l.strip().startswith("\\item")] if tr else []
    return TemplateParts(text, head.group(1), summ.group(1), lines, projects, projs.span(1), skills.span(1), training)


# ------------------------------------------------------------------ helpers
def latex_escape(s: str) -> str:
    s = s.replace("\\", r"\textbackslash{}")
    for ch in "&%$#_":
        s = s.replace(ch, "\\" + ch)
    s = s.replace("\u2013", "--").replace("\u2014", "---").replace("\u2019", "'").replace("\u2018", "`")
    return s.replace("~", r"\textasciitilde{}").replace("^", r"\textasciicircum{}")


def _unescape(s: str) -> str:
    return re.sub(r"\\([&%$#_])", r"\1", s).replace("$|$", "|").replace("--", "-")


def _numbers(s: str) -> set[str]:
    return set(re.findall(r"\d+(?:[.,]\d+)?", s.replace(",", "")))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9+#]", "", s.lower())


def pick_role_profile(job: ParsedJob, resume: dict) -> str:
    title = _norm(job.role_title)
    for key, prof in resume["role_profiles"].items():
        if any(_norm(t) in title or title in _norm(t) for t in prof.get("target_titles", []) if title):
            return key
    return "software_backend_automation"


def build_prompt(job: ParsedJob, parts: TemplateParts, resume: dict, profile_key: str) -> tuple[str, str]:
    system = (
        "You tailor a one-page resume to a job. You never invent anything: no new skills, tools, "
        "companies, titles, dates or numbers. You only reorder and rephrase what is given. "
        "Return JSON matching the schema."
    )
    profiles = {k: {"headline": v["headline"], "summary": v["summary"]} for k, v in resume["role_profiles"].items()}
    skills = "\n".join(f"- {label}: {', '.join(items)}" for label, items in parts.skill_lines)
    projects = "\n".join(f"- {_unescape(t)}" for t, _ in parts.projects)
    training = "\n".join(f"{i}. {_unescape(b[6:])}" for i, b in enumerate(parts.training, 1))
    titles = sorted({t for v in resume["role_profiles"].values() for t in v.get("target_titles", [])})
    prompt = f"""JOB
Title: {job.role_title}
Company: {job.company_name}
Location: {job.location}
Experience asked: {job.experience_required}
Required skills: {', '.join(job.required_skills)}
Nice to have: {', '.join(job.nice_to_have_skills)}
Summary: {job.job_summary}

ROLE PROFILES (pick the closest key; suggested: {profile_key})
{profiles}

CURRENT SUMMARY
{_unescape(parts.summary)}

SKILL LINES (keep every label and every skill; only reorder lines and the skills inside each line)
{skills}

PROJECTS (rank all of them for this job, copy titles exactly)
{projects}

TRAINING BULLETS (pick the 2-3 most relevant by number)
{training}

TARGET TITLES you may use as the headline: {titles}

Rules:
- headline: a short role title (2-5 words), like "Python Backend Developer".
- summary: 3 short sentences, max 60 words, lead with what this job needs. Use only facts and numbers that appear above.
- Do not mention the company name or claim skills that are not listed above.
"""
    return system, prompt


def validate(t: TailoredResume, parts: TemplateParts, resume: dict, source_text: str) -> tuple[TemplateParts, list[str]]:
    """Return the parts to render plus notes on anything that was rejected."""
    notes: list[str] = []
    allowed_numbers = _numbers(_unescape(source_text)) | _numbers(str(resume))

    headline = parts.headline
    known = (_unescape(source_text) + " " + json.dumps(resume, ensure_ascii=False)).lower()
    titles = {_norm(t): t for v in resume["role_profiles"].values() for t in v.get("target_titles", [])}
    words = [w for w in re.split(r"[\s/|,&-]+", t.headline.strip()) if w]
    generic = {"engineer", "developer", "intern", "associate", "junior", "trainee", "graduate", "analyst", "and", "software",
               "backend", "back-end", "full", "stack", "ai", "ml", "data", "applied", "entry", "level", "i", "1"}
    unknown = [w for w in words if w.lower() not in generic and w.lower() not in known]
    if t.headline and _norm(t.headline) in titles:
        headline = latex_escape(titles[_norm(t.headline)])
    elif t.headline and 2 <= len(words) <= 6 and not unknown and not _numbers(t.headline):
        headline = latex_escape(t.headline.strip())
    else:
        prof = resume["role_profiles"].get(t.role_profile) or next(iter(resume["role_profiles"].values()))
        headline = latex_escape(prof["target_titles"][0])
        notes.append(f"headline '{t.headline}' not used ({'not on your resume: ' + str(unknown) if unknown else 'not a role title'})")

    summary = parts.summary
    words = len(t.summary.split())
    new_nums = _numbers(t.summary) - allowed_numbers
    if t.summary and words <= 90 and not new_nums:
        summary = latex_escape(t.summary.strip())
    else:
        notes.append(f"summary rejected ({words} words, unknown numbers {sorted(new_nums)}), kept master summary")

    by_label = {label: items for label, items in parts.skill_lines}
    lines: list[tuple[str, list[str]]] = []
    for line in t.skill_lines:
        orig = by_label.get(line.label)
        if orig is None:
            continue
        if sorted(line.skills) == sorted(orig):
            lines.append((line.label, line.skills))
        else:
            notes.append(f"skills line '{line.label}' changed contents, kept master order")
            lines.append((line.label, orig))
    seen = {label for label, _ in lines}
    lines += [(label, items) for label, items in parts.skill_lines if label not in seen]

    by_title = {_norm(_unescape(title)): (title, block) for title, block in parts.projects}
    ranked = [by_title[_norm(p)] for p in t.project_titles if _norm(p) in by_title]
    ranked = list(dict.fromkeys(ranked + list(parts.projects)))           # unranked ones go last
    must = [p for p in ranked if any(k in p[0].lower() for k in ALWAYS_PROJECTS)]
    others = [p for p in ranked if p not in must]
    keep = must + others[: max(0, 3 - len(must))]
    projects = [p for p in ranked if p in keep]

    training = list(parts.training)
    picks = [n for n in dict.fromkeys(t.training_bullets) if 1 <= n <= len(parts.training)][:3]
    if len(picks) >= 2:
        training = [parts.training[n - 1] for n in picks]
    elif parts.training:
        notes.append("training bullets not chosen, kept the first ones")
        training = parts.training[:3]

    return TemplateParts(parts.text, headline, summary, lines, projects, parts.projects_span, parts.skills_span, training), notes


def render(parts: TemplateParts, original: TemplateParts) -> str:
    text = original.text
    skills_tex = " \\\\\n".join(f"\\textbf{{{label}:}} {', '.join(items)}" for label, items in parts.skill_lines)
    projects_tex = PROJECT_BLOCK_SEP.join(block for _, block in parts.projects)
    # replace from the end so earlier spans stay valid
    for (start, end), new in sorted(
        [(original.projects_span, projects_tex), (original.skills_span, skills_tex)], reverse=True
    ):
        text = text[:start] + new + text[end:]
    if original.training and parts.training != original.training:
        old = "\n".join("  " + b for b in original.training)
        new = "\n".join("  " + b for b in parts.training)
        text = text.replace(old, new, 1)
    text = text.replace(original.headline, parts.headline, 1)
    text = text.replace(original.summary, parts.summary, 1)
    return text


def _keep_training_bullets(n: int):
    def step(tex: str) -> str:
        start = max(tex.find(r"\section{Training}"), tex.find(r"\section{Professional Training}"))
        b = tex.find(r"\begin{itemize}", start)
        e = tex.find(r"\end{itemize}", b)
        if start < 0 or b < 0 or e < 0:
            return tex
        items = [l for l in tex[b:e].split("\n") if l.strip().startswith(r"\item")]
        head = tex[b:e].split("\n")[0]
        return tex[:b] + head + "\n" + "\n".join(items[:n]) + "\n" + tex[e:]
    return step


def _drop_last_project(tex: str) -> str:
    start = max(tex.find(r"\section{Projects}"), tex.find(r"\section{Selected Projects}"))
    end = tex.find("% -", start)
    body = tex[start:end]
    cut = body.rfind(PROJECT_BLOCK_SEP)
    if cut < 0 or body.count(PROJECT_BLOCK_SEP) < 2:      # keep at least 2 projects
        return tex
    return tex[:start] + body[:cut] + "\n\n" + tex[end:]


def shrink_steps():
    """Ways to fit one page, gentlest first. They only remove or tighten; nothing is reworded."""
    return [
        _keep_training_bullets(3),
        lambda t: t.replace("top=0.45in, bottom=0.45in, left=0.5in, right=0.5in", "top=0.35in, bottom=0.35in, left=0.45in, right=0.45in"),
        lambda t: t.replace("itemsep=1.5pt", "itemsep=0.5pt"),
        lambda t: t.replace(r"\setlist[itemize]", r"\titlespacing*{\section}{0pt}{5pt}{7pt}" + "\n" + r"\setlist[itemize]", 1)
        if r"\titlespacing" not in t else t,
        _keep_training_bullets(2),
        _first_project_bullet_only,
        _drop_training_tools_line,
        _drop_last_project,
        _keep_training_bullets(1),
    ]


def _first_project_bullet_only(tex: str) -> str:
    start = max(tex.find(r"\section{Projects}"), tex.find(r"\section{Selected Projects}"))
    end = tex.find("% -", start)
    body = re.sub(r"(\\begin\{itemize\}\\small\n\s*\\item[^\n]*\n)(?:\s*\\item[^\n]*\n)+", r"\1", tex[start:end])
    return tex[:start] + body + tex[end:]


def _drop_training_tools_line(tex: str) -> str:
    return re.sub(r"\{\\footnotesize(?:\\textit)?\{Tools \\& Technologies:[^\n]*\}\}\n", "", tex, count=1)


def compile_pdf(tex_path: Path) -> tuple[Path | None, int | None, str]:
    exe = shutil.which("xelatex")
    if not exe:
        for cand in (Path.home() / "AppData/Local/Programs/MiKTeX/miktex/bin/x64/xelatex.exe",
                     Path("C:/Program Files/MiKTeX/miktex/bin/x64/xelatex.exe")):
            if cand.exists():
                exe = str(cand)
                break
    if not exe:
        return None, None, "xelatex not found (install MiKTeX)"
    proc = subprocess.run(
        [exe, "-interaction=nonstopmode", "-halt-on-error", tex_path.name],
        cwd=tex_path.parent, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
    )
    for ext in (".aux", ".log", ".out"):        # LaTeX leftovers, for resumes and cover letters alike
        tex_path.with_suffix(ext).unlink(missing_ok=True)
    pdf = tex_path.with_suffix(".pdf")
    # TeX wraps its log at 79 characters, so a long file name can split this line: join lines first
    m = re.search(r"Output written on .+? \((\d+) pages?", proc.stdout.replace("\r", "").replace("\n", ""))
    pages = int(m.group(1)) if m else None
    if proc.returncode != 0 or not pdf.exists():
        return None, pages, proc.stdout[-1500:]
    return pdf, pages, ""


CERT_TOPICS = ["sql", "power bi", "machine learning", "pytorch", "deep learning", "data analy", "data visual", "tableau", "python"]


def style_fixes(tex: str, job: ParsedJob) -> str:
    """Snesha's approved layout (2026-12-17, Capgemini example): Arial, blue titles, black text,
    no Publications section, certifications only when they relate to the job.
    (Fonts and colours come from data/master_resume_template.tex.)"""
    # Publications: not shown (the chest X-ray project already says it was published)
    tex = re.sub(r"\n\\section\{Publications\}\n\{\\small\n.*?\n\}\n", "\n", tex, flags=re.S)
    tex = re.sub(r"\n\\textbf\{Publication:\}[^\n]*", "", tex)            # older template
    # Certifications: keep only the ones that match this job; drop the section if none do
    job_text = " ".join([job.role_title, job.job_summary, *job.required_skills, *job.nice_to_have_skills]).lower()
    m = re.search(r"\\section\{Certifications\}\n\{\\small\n(.*?)\n\}\n", tex, re.S)
    if m:
        items = [i.strip() for i in m.group(1).split(r"\textperiodcentered{}")]
        kept = [i for i in items if any(t in i.lower() and t in job_text for t in CERT_TOPICS)]
        repl = ("\\section{Certifications}\n{\\small\n" + r" \textperiodcentered{} ".join(kept) + "\n}\n") if kept else ""
        tex = tex[:m.start()] + repl + tex[m.end():]
    return tex


def tailor_resume(job: ParsedJob, resume: dict, template_path: Path, out_dir: Path, llm, file_stem: str,
                  app_id: str | None = None) -> TailorOutput:
    source = template_path.read_text(encoding="utf-8")
    parts = parse_template(source)
    profile_key = pick_role_profile(job, resume)
    system, prompt = build_prompt(job, parts, resume, profile_key)
    result = llm.complete("tailor_resume", system, prompt, TailoredResume, app_id=app_id)
    tailored: TailoredResume = result.data
    final, notes = validate(tailored, parts, resume, source)
    tex = style_fixes(render(final, parts), job)

    out_dir.mkdir(parents=True, exist_ok=True)
    tex_path = out_dir / f"{file_stem}.tex"
    tex_path.write_text(tex, encoding="utf-8")
    pdf, pages, err = compile_pdf(tex_path)
    steps = iter(shrink_steps())
    while not err and pages and pages > 1:
        step = next(steps, None)
        if step is None:
            break
        tex = step(tex)
        tex_path.write_text(tex, encoding="utf-8")
        pdf, pages, err = compile_pdf(tex_path)
    if err:
        notes.append(f"PDF not built: {err}")
    elif pages and pages > 1:
        notes.append(f"PDF is {pages} pages, expected 1")
    notes.insert(0, f"written by {getattr(result, 'provider', '?')}, profile {tailored.role_profile or profile_key}")
    return TailorOutput(tex_path, pdf, pages, notes, tailored, final.headline)
