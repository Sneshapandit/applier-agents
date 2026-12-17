from pathlib import Path
import json

from core.models import ParsedJob
from pipeline.draft import CoverLetter, ResultBullet, check_cover_letter, cover_letter_tex, cover_letter_text
import pytest
if not (Path(__file__).resolve().parents[1] / "data" / "master_resume.json").exists():
    pytest.skip("needs your private data/master_resume.json", allow_module_level=True)


ROOT = Path(__file__).resolve().parents[1]
RESUME = json.loads((ROOT / "data" / "master_resume.json").read_text(encoding="utf-8"))
JOB = ParsedJob(is_job_post=True, role_title="Python Backend Developer", company_name="Capgemini Engineering")


def approved() -> CoverLetter:
    return CoverLetter(
        opening="I am applying for the Python Backend Developer role at Capgemini Engineering. I build Python services "
                "that connect to databases and third-party APIs, and I focus on making them reliable.",
        bullets=[
            ResultBullet(lead="13,000+ legal PDFs, scaling to 20,000+", detail="At Lexabari, I built automated Python ETL pipelines that ingest, validate and structure these documents, and used batched database upserts to cut ingestion latency."),
            ResultBullet(lead="94%+ retrieval relevance", detail="I integrated the OpenAI and Mistral APIs with Supabase PostgreSQL, adding query routing, fallback handling and performance monitoring."),
            ResultBullet(lead="5,819,079 flight records", detail="I built a Python and SQL pipeline that cleaned this data, confirmed zero duplicates and validated 486,165 airport IDs."),
            ResultBullet(lead="90% accuracy", detail="I fine-tuned DenseNet-121 and ResNet-50 models for a published chest X-ray study."),
        ],
        skills_line="I also built a Django web application during my Codenera training, and I work with FastAPI, REST APIs, Git and Docker.",
        close="I would welcome the chance to discuss how I can contribute to your backend team. Thank you for your time.",
    )


def test_approved_letter_passes_checks():
    assert check_cover_letter(approved(), RESUME) == []


def test_invented_number_is_flagged():
    c = approved()
    c.bullets[0] = ResultBullet(lead="40% faster deploys", detail="I sped up releases.")
    assert any("not in your resume" in w for w in check_cover_letter(c, RESUME))


def test_letter_has_degree_and_layout():
    text = cover_letter_text(approved(), JOB, RESUME)
    assert "B.E. in AI & Data Science (CGPA 9.01/10)" in text
    tex = cover_letter_tex(approved(), JOB, RESUME, "Python Backend Developer")
    assert r"\setmainfont{Arial}" in tex and r"\textbf{94\%+ retrieval relevance:}" in tex


def test_unknown_company_is_left_out():
    job = ParsedJob(is_job_post=True, role_title="Data Analyst", company_name="unknown")
    assert "unknown" not in cover_letter_text(approved(), job, RESUME)
    assert "unknown" not in cover_letter_tex(approved(), job, RESUME, "Data Analyst")
