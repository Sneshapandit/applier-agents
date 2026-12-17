from pathlib import Path
import json

from pipeline.tailor import SkillLine, TailoredResume, parse_template, render, style_fixes, validate
from core.models import ParsedJob
import pytest
if not (Path(__file__).resolve().parents[1] / "data" / "master_resume.json").exists():
    pytest.skip("needs your private data/master_resume.json", allow_module_level=True)


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = (ROOT / "data" / "master_resume_template.tex").read_text(encoding="utf-8")
RESUME = json.loads((ROOT / "data" / "master_resume.json").read_text(encoding="utf-8"))


def _tailored(parts, **over):
    base = dict(
        role_profile="software_backend_automation",
        headline="Python Backend Developer",
        summary="Software engineer who builds Python automation and data pipelines.",
        skill_lines=[SkillLine(label=l, skills=list(reversed(s))) for l, s in reversed(parts.skill_lines)],
        project_titles=[parts.projects[1][0], parts.projects[3][0], parts.projects[0][0], parts.projects[2][0]],
        training_bullets=[5, 2],
    )
    base.update(over)
    return TailoredResume(**base)


def test_template_parses():
    parts = parse_template(TEMPLATE)
    assert len(parts.skill_lines) == 4
    assert len(parts.projects) == 4
    assert len(parts.training) == 6


def test_render_keeps_experience_verbatim_and_reorders():
    parts = parse_template(TEMPLATE)
    final, notes = validate(_tailored(parts), parts, RESUME, TEMPLATE)
    out = render(final, parts)
    exp = TEMPLATE[TEMPLATE.index(r"\section{Experience}"):TEMPLATE.index(r"\section{Training}")]
    assert exp in out
    titles = [t for t, _ in final.projects]
    assert len(titles) == 3
    assert any("Legal AI" in t for t in titles) and any("Chest X-Ray" in t for t in titles)  # always kept
    assert titles[0] == parts.projects[1][0]                                              # best match first
    assert parts.projects[3][0] not in out
    assert final.training == [parts.training[4], parts.training[1]]
    assert parts.training[0] not in out
    assert "Python Backend Developer" in out
    assert not notes, notes


def test_rejects_invented_numbers_and_skills():
    parts = parse_template(TEMPLATE)
    bad = _tailored(parts, summary="Led a team of 47 engineers shipping Kubernetes at scale.",
                    skill_lines=[SkillLine(label=parts.skill_lines[0][0], skills=["Kubernetes"])])
    final, notes = validate(bad, parts, RESUME, TEMPLATE)
    assert final.summary == parts.summary
    assert dict(final.skill_lines)[parts.skill_lines[0][0]] == parts.skill_lines[0][1]
    assert len(notes) == 2


def test_headline_is_a_role_title_without_invented_skills():
    parts = parse_template(TEMPLATE)
    final, notes = validate(_tailored(parts, headline="JavaScript Developer"), parts, RESUME, TEMPLATE)
    assert "JavaScript" not in final.headline
    assert any("JavaScript" in n for n in notes)
    final, _ = validate(_tailored(parts, headline="Data Engineer"), parts, RESUME, TEMPLATE)
    assert final.headline == "Data Engineer"


def test_style_drops_publications_and_unrelated_certs():
    job = ParsedJob(is_job_post=True, role_title="Python Backend Developer", job_summary="Build Django REST APIs with SQL",
                    required_skills=["Python", "SQL"], nice_to_have_skills=[])
    out = style_fixes(TEMPLATE, job)
    assert r"\section{Publications}" not in out
    cert = out[out.index(r"\section{Certifications}"):]
    assert "SQL" in cert and "Tableau" not in cert
    job2 = ParsedJob(is_job_post=True, role_title="Welder", job_summary="welding", required_skills=[], nice_to_have_skills=[])
    assert r"\section{Certifications}" not in style_fixes(TEMPLATE, job2)
