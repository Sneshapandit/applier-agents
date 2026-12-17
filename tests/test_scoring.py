from core.models import ParsedJob
from pipeline.parse import clean_job
from core.models import RawPost
from pipeline.score import load_synonyms, resume_skills, score_job, skills_score

RESUME = {
    "contact": {"first_name": "A", "email": "a@b.co"},
    "skills": {"languages": ["Python", "JavaScript"], "databases": ["Postgres"]},
    "projects": [{"tech_stack": ["React"], "bullets": [{"skills": ["Docker"]}]}],
}
CFG = {"matching": {"min_match_score": 80, "weights": {"skills": 50, "projects_experience": 30, "seniority": 20},
                    "ambiguous_band": [70, 85], "max_years_required": 2}}


def syn(tmp_path):
    f = tmp_path / "s.yaml"
    f.write_text("javascript: [js]\npostgresql: [postgres]\n")
    return load_synonyms(f)


def test_skills_with_synonyms(tmp_path):
    job = ParsedJob(is_job_post=True, required_skills=["JS", "PostgreSQL", "Go"], nice_to_have_skills=["Docker"])
    score, matched, missing = skills_score(job, resume_skills(RESUME), syn(tmp_path))
    assert matched == ["JS", "PostgreSQL", "Docker"] and missing == ["Go"]
    assert score == round(100 * 2.5 / 3.5)


def test_experience_filter_skips_without_llm(tmp_path):
    job = ParsedJob(is_job_post=True, min_years_required=5)
    fit = score_job(job, RESUME, "", llm=None, cfg=CFG, synonyms={})
    assert fit.decision == "SKIP" and fit.provider == "rules"


class OneShot:
    def __init__(self, p, s):
        self.p, self.s, self.prompt = p, s, ""

    def complete(self, task, system, prompt, schema, app_id=None, accept=None):
        from core.llm_client import LLMResult
        self.prompt = prompt
        return LLMResult(schema(projects_experience_score=self.p, seniority_score=self.s, reasoning="ok"), "local")


def test_weighted_total_and_threshold(tmp_path):
    job = ParsedJob(is_job_post=True, required_skills=["Python", "React"])   # skills 100
    llm = OneShot(80, 70)
    fit = score_job(job, RESUME, "", llm, CFG, {})
    assert fit.match_score == round((100 * 50 + 80 * 30 + 70 * 20) / 100) == 88
    assert fit.decision == "APPLY"
    assert "a@b.co" not in llm.prompt          # contact details never go to the model


def test_exactly_threshold_is_skip():
    job = ParsedJob(is_job_post=True, required_skills=["Python", "Go"])      # skills 50
    fit = score_job(job, RESUME, "", OneShot(100, 100), CFG, {})              # 25 + 30 + 20 = 75
    assert fit.match_score == 75 and fit.decision == "SKIP"


def test_clean_job_fixes_email_and_name():
    post = RawPost(source_platform="LinkedIn", post_url="u", post_text="t", emails=["hr@acme.com"])
    job = clean_job(ParsedJob(is_job_post=True, contact_email="made@up.com", hiring_manager_name="unknown",
                              required_skills=["Python", "python", " SQL "]), post)
    assert job.contact_email == "hr@acme.com" and job.hiring_manager_name == "Hiring Team"
    assert job.required_skills == ["Python", "SQL"]


def test_skills_from_personal_info_schema():
    resume = {
        "personal_info": {"primary_email": "x@y.co"},
        "skills": {"programming_languages": ["Python"]},
        "experience": [{"technologies": ["Supabase (pgvector)"], "bullets": [{"id": "b", "tags": ["ai"], "text": "t"}]}],
        "professional_training": [{"technologies": ["Django"]}],
        "projects": [{"technologies": ["Power BI"], "bullets": ["plain string bullet"]}],
    }
    assert {"Python", "Supabase (pgvector)", "Django", "Power BI"} <= resume_skills(resume)
    from pipeline.score import resume_for_prompt
    assert "x@y.co" not in resume_for_prompt(resume)
