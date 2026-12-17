"""Stage 3: fit scoring with the > threshold gate.

score = skills (Python) * w_skills + projects/experience (model) * w_proj
        + seniority (model) * w_seniority

The skills part is computed here from your resume, so it is the same every run.
The model only judges project fit and seniority. If the local model's total
lands in the ambiguous band, the next provider is asked.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import yaml

from core.llm_client import LLMClient, LLMUnavailable
from core.models import FitJudgement, FitResult, ParsedJob

log = logging.getLogger(__name__)

SYSTEM = (
    "You judge how well a candidate fits a job, using only the candidate data given. "
    "Score projects_experience_score (0-100) on how closely their projects and work match the role's day-to-day work. "
    "Score seniority_score (0-100) on whether their experience level matches what the role asks; "
    "100 = clearly the right level, below 40 = clearly too junior or too senior. "
    "Be strict and realistic. Reply with JSON matching the schema."
)


# ------------------------------------------------------------- skills part
def load_synonyms(path: str | Path | None) -> dict[str, str]:
    """Map every spelling to one canonical name, e.g. 'js' -> 'javascript'."""
    mapping: dict[str, str] = {}
    if path and Path(path).exists():
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        for canonical, others in data.items():
            canon = _norm(canonical)
            mapping[canon] = canon
            for o in others or []:
                mapping[_norm(o)] = canon
    return mapping


def resume_skills(resume: dict) -> set[str]:
    """Every skill named anywhere in the resume: skills groups, technologies /
    tech_stack of experience, training and projects, and per-bullet skill tags."""
    found: set[str] = set()
    for group in (resume.get("skills") or {}).values():
        found.update(group or [])
    for section in ("experience", "professional_training", "projects"):
        for entry in resume.get(section) or []:
            found.update(entry.get("technologies") or [])
            found.update(entry.get("tech_stack") or [])
            for b in entry.get("bullets") or []:
                if isinstance(b, dict):
                    found.update(b.get("skills") or [])
    return {s for s in found if s}


def skills_score(job: ParsedJob, have: set[str], synonyms: dict[str, str]) -> tuple[int, list[str], list[str]]:
    """Required skills count 1, nice-to-have 0.5. Returns (score, matched, missing)."""
    canon_have = {_canon(s, synonyms) for s in have}
    required = job.required_skills or []
    nice = job.nice_to_have_skills or []
    if not required and not nice:
        return 50, [], []        # post lists no skills: neutral

    total = got = 0.0
    matched, missing = [], []
    for skill, weight in [(s, 1.0) for s in required] + [(s, 0.5) for s in nice]:
        total += weight
        if _canon(skill, synonyms) in canon_have:
            got += weight
            matched.append(skill)
        elif weight == 1.0:
            missing.append(skill)
    return round(100 * got / total), matched, missing


def _norm(s: str) -> str:
    return " ".join(str(s).lower().replace("-", " ").split())


def _canon(s: str, synonyms: dict[str, str]) -> str:
    n = _norm(s)
    return synonyms.get(n, synonyms.get(n.replace(" ", ""), n))


# ---------------------------------------------------------------- scoring
def resume_for_prompt(resume: dict) -> str:
    """Resume content WITHOUT contact details (the model doesn't need them)."""
    content = {k: v for k, v in resume.items()
               if k not in ("contact", "personal_info", "meta", "links", "role_profiles", "languages")}
    return json.dumps(content, ensure_ascii=False)[:9000]


def score_job(
    job: ParsedJob,
    resume: dict,
    portfolio: str,
    llm: LLMClient,
    cfg: dict,
    synonyms: dict[str, str],
    app_id: str | None = None,
) -> FitResult:
    m = cfg["matching"]
    w = m["weights"]
    threshold = int(m["min_match_score"])
    low, high = m.get("ambiguous_band", [70, 85])

    # Hard filter before any model call.
    max_years = m.get("max_years_required")
    if job.min_years_required is not None and max_years is not None and job.min_years_required > max_years:
        return FitResult(
            match_score=0, skills_score=0, projects_experience_score=0, seniority_score=0,
            matched_skills=[], missing_skills=[], decision="SKIP", provider="rules",
            reasoning=f"Asks for {job.min_years_required}+ years; limit is {max_years}.",
        )

    s_score, matched, missing = skills_score(job, resume_skills(resume), synonyms)

    def total(j: FitJudgement) -> int:
        return round((s_score * w["skills"] + j.projects_experience_score * w["projects_experience"]
                      + j.seniority_score * w["seniority"]) / sum(w.values()))

    def accept(j: FitJudgement) -> bool:
        return not (low <= total(j) <= high)       # ambiguous -> ask the next provider

    prompt = (
        f"JOB:\n{job.model_dump_json(exclude={'contact_email', 'hiring_manager_name'})}\n\n"
        f"CANDIDATE RESUME (no contact details):\n{resume_for_prompt(resume)}\n\n"
        f"CANDIDATE PORTFOLIO NOTES:\n{portfolio[:4000]}\n\n"
        f"For reference, skills already matched: {matched or 'none'}; missing required: {missing or 'none'}."
    )
    out = llm.complete("score_fit", SYSTEM, prompt, FitJudgement, app_id=app_id, accept=accept)
    j: FitJudgement = out.data
    score = total(j)
    return FitResult(
        match_score=score, skills_score=s_score,
        projects_experience_score=j.projects_experience_score, seniority_score=j.seniority_score,
        matched_skills=matched, missing_skills=missing, reasoning=j.reasoning,
        decision="APPLY" if score > threshold else "SKIP", provider=out.provider,
    )


def score_jobs(parsed, resume: dict, portfolio: str, llm: LLMClient, tracker, cfg: dict, synonyms: dict[str, str]):
    """Score every parsed job. Skips go to Skipped_Posts. Returns [(ParsedPost, FitResult)] to apply for."""
    to_apply, errors = [], []
    for item in parsed:
        try:
            fit = score_job(item.job, resume, portfolio, llm, cfg, synonyms)
        except LLMUnavailable as e:
            errors.append(f"Could not score {item.post.post_url}: {e}")
            continue
        if fit.decision == "APPLY":
            to_apply.append((item, fit))
        else:
            tracker.add_skipped(
                Source_Platform=item.post.source_platform, Company=item.job.company_name,
                Role=item.job.role_title, Recruiter_Email=item.job.contact_email,
                Post_URL=item.post.post_url, Match_Score=fit.match_score,
                Skip_Reason=f"Score {fit.match_score} (skills {fit.skills_score}, projects "
                            f"{fit.projects_experience_score}, seniority {fit.seniority_score}). {fit.reasoning}",
            )
    return to_apply, errors
