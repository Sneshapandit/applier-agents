import sqlite3
from datetime import date
from types import SimpleNamespace

from openpyxl import Workbook

from core.mailer import build_message, reply_headers
from core.tracker import Tracker
from pipeline.followup import check_replies, classify_thread, followup_email, write_followups

ME = "jane@example.com"
CAND = SimpleNamespace(full_name="Jane Doe", phone="+91 90000 00000", linkedin_url="https://linkedin.com/in/jane-doe", email=ME)


def msg(sender, subject="Application for SDE - Jane Doe", auto="", day="Wed, 17 Dec 2026 10:00:00 +0530", mid="m"):
    return {"id": mid, "from": sender, "subject": subject, "date": day, "message_id": f"<{mid}@mail>", "auto_submitted": auto}


def test_own_messages_are_not_replies():
    assert classify_thread([msg(f"Jane Doe <{ME}>")], ME).kind == "none"


def test_recruiter_answer_is_a_reply():
    st = classify_thread([msg(ME), msg("Asha HR <hr@acme.com>", "Re: Application", day="Fri, 19 Dec 2026 09:00:00 +0530")], ME)
    assert st.kind == "replied" and "hr@acme.com" in st.sender and st.when == "2026-12-19"


def test_bounce_and_out_of_office():
    assert classify_thread([msg(ME), msg("Mail Delivery Subsystem <mailer-daemon@googlemail.com>", "Delivery Status Notification (Failure)")], ME).kind == "bounced"
    assert classify_thread([msg(ME), msg("hr@acme.com", "Automatic reply: Application")], ME).kind == "auto_reply"
    assert classify_thread([msg(ME), msg("hr@acme.com", "Re: x", auto="auto-replied")], ME).kind == "auto_reply"
    # a real answer after an out-of-office still counts as a reply
    assert classify_thread([msg(ME), msg("hr@acme.com", "Out of office"), msg("boss@acme.com", "Re: x")], ME).kind == "replied"


def _sent_app(t: Tracker, **extra) -> str:
    fields = dict(Company="Acme", Role="SDE", Recruiter_Email="hr@acme.com", Status="Applied", Date_Applied="2026-12-17",
                  Gmail_Thread_ID="t1", Gmail_Message_ID="m1", Follow_Up_Due_Date="2026-12-20",
                  Email_Subject="Application for SDE - Jane Doe", Notes="draft: C:/x/Jane_Doe_Resume_Acme_20261217_DRAFT.md")
    fields.update(extra)
    return t.add_application(**fields)


def test_followups_due_after_due_date_and_at_most_twice(tmp_path):
    t = Tracker(tmp_path / "a.db")
    _sent_app(t)
    assert t.followups_due(date(2026, 12, 19)) == []
    assert len(t.followups_due(date(2026, 12, 20))) == 1
    _sent_app(t, Post_URL="u2", Status="Replied")
    _sent_app(t, Post_URL="u3", Status="Follow-Up Sent", Follow_Ups_Sent="1", Follow_Up_Due_Date="2026-12-27")
    _sent_app(t, Post_URL="u4", Status="Follow-Up Sent", Follow_Ups_Sent="2", Follow_Up_Due_Date="")
    assert len(t.followups_due(date(2026, 12, 25))) == 1            # only the first one
    assert len(t.followups_due(date(2026, 12, 27))) == 2            # plus u3's final note
    assert len(t.followups_due(date(2026, 12, 27), max_followups=1)) == 1


def test_check_replies_updates_tracker(tmp_path):
    t = Tracker(tmp_path / "a.db")
    app_id = _sent_app(t)
    mailer = SimpleNamespace(thread_messages=lambda tid: [msg(ME), msg("hr@acme.com", "Re: Application")])
    changed = check_replies(mailer, t, ME, today=date(2026, 12, 18))
    row = t.applications()[0]
    assert len(changed) == 1 and row["Status"] == "Replied" and row["Last_Checked_Date"] == "2026-12-18"
    assert row["Application_ID"] == app_id and "reply from hr@acme.com" in row["Notes"]
    assert t.followups_due(date(2026, 12, 25)) == []


TPL = {
    "followup_1": "Following up on my application for the {role} role{job_id}. I'm still very interested.\n\nIs the role still open?",
    "followup_2": "One last note on the {role} role. If it's been filled, I'd be glad to be considered for similar {area} roles on your team.",
}


def test_followup_draft_wording_and_file(tmp_path):
    t = Tracker(tmp_path / "a.db")
    _sent_app(t, Hiring_Manager_Name="Asha Rao", Email_Subject="Data Engineer (REQ-4521) – Jane Doe", Role="Data Engineer")
    subject, body = followup_email(t.applications()[0], CAND, TPL)
    assert subject == "Re: Data Engineer (REQ-4521) – Jane Doe"
    assert body.startswith("Hi Asha,") and "Data Engineer role (Job ID REQ-4521)" in body
    assert body.endswith("Thank you,\nJane Doe") and "Dear" not in body
    drafted = write_followups(t, CAND, tmp_path / "drafts", today=date(2026, 12, 20), tpl=TPL)
    assert drafted[0][1].name == "Jane_Doe_Resume_Acme_20261217_FOLLOWUP1.md"
    assert drafted[0][1].with_suffix(".json").exists()


def test_second_followup_is_the_final_note(tmp_path):
    t = Tracker(tmp_path / "a.db")
    _sent_app(t, Status="Follow-Up Sent", Follow_Ups_Sent="1", Role="ML Engineer")
    subject, body = followup_email(t.applications()[0], CAND, TPL)
    assert body.startswith("Hi Hiring Team,") and "similar AI/ML roles" in body and "Thank you for your time," in body
    drafted = write_followups(t, CAND, tmp_path / "drafts", today=date(2026, 12, 20), tpl=TPL)
    assert drafted[0][1].name.endswith("_FOLLOWUP2.md")


def test_reply_headers_thread_the_followup():
    m = build_message("Jane Doe", ME, "hr@acme.com", "Re: Application", "Hello", [])
    m = reply_headers(m, "<abc@mail>", "Application")
    assert m["Subject"] == "Re: Application" and m["In-Reply-To"] == "<abc@mail>" and m["References"] == "<abc@mail>"


def test_old_database_gets_new_column_and_followup_approval_is_read(tmp_path):
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute('CREATE TABLE applications ("Application_ID" TEXT PRIMARY KEY, "Status" TEXT, "Approve" TEXT)')
    con.execute("INSERT INTO applications VALUES ('a1', 'Applied', 'Y')")
    con.commit()
    con.close()
    t = Tracker(db)
    wb = Workbook()
    ws = wb.active
    ws.title = "Applications"
    ws.append(["Application_ID", "Approve", "Approve_Follow_Up"])
    ws.append(["a1", "Y", "y"])
    wb.save(tmp_path / "t.xlsx")
    t.import_approvals(tmp_path / "t.xlsx")
    assert t.applications()[0]["Approve_Follow_Up"] == "Y"
