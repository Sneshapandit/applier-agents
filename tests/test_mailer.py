import pytest
from core.mailer import build_message



def test_message_has_attachments(tmp_path):
    pdf = tmp_path / "Resume.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    msg = build_message("Jane Doe", "jane@example.com", "hr@example.com", "Application", "Hello", [pdf])
    assert msg["To"] == "hr@example.com" and "Jane Doe" in msg["From"]
    assert [p.get_filename() for p in msg.iter_attachments()] == ["Resume.pdf"]


def test_missing_attachment_refused(tmp_path):
    with pytest.raises(FileNotFoundError):
        build_message("Jane", "j@example.com", "hr@example.com", "S", "B", [tmp_path / "nope.pdf"])
