"""Posts that ask people to apply on a company website: listed in an Excel sheet, newest first, to apply by hand."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from core.models import RawPost
from pipeline.discover import apply_links
from core.utils import age_hours

COLUMNS = ["Posted (approx)", "Found On", "Posted By", "Apply Link(s)", "Post URL", "Post Text (start)", "Applied? (Y/N)"]


def update_portal_sheet(path: Path, posts: list[RawPost], now: datetime | None = None) -> int:
    """Add new posts to the sheet (deduped by post URL), keep it sorted newest first. Returns rows added."""
    from openpyxl import Workbook, load_workbook
    from openpyxl.styles import Font

    now = now or datetime.now()
    rows: dict[str, list] = {}
    if path.exists():
        ws = load_workbook(path).active
        for r in ws.iter_rows(min_row=2, values_only=True):
            if r and r[4]:
                rows[r[4]] = list(r) + [""] * (len(COLUMNS) - len(r))
    added = 0
    for p in posts:
        if p.post_url in rows:
            continue
        hrs = age_hours(p.published_date)
        posted = (now - timedelta(hours=hrs)).strftime("%Y-%m-%d %H:%M") if hrs is not None else now.strftime("%Y-%m-%d") + " (unknown)"
        rows[p.post_url] = [posted, now.strftime("%Y-%m-%d %H:%M"), p.author_name, "\n".join(apply_links(p.post_text)),
                            p.post_url, p.post_text[:300].replace("\n", " "), ""]
        added += 1

    wb = Workbook()
    ws = wb.active
    ws.title = "Apply on company site"
    ws.append(COLUMNS)
    for c in ws[1]:
        c.font = Font(bold=True)
    for r in sorted(rows.values(), key=lambda r: str(r[0]), reverse=True):
        ws.append(r)
    for col, width in zip("ABCDEFG", (18, 17, 24, 50, 60, 80, 14)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A2"
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return added
