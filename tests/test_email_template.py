from core.models import ParsedJob
from pipeline import email_template as et

TPL = {
    "subject_suffix": "B.E. AI & DS (9.01 CGPA)",
    "degree_line": "I'm a B.E. graduate in AI & Data Science (CGPA 9.01/10)",
    "value_statements": {"ai": "build AI things", "data_eng": "build pipelines", "backend": "build services",
                         "analyst": "build dashboards"},
    "proofs": [{"text": "94%+ relevance", "tags": ["ai", "backend"]}, {"text": "13,000+ PDFs", "tags": ["data_eng", "backend"]},
               {"text": "5,819,079 records", "tags": ["data_eng", "analyst"]}],
    "closing_question": "Would you be open to a short call this week or next to see if I'm a fit?",
}
ME = {"full_name": "Jane Q Doe", "phone": "+91 90000 00000", "linkedin_url": "https://www.linkedin.com/in/jane",
      "github_url": "https://github.com/jane", "portfolio_url": ""}


def test_subject_fits_60_characters_and_drops_suffix_first():
    assert et.subject("SDE", "", "Jane Q Doe", TPL) == "SDE – Jane Doe, B.E. AI & DS (9.01 CGPA)"
    s = et.subject("Python Backend Developer", "547438", "Jane Q Doe", TPL)
    assert s == "Python Backend Developer (547438) – Jane Doe" and len(s) <= 60
    long = et.subject("Senior Principal Machine Learning Platform Engineer, Generative AI", "", "Jane Q Doe", TPL)
    assert len(long) <= 60 and long.endswith("– Jane Doe")
    assert et.subject("x", "", "Jane", TPL, requested="Application - SDE - Jane") == "Application - SDE - Jane"


def test_body_follows_template():
    job = ParsedJob(is_job_post=True, role_title="Python Backend Developer", company_name="Acme",
                    hiring_manager_name="Ms. Asha Rao", application_instructions="Job ID: 547438")
    subject, body = et.application_email(job, ME, TPL)
    assert body.startswith("Hi Asha,\n\nI'm applying for the Python Backend Developer role at Acme (Job ID 547438).")
    assert "and I build services." in body and "• 94%+ relevance\n• 13,000+ PDFs" in body
    assert "My resume and cover letter are attached. Would you be open" in body
    assert body.endswith("Jane Q Doe\n+91 90000 00000 · linkedin.com/in/jane · github.com/jane")
    assert 50 <= et.body_words(body) <= 125 and "Dear" not in body


def test_role_types_pick_the_right_proofs():
    assert et.role_type("Data Engineer") == "data_eng" and et.role_type("Jr. AI/ML Engineer") == "ai"
    assert et.role_type("Data Analyst") == "analyst" and et.role_type("Software Engineer") == "backend"
    assert et.pick_proofs(TPL, "analyst") == ["5,819,079 records", "94%+ relevance"]


def test_many_roles_in_one_post_use_the_first():
    assert et.short_role("GenAI Engineer, Python Developer, ML Engineer") == "GenAI Engineer"
    assert et.greeting("Hiring Team") == "Hi Hiring Team," and et.greeting("unknown") == "Hi Hiring Team,"
