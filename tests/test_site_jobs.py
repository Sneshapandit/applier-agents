from types import SimpleNamespace

from openpyxl import load_workbook

from core.models import FitJudgement, ParsedJob
from core.tracker import Tracker
from pipeline import site_jobs as sj

CFG = {
    "matching": {"weights": {"skills": 50, "projects_experience": 30, "seniority": 20}, "min_match_score": 50,
                 "ambiguous_band": [45, 60], "max_years_required": 2},
    "search": {"locations": ["Pune", "Bangalore", "Remote"]},
    "site_jobs": {"min_match_score": 80, "max_scored_per_run": 2, "max_prepared_per_run": 5},
}
RESUME = {"skills": {"lang": ["Python", "SQL"]}}

EMAIL_HTML = """<html><head><style>.x{}</style></head><body>
<table><tr><td><a href="https://www.naukri.com/job-listings-ml-engineer-acme-123?src=alert">ML Engineer</a></td></tr>
<tr><td>Acme Labs - Pune - 0-2 Yrs</td></tr>
<tr><td><a href="https://www.naukri.com/job-listings-sales-beta-9">Sales Manager</a> Beta - Pune</td></tr>
<tr><td><a href="https://www.naukri.com/unsubscribe">Unsubscribe</a></td></tr></table></body></html>"""


class FakeLLM:
    """Answers each task with a fixed object; score_fit gives the scores in `fits`, in order."""

    def __init__(self, jobs=None, fits=None):
        self.jobs, self.fits, self.calls = jobs or [], list(fits or []), []

    def complete(self, task, system, prompt, model, **kw):
        self.calls.append(task)
        if model is sj.AlertJobs:
            return SimpleNamespace(data=sj.AlertJobs(jobs=self.jobs), provider="fake")
        if model is FitJudgement:
            p, s = self.fits.pop(0)
            return SimpleNamespace(data=FitJudgement(projects_experience_score=p, seniority_score=s, reasoning="ok"), provider="fake")
        raise AssertionError(task)


def test_html_alert_to_text_keeps_links_and_drops_styles():
    text = sj.html_to_text(EMAIL_HTML)
    assert "ML Engineer [https://www.naukri.com/job-listings-ml-engineer-acme-123?src=alert]" in text
    assert ".x{}" not in text and "Acme Labs - Pune - 0-2 Yrs" in text


def test_site_names():
    assert sj.site_of("Naukri <info@naukri.com>") == "Naukri"
    assert sj.site_of("Indeed <alert@indeed.com>") == "Indeed"
    assert sj.site_of("LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>") == "LinkedIn"
    assert sj.site_of("someone@else.org") == "Other"


def test_extract_drops_jobs_whose_link_is_not_in_the_email():
    real = "https://www.naukri.com/job-listings-ml-engineer-acme-123?src=alert"
    llm = FakeLLM(jobs=[sj.AlertJob(title="ML Engineer", company="Acme Labs", url=real),
                        sj.AlertJob(title="Data Engineer", company="Ghost", url="https://made.up/job")])
    jobs = sj.extract_jobs({"subject": "Jobs for you", "text": sj.html_to_text(EMAIL_HTML)}, llm)
    assert [j.company for j in jobs] == ["Acme Labs"]


def test_title_filter():
    assert sj.title_fits("Jr. AI/ML Engineer") and sj.title_fits("Python Developer") and sj.title_fits("Data Analyst")
    assert not sj.title_fits("Sales Manager") and not sj.title_fits("HR Executive")
    assert not sj.title_fits("Senior Data Engineer") and not sj.title_fits("Business Analyst")


def test_no_skills_scores_on_fit_and_level_only():
    job = ParsedJob(is_job_post=True, role_title="ML Engineer")
    fit = sj.site_score(job, RESUME, "", FakeLLM(fits=[(90, 85)]), CFG, {})
    assert fit.match_score == 88        # (90*30 + 85*20) / 50, not dragged down by a neutral skills score


def test_run_keeps_80_plus_and_builds_one_sheet_per_site(tmp_path, monkeypatch):
    t = Tracker(tmp_path / "a.db")
    emails = [{"id": "e1", "site": "Naukri", "subject": "s", "text": ""}, {"id": "e2", "site": "Indeed", "subject": "s", "text": ""}]
    found = {"e1": [sj.AlertJob(title="ML Engineer", company="Acme", location="Pune", url="https://n/1"),
                    sj.AlertJob(title="Sales Manager", company="Beta", location="Pune", url="https://n/2")],
             "e2": [sj.AlertJob(title="Data Engineer", company="Gamma", location="Remote", url="https://i/3"),
                    sj.AlertJob(title="Python Developer", company="Delta", location="Chennai", url="https://i/4"),
                    sj.AlertJob(title="AI Engineer", company="Eps", location="Bangalore", url="https://i/5")]}
    monkeypatch.setattr(sj, "fetch_alert_emails", lambda m, c, seen: [e for e in emails if e["id"] not in seen])
    monkeypatch.setattr(sj, "extract_jobs", lambda em, llm: found[em["id"]])

    def fake_prepare(cfg, cand, store, row, job, fit, resume, llm, template, rdir, ddir):
        pdf = tmp_path / f"{job.company_name}.pdf"
        pdf.write_text("x")
        store.update(row["Key"], Resume=str(pdf), Cover=str(pdf), Answers="Why this role: ...", State="ready")

    monkeypatch.setattr(sj, "prepare", fake_prepare)
    llm = FakeLLM(fits=[(95, 90), (60, 50), (90, 90)])        # Acme 93, Gamma 56; cap of 2 leaves Eps for later
    book = tmp_path / "apply.xlsx"
    res = sj.run(CFG, None, t, object(), llm, RESUME, "", {}, None, tmp_path, tmp_path, book)
    assert (res.found, res.scored, res.kept, len(res.prepared)) == (5, 2, 1, 1)
    wb = load_workbook(book)
    assert wb.sheetnames == ["Naukri"]
    ws = wb["Naukri"]
    assert ws["C2"].value == "ML Engineer" and ws["B2"].value == 93 and ws["G2"].hyperlink.target == "https://n/1"
    assert ws["H2"].hyperlink.target.startswith("file:")

    ws["L2"] = "Y"                                             # she marks it applied
    wb.save(book)
    res2 = sj.run(CFG, None, t, object(), llm, RESUME, "", {}, None, tmp_path, tmp_path, book)
    assert res2.found == 0 and res2.scored == 1 and len(res2.prepared) == 1      # Eps, held over from run 1
    wb = load_workbook(book)
    assert wb.sheetnames == ["Naukri", "Indeed"] and wb["Naukri"]["L2"].value == "Y"
    assert wb["Indeed"]["C2"].value == "AI Engineer"
