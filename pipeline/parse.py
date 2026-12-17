"""Stage 2: turn each new RawPost into a ParsedJob, then apply duplicate rules."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from core.llm_client import LLMClient, LLMUnavailable
from core.models import ParsedJob, RawPost
from core.tracker import Tracker

log = logging.getLogger(__name__)

SYSTEM = (
    "You extract job details from a social media hiring post. "
    "Use only what the post says; never guess a company, email or skill that is not written there. "
    "Leave a field empty (or null) when the post does not say it. "
    "Skills: short names like 'Python', 'React', 'PostgreSQL'. "
    "Reply with JSON matching the schema."
)


@dataclass
class ParsedPost:
    post: RawPost
    job: ParsedJob
    provider: str


@dataclass
class ParseResult:
    jobs: list[ParsedPost] = field(default_factory=list)
    skipped: int = 0
    errors: list[str] = field(default_factory=list)


def build_prompt(post: RawPost) -> str:
    emails = ", ".join(post.emails) or "none"
    return (
        f"Post author: {post.author_name or 'unknown'}\n"
        f"Emails found in the post: {emails}\n"
        f"--- POST START ---\n{post.post_text[:6000]}\n--- POST END ---\n"
        "contact_email must be one of the emails found in the post."
    )


def parse_posts(posts: list[RawPost], llm: LLMClient, tracker: Tracker, cfg: dict) -> ParseResult:
    result = ParseResult()
    dd = cfg.get("dedupe", {})
    for post in posts:
        try:
            out = llm.complete("parse_post", SYSTEM, build_prompt(post), ParsedJob)
        except LLMUnavailable as e:
            result.errors.append(f"Could not parse {post.post_url}: {e}")
            continue
        job = clean_job(out.data, post)

        if not job.is_job_post:
            _skip(tracker, post, job, None, "Not a job post")
            result.skipped += 1
            continue
        reason = tracker.duplicate_reason(
            post.post_url, job.contact_email, job.role_title, job.company_name,
            recruiter_cooldown_days=dd.get("same_recruiter_cooldown_days", 30),
            max_per_company_per_week=dd.get("max_applications_per_company_per_week", 1),
        )
        if reason:
            _skip(tracker, post, job, None, reason)
            result.skipped += 1
            continue
        result.jobs.append(ParsedPost(post, job, out.provider))
    return result


def clean_job(job: ParsedJob, post: RawPost) -> ParsedJob:
    """Fix the things a small model gets wrong most often."""
    email = (job.contact_email or "").strip().lower()
    if email not in post.emails:
        email = post.emails[0] if post.emails else ""
    name = (job.hiring_manager_name or "").strip()
    if not name or name.lower() in ("unknown", "n/a", "none"):
        name = "Hiring Team"
    return job.model_copy(update={
        "contact_email": email,
        "hiring_manager_name": name,
        "required_skills": _unique(job.required_skills),
        "nice_to_have_skills": _unique(job.nice_to_have_skills),
    })


def _unique(items: list[str]) -> list[str]:
    seen, out = set(), []
    for s in items:
        key = s.strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(s.strip())
    return out


def _skip(tracker: Tracker, post: RawPost, job: ParsedJob, score, reason: str) -> None:
    tracker.add_skipped(
        Source_Platform=post.source_platform, Company=job.company_name, Role=job.role_title,
        Recruiter_Email=job.contact_email, Post_URL=post.post_url, Match_Score=score, Skip_Reason=reason,
    )
