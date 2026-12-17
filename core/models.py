"""Data shapes shared across the pipeline (Pydantic models)."""
from __future__ import annotations

from pydantic import BaseModel, Field


class RawPost(BaseModel):
    """One hiring post as scraped from a platform, before any LLM work."""

    source_platform: str
    post_url: str
    author_name: str = ""
    post_text: str
    published_date: str = ""          # as shown on the site, e.g. "5h"
    emails: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- LLM outputs
class ParsedJob(BaseModel):
    """What the model extracts from one hiring post (task: parse_post)."""

    is_job_post: bool = Field(description="True only if the post advertises an open role")
    hiring_manager_name: str = Field(default="Hiring Team", description="Person to address, else 'Hiring Team'")
    company_name: str = ""
    role_title: str = ""
    location: str = ""
    experience_required: str = Field(default="", description="As written in the post, e.g. '2-4 years'")
    min_years_required: int | None = Field(default=None, description="Lowest number of years asked for, or null")
    required_skills: list[str] = Field(default_factory=list)
    nice_to_have_skills: list[str] = Field(default_factory=list)
    job_summary: str = Field(default="", description="2-3 sentences")
    contact_email: str = ""
    application_instructions: str = Field(default="", description="How the poster wants people to apply")
    subject_line_instruction: str = Field(default="", description="Exact subject line the post asks for, if any")


class FitJudgement(BaseModel):
    """The model's part of fit scoring (task: score_fit). Skills are scored in Python."""

    projects_experience_score: int = Field(ge=0, le=100, description="How well the candidate's projects and work match the role")
    seniority_score: int = Field(ge=0, le=100, description="How well the candidate's level matches what the role asks")
    relevant_items: list[str] = Field(default_factory=list, description="IDs of the most relevant experience/project entries")
    reasoning: str = Field(description="2-4 sentences explaining the scores")


class FitResult(BaseModel):
    """Final fit decision, combined in Python."""

    match_score: int
    skills_score: int
    projects_experience_score: int
    seniority_score: int
    matched_skills: list[str]
    missing_skills: list[str]
    reasoning: str
    decision: str            # APPLY | SKIP
    provider: str = ""
