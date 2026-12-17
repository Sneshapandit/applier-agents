"""Application tracker.

SQLite (tracker/applications.db) is the real store. At the end of each run
export_xlsx() rebuilds tracker/applications.xlsx for you to read and to mark
Approve = Y in approve mode. Excel being open can never break a run.
"""
from __future__ import annotations

import os
import sqlite3
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

from core.identity import assert_no_discovery_leak

APPLICATION_COLUMNS = [
    "Application_ID", "Date_Applied", "Source_Platform", "Company", "Role", "Location",
    "Hiring_Manager_Name", "Recruiter_Email", "Post_URL", "Match_Score",
    "Resume_File_Path", "Cover_Letter_File_Path", "Email_Subject",
    "Gmail_Thread_ID", "Gmail_Message_ID", "Status", "Approve",
    "Follow_Up_Due_Date", "Approve_Follow_Up", "Follow_Up_Sent_Date", "Follow_Ups_Sent", "Last_Checked_Date",
    "Local_Model", "Notes",
]
# Columns written to Snesha's own OneDrive sheet (Application_ID + Approve keep the approval flow working there)
SHARED_COLUMNS = [
    "Date_Applied", "Company", "Role", "Location", "Recruiter_Email", "Match_Score", "Status", "Approve",
    "Follow_Up_Due_Date", "Approve_Follow_Up", "Follow_Up_Sent_Date", "Email_Subject", "Post_URL", "Application_ID",
]
# Approval columns read back from the Excel files: Approve sends the application, Approve_Follow_Up its follow-up
APPROVAL_COLUMNS = ("Approve", "Approve_Follow_Up")
SKIPPED_COLUMNS = [
    "Date_Scraped", "Source_Platform", "Company", "Role", "Recruiter_Email",
    "Post_URL", "Match_Score", "Skip_Reason",
]
STATUSES = {"DRY_RUN", "Pending", "Applied", "Follow-Up Sent", "Replied", "Failed", "needs_review"}


