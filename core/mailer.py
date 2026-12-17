"""Phase 4: send an application email through Gmail with the resume and cover letter attached.

Uses the OAuth token in sessions/gmail_token/token.json (scopes gmail.send + gmail.readonly), created once by
signing in with the candidate's Gmail. The token refreshes itself; nothing here prints it.

This module only sends what it is given. Deciding WHAT may be sent lives in main.py `send-approved`:
only drafts Snesha marked Approve = Y in tracker/applications.xlsx, within the daily limit.
"""
from __future__ import annotations

import base64
import mimetypes
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

from core.identity import assert_no_discovery_leak

SCOPES = ["https://www.googleapis.com/auth/gmail.send", "https://www.googleapis.com/auth/gmail.readonly"]


class GmailNotReady(Exception):
    pass


def _credentials(token_dir: Path):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    token = Path(token_dir) / "token.json"
    if not token.exists():
        raise GmailNotReady(f"No Gmail sign-in yet ({token} missing). Run: python main.py --mode gmail-login")
    creds = Credentials.from_authorized_user_file(str(token), SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            token.write_text(creds.to_json(), encoding="utf-8")
        else:
            raise GmailNotReady("Gmail sign-in expired. Run: python main.py --mode gmail-login")
    return creds


def gmail_login(token_dir: Path) -> str:
    """One-time browser sign-in. Returns the signed-in address."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    token_dir = Path(token_dir)
    secrets = token_dir / "credentials.json"
    if not secrets.exists():
        raise GmailNotReady(f"{secrets} missing: download the Desktop OAuth client from Google Cloud first")
    creds = InstalledAppFlow.from_client_secrets_file(str(secrets), SCOPES).run_local_server(port=0)
    (token_dir / "token.json").write_text(creds.to_json(), encoding="utf-8")
    return GmailMailer(token_dir).address()


def build_message(sender_name: str, sender: str, to: str, subject: str, body: str,
                  attachments: list[Path]) -> EmailMessage:
    for label, text in (("subject", subject), ("body", body), ("to", to)):
        assert_no_discovery_leak(text, where=f"email {label}")
    msg = EmailMessage()
    msg["From"] = formataddr((sender_name, sender))
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    for path in attachments:
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"attachment missing: {path}")
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        maintype, subtype = ctype.split("/", 1)
        msg.add_attachment(path.read_bytes(), maintype=maintype, subtype=subtype, filename=path.name)
    return msg


class GmailMailer:
    def __init__(self, token_dir: Path):
        from googleapiclient.discovery import build

        self.service = build("gmail", "v1", credentials=_credentials(Path(token_dir)), cache_discovery=False)

    def address(self) -> str:
        """Read-only check that the sign-in works."""
        return self.service.users().getProfile(userId="me").execute()["emailAddress"]

    def send(self, msg: EmailMessage, thread_id: str | None = None) -> tuple[str, str]:
        """Send one message (into an existing Gmail thread if thread_id is given). Returns (message_id, thread_id)."""
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        body = {"raw": raw}
        if thread_id:
            body["threadId"] = thread_id
        sent = self.service.users().messages().send(userId="me", body=body).execute()
        return sent["id"], sent.get("threadId", "")

    def thread_messages(self, thread_id: str) -> list[dict]:
        """Read-only: the headers of every message in a thread, oldest first.

        Each item: {"id", "from", "to", "subject", "date", "message_id", "auto_submitted", "labels"}.
        """
        names = ["From", "To", "Subject", "Date", "Message-ID", "Auto-Submitted"]
        t = self.service.users().threads().get(userId="me", id=thread_id, format="metadata",
                                               metadataHeaders=names).execute()
        out = []
        for m in t.get("messages", []):
            h = {x["name"].lower(): x["value"] for x in m.get("payload", {}).get("headers", [])}
            out.append({"id": m["id"], "from": h.get("from", ""), "to": h.get("to", ""), "subject": h.get("subject", ""),
                        "date": h.get("date", ""), "message_id": h.get("message-id", ""),
                        "auto_submitted": h.get("auto-submitted", ""), "labels": m.get("labelIds", [])})
        return out


def reply_headers(msg: EmailMessage, original_message_id: str, original_subject: str) -> EmailMessage:
    """Make msg a reply in the same conversation: Re: subject plus In-Reply-To / References."""
    subject = original_subject if original_subject.lower().startswith("re:") else f"Re: {original_subject}"
    del msg["Subject"]
    msg["Subject"] = subject
    if original_message_id:
        msg["In-Reply-To"] = original_message_id
        msg["References"] = original_message_id
    return msg
