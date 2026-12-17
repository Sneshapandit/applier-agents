from openpyxl import Workbook, load_workbook

from core.tracker import Tracker


def test_shared_sheet_keeps_other_sheets_and_reads_approvals(tmp_path):
    t = Tracker(tmp_path / "a.db")
    app = t.add_application(Company="Acme", Role="SDE", Recruiter_Email="hr@acme.com", Status="Pending", Date_Applied="")
    book = tmp_path / "Jobs Tracker.xlsx"
    wb = Workbook(); wb.active.title = "Sheet1"; wb.create_sheet("My notes")["A1"] = "keep me"; wb.save(book)
    assert t.export_shared(book) == book
    wb = load_workbook(book)
    assert wb.sheetnames == ["Applications", "My notes"]
    ws = wb["Applications"]
    head = [c.value for c in ws[1]]
    ws.cell(row=2, column=head.index("Approve") + 1, value="Y"); wb.save(book)
    t.export_shared(book)
    assert t.applications("Pending")[0]["Approve"] == "Y"
    assert load_workbook(book)["Applications"].cell(row=2, column=head.index("Company") + 1).value == "Acme"
    t.close()