class Tracker:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self._create_tables()

    # ------------------------------------------------------------------ setup
    def _create_tables(self) -> None:
        app_cols = ", ".join(f'"{c}" TEXT' for c in APPLICATION_COLUMNS if c != "Application_ID")
        skip_cols = ", ".join(f'"{c}" TEXT' for c in SKIPPED_COLUMNS)
        self.conn.execute(f'CREATE TABLE IF NOT EXISTS applications ("Application_ID" TEXT PRIMARY KEY, {app_cols})')
        self.conn.execute(f"CREATE TABLE IF NOT EXISTS skipped_posts (id INTEGER PRIMARY KEY AUTOINCREMENT, {skip_cols})")
        have = {r[1] for r in self.conn.execute("PRAGMA table_info(applications)")}
        for col in APPLICATION_COLUMNS:            # columns added in later versions
            if col not in have:
                self.conn.execute(f'ALTER TABLE applications ADD COLUMN "{col}" TEXT')
        self.conn.execute('CREATE INDEX IF NOT EXISTS idx_app_url ON applications("Post_URL")')
        self.conn.execute('CREATE INDEX IF NOT EXISTS idx_skip_url ON skipped_posts("Post_URL")')
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------- duplicates
    def is_known_post(self, post_url: str) -> bool:
        """Cheap check used right after scraping, before any LLM call."""
        for table in ("applications", "skipped_posts"):
            row = self.conn.execute(f'SELECT 1 FROM {table} WHERE "Post_URL" = ? LIMIT 1', (post_url,)).fetchone()
            if row:
                return True
        return False

    def duplicate_reason(
        self,
        post_url: str,
        recruiter_email: str = "",
        role: str = "",
        company: str = "",
        recruiter_cooldown_days: int = 30,
        max_per_company_per_week: int = 1,
        today: date | None = None,
    ) -> str | None:
        """Return why this job should be skipped as a duplicate, or None."""
        today = today or date.today()
        email = (recruiter_email or "").lower()

        if post_url and self.is_known_post(post_url):
            return "Post already processed"

        if email and role:
            for table in ("applications", "skipped_posts"):
                row = self.conn.execute(
                    f'SELECT 1 FROM {table} WHERE lower("Recruiter_Email") = ? AND lower("Role") = ? LIMIT 1',
                    (email, role.lower()),
                ).fetchone()
                if row:
                    return "Same recruiter and role already seen"

        if email:
            since = (today - timedelta(days=recruiter_cooldown_days)).isoformat()
            row = self.conn.execute(
                'SELECT 1 FROM applications WHERE lower("Recruiter_Email") = ? AND "Date_Applied" >= ? LIMIT 1',
                (email, since),
            ).fetchone()
            if row:
                return f"Recruiter emailed in the last {recruiter_cooldown_days} days"

        if company:
            since = (today - timedelta(days=7)).isoformat()
            count = self.conn.execute(
                'SELECT COUNT(*) FROM applications WHERE lower("Company") = ? AND "Date_Applied" >= ?',
                (company.lower(), since),
            ).fetchone()[0]
            if count >= max_per_company_per_week:
                return "Company already got an application this week"
        return None

    # ----------------------------------------------------------------- writes
    def add_application(self, **fields) -> str:
        """Insert a new application row. Returns its Application_ID."""
        fields = {k: v for k, v in fields.items() if v is not None}
        _check_columns(fields, APPLICATION_COLUMNS)
        if fields.get("Status") and fields["Status"] not in STATUSES:
            raise ValueError(f"Unknown status {fields['Status']!r}")
        fields.setdefault("Application_ID", uuid.uuid4().hex[:10])
        fields.setdefault("Date_Applied", date.today().isoformat())
        _guard(fields)
        cols = ", ".join(f'"{c}"' for c in fields)
        marks = ", ".join("?" for _ in fields)
        self.conn.execute(f"INSERT INTO applications ({cols}) VALUES ({marks})", [str(v) for v in fields.values()])
        self.conn.commit()
        return fields["Application_ID"]

    def update_application(self, application_id: str, **fields) -> None:
        _check_columns(fields, APPLICATION_COLUMNS)
        if fields.get("Status") and fields["Status"] not in STATUSES:
            raise ValueError(f"Unknown status {fields['Status']!r}")
        _guard(fields)
        sets = ", ".join(f'"{c}" = ?' for c in fields)
        self.conn.execute(
            f'UPDATE applications SET {sets} WHERE "Application_ID" = ?',
            [str(v) for v in fields.values()] + [application_id],
        )
        self.conn.commit()

    def add_skipped(self, **fields) -> None:
        fields = {k: v for k, v in fields.items() if v is not None}
        _check_columns(fields, SKIPPED_COLUMNS)
        fields.setdefault("Date_Scraped", date.today().isoformat())
        _guard(fields)
        cols = ", ".join(f'"{c}"' for c in fields)
        marks = ", ".join("?" for _ in fields)
        self.conn.execute(f"INSERT INTO skipped_posts ({cols}) VALUES ({marks})", [str(v) for v in fields.values()])
        self.conn.commit()

    # ------------------------------------------------------------------ reads
    def applications(self, status: str | None = None) -> list[dict]:
        if status:
            rows = self.conn.execute('SELECT * FROM applications WHERE "Status" = ?', (status,)).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM applications").fetchall()
        return [dict(r) for r in rows]

    def followups_due(self, today: date | None = None, max_followups: int = 2) -> list[dict]:
        """Sent applications with no reply whose next follow-up date has come and that have follow-ups left."""
        today = (today or date.today()).isoformat()
        rows = self.conn.execute(
            'SELECT * FROM applications WHERE "Status" IN (?, ?) AND ifnull("Follow_Up_Due_Date", \'\') != \'\' '
            'AND "Follow_Up_Due_Date" <= ? AND CAST(ifnull(nullif("Follow_Ups_Sent", \'\'), 0) AS INTEGER) < ?',
            ("Applied", "Follow-Up Sent", today, max_followups),
        ).fetchall()
        return [dict(r) for r in rows]

    def awaiting_reply(self) -> list[dict]:
        """Applications sent by email that have not been answered yet."""
        rows = self.conn.execute(
            'SELECT * FROM applications WHERE "Status" IN (?, ?) AND ifnull("Gmail_Thread_ID", \'\') != \'\'',
            ("Applied", "Follow-Up Sent"),
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ Excel I/O
    def export_xlsx(self, xlsx_path: str | Path) -> Path:
        """Rebuild the Excel file from the database. Returns the path written.

        Keeps any Approve = Y marks you typed into the old file. If the file is
        open in Excel (locked), writes a timestamped copy next to it instead.
        """
        xlsx_path = Path(xlsx_path)
        self.import_approvals(xlsx_path)

        wb = Workbook()
        ws = wb.active
        ws.title = "Applications"
        _write_sheet(ws, APPLICATION_COLUMNS, self.conn.execute(
            'SELECT * FROM applications ORDER BY "Date_Applied" DESC').fetchall())
        ws2 = wb.create_sheet("Skipped_Posts")
        _write_sheet(ws2, SKIPPED_COLUMNS, self.conn.execute(
            'SELECT * FROM skipped_posts ORDER BY "Date_Scraped" DESC, id DESC').fetchall())

        xlsx_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = xlsx_path.with_name(xlsx_path.stem + ".tmp.xlsx")
        wb.save(tmp)
        try:
            os.replace(tmp, xlsx_path)
            return xlsx_path
        except PermissionError:
            fallback = xlsx_path.with_name(f"{xlsx_path.stem}_{datetime.now():%Y%m%d_%H%M%S}.xlsx")
            os.replace(tmp, fallback)
            return fallback

    def export_shared(self, xlsx_path: str | Path) -> Path | None:
        """Write the Applications sheet into Snesha's own workbook (OneDrive "Jobs Tracker.xlsx").

        Only the "Applications" sheet is rebuilt; her other sheets are kept. Approve = Y typed there is read
        back first, like the local tracker. Returns None if the file is open/locked (tried again next run).
        """
        xlsx_path = Path(xlsx_path)
        if not xlsx_path.exists():      # never create it: OneDrive may not have synced her file down yet
            return None
        self.import_approvals(xlsx_path)
        try:
            wb = load_workbook(xlsx_path)
        except PermissionError:
            return None
        if "Applications" in wb.sheetnames:
            idx = wb.sheetnames.index("Applications")
            wb.remove(wb["Applications"])
            ws = wb.create_sheet("Applications", idx)
        else:
            ws = wb.create_sheet("Applications", 0)
        for name in list(wb.sheetnames):         # drop an untouched default sheet
            sh = wb[name]
            if name != "Applications" and sh.max_row == 1 and sh.max_column == 1 and sh["A1"].value is None:
                wb.remove(sh)
        cols = ", ".join(f'"{c}"' for c in SHARED_COLUMNS)
        _write_sheet(ws, SHARED_COLUMNS, self.conn.execute(
            f'SELECT {cols} FROM applications ORDER BY "Date_Applied" DESC').fetchall())
        try:
            wb.save(xlsx_path)
        except PermissionError:
            return None
        return xlsx_path

    def import_approvals(self, xlsx_path: str | Path) -> int:
        """Copy Approve = Y and Approve_Follow_Up = Y marks from the Excel file into the database."""
        xlsx_path = Path(xlsx_path)
        if not xlsx_path.exists():
            return 0
        try:
            wb = load_workbook(xlsx_path, read_only=True)
        except PermissionError:
            return 0
        if "Applications" not in wb.sheetnames:
            return 0
        ws = wb["Applications"]
        rows = ws.iter_rows(values_only=True)
        header = next(rows, None)
        cols = [c for c in APPROVAL_COLUMNS if header and c in header]
        if not header or "Application_ID" not in header or not cols:
            wb.close()
            return 0
        id_i = header.index("Application_ID")
        count = 0
        for row in rows:
            app_id = row[id_i] if id_i < len(row) else None
            for col in cols:
                i = header.index(col)
                value = row[i] if i < len(row) else None
                if app_id and str(value or "").strip().upper() in ("Y", "YES"):
                    self.conn.execute(f'UPDATE applications SET "{col}" = ? WHERE "Application_ID" = ?', ("Y", str(app_id)))
                    count += 1
        self.conn.commit()
        wb.close()
        return count


def _write_sheet(ws, columns: list[str], rows) -> None:
    ws.append(columns)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for row in rows:
        ws.append([row[c] if c in row.keys() else None for c in columns])
    for i, col in enumerate(columns, start=1):
        ws.column_dimensions[get_column_letter(i)].width = max(12, min(45, len(col) + 4))
    ws.freeze_panes = "A2"


def _check_columns(fields: dict, allowed: list[str]) -> None:
    unknown = set(fields) - set(allowed)
    if unknown:
        raise ValueError(f"Unknown tracker columns: {sorted(unknown)}")


def _guard(fields: dict) -> None:
    for key, value in fields.items():
        assert_no_discovery_leak(str(value), where=f"tracker column {key}")
