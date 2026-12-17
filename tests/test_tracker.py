from datetime import date, timedelta

from openpyxl import load_workbook

from core.tracker import Tracker


def make(tmp_path):
    return Tracker(tmp_path / "apps.db")


def test_known_post_in_either_sheet(tmp_path):
    t = make(tmp_path)
    t.add_skipped(Post_URL="u1", Skip_Reason="score 60")
    t.add_application(Post_URL="u2", Status="DRY_RUN")
    assert t.is_known_post("u1") and t.is_known_post("u2") and not t.is_known_post("u3")


def test_duplicate_rules(tmp_path):
    t = make(tmp_path)
    today = date(2026, 12, 14)
    t.add_application(Post_URL="u1", Recruiter_Email="HR@acme.com", Role="SDE", Company="Acme",
                      Date_Applied=today.isoformat(), Status="Applied")
    assert t.duplicate_reason("u1", today=today) == "Post already processed"
    assert "Same recruiter and role" in t.duplicate_reason("u9", "hr@acme.com", "sde", today=today)
    assert "last 30 days" in t.duplicate_reason("u9", "hr@acme.com", "Backend", today=today)
    assert "this week" in t.duplicate_reason("u9", "other@acme.com", "Backend", "ACME", today=today)
    later = today + timedelta(days=31)
    assert t.duplicate_reason("u9", "hr@acme.com", "Backend", "Acme", today=later) is None


def test_export_and_approvals_round_trip(tmp_path):
    t = make(tmp_path)
    app_id = t.add_application(Company="Acme", Role="SDE", Status="Pending")
    t.add_skipped(Company="Beta", Skip_Reason="score 70")
    xlsx = tmp_path / "apps.xlsx"
    assert t.export_xlsx(xlsx) == xlsx

    wb = load_workbook(xlsx)
    assert wb.sheetnames == ["Applications", "Skipped_Posts"]
    ws = wb["Applications"]
    header = [c.value for c in ws[1]]
    ws.cell(row=2, column=header.index("Approve") + 1, value="y")
    wb.save(xlsx)

    assert t.import_approvals(xlsx) == 1
    assert t.applications()[0]["Approve"] == "Y"
    t.export_xlsx(xlsx)  # re-export keeps the mark
    assert t.applications()[0]["Application_ID"] == app_id


def test_followups_due(tmp_path):
    t = make(tmp_path)
    t.add_application(Status="Applied", Follow_Up_Due_Date="2026-12-10")
    t.add_application(Status="Applied", Follow_Up_Due_Date="2026-12-20")
    t.add_application(Status="Replied", Follow_Up_Due_Date="2026-12-01")
    assert len(t.followups_due(date(2026, 12, 14))) == 1
