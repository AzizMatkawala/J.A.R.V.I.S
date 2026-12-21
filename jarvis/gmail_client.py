"""Gmail OAuth 2.0 client for reading, searching, and drafting emails."""

from __future__ import annotations

import base64
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
]


class GmailNotConfiguredError(RuntimeError):
    """Raised when Gmail OAuth credentials or tokens are missing."""


class GmailClient:
    """Thin wrapper around the Gmail REST API using local OAuth credentials."""

    def __init__(self, credentials_file: Path, token_file: Path) -> None:
        self.credentials_file = credentials_file
        self.token_file = token_file

    def is_connected(self) -> bool:
        """Return True if a cached or refreshable token exists."""
        if not self.token_file.exists():
            return False
        try:
            creds = Credentials.from_authorized_user_file(str(self.token_file), SCOPES)
            return bool(creds and (creds.valid or creds.refresh_token))
        except Exception:
            return False

    def status_summary(self) -> str:
        if self.is_connected():
            return "Gmail: Connected"
        if self.credentials_file.exists():
            return "Gmail: Ready to sign in"
        return "Gmail: Missing credentials.json"

    def authorize_interactive(self) -> str:
        """Run browser-based OAuth flow and save token.json."""
        if not self.credentials_file.exists():
            raise GmailNotConfiguredError(
                f"Place your Google OAuth Desktop credentials.json at {self.credentials_file} first."
            )
        flow = InstalledAppFlow.from_client_secrets_file(
            str(self.credentials_file), SCOPES
        )
        creds = flow.run_local_server(port=0)
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(creds.to_json(), encoding="utf-8")
        return "Gmail account connected successfully."

    def _load_credentials(self) -> Credentials:
        if not self.token_file.exists():
            if not self.credentials_file.exists():
                raise GmailNotConfiguredError(
                    f"Gmail is not configured yet. Put your Google OAuth credentials.json in {self.credentials_file} and click Connect Gmail."
                )
            raise GmailNotConfiguredError(
                "Gmail is not signed in yet. Click 'Connect Gmail...' in the menu bar or run `jarvis --auth-gmail`."
            )

        creds = Credentials.from_authorized_user_file(str(self.token_file), SCOPES)
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            self.token_file.write_text(creds.to_json(), encoding="utf-8")
        if not creds.valid:
            raise GmailNotConfiguredError(
                "Gmail token is no longer valid. Please reconnect via 'Connect Gmail...'."
            )
        return creds

    def _service(self) -> Any:
        creds = self._load_credentials()
        return build("gmail", "v1", credentials=creds, cache_discovery=False)

    def list_latest_emails(
        self,
        max_results: int = 5,
        unread_only: bool = False,
        query: str = "",
    ) -> list[dict[str, str]]:
        """Return recent inbox emails with sender, subject, date, and snippet."""
        max_results = max(1, min(int(max_results), 15))
        q_parts = []
        if unread_only:
            q_parts.append("is:unread")
        if query:
            q_parts.append(query)
        q = " ".join(q_parts).strip()

        service = self._service()
        list_kwargs: dict[str, Any] = {
            "userId": "me",
            "maxResults": max_results,
            "labelIds": ["INBOX"],
        }
        if q:
            list_kwargs["q"] = q

        resp = service.users().messages().list(**list_kwargs).execute()
        messages = resp.get("messages", [])
        results: list[dict[str, str]] = []
        for item in messages:
            msg = (
                service.users()
                .messages()
                .get(
                    userId="me",
                    id=item["id"],
                    format="metadata",
                    metadataHeaders=["From", "Subject", "Date"],
                )
                .execute()
            )
            headers = {
                h["name"].lower(): h["value"]
                for h in msg.get("payload", {}).get("headers", [])
            }
            results.append(
                {
                    "id": item["id"],
                    "from": headers.get("from", "Unknown sender"),
                    "subject": headers.get("subject", "(No subject)"),
                    "date": headers.get("date", ""),
                    "unread": "UNREAD" in msg.get("labelIds", []),
                    "snippet": msg.get("snippet", ""),
                }
            )
        return results

    def read_email(self, message_id: str) -> dict[str, str]:
        """Read the full plain-text body and metadata of a specific email."""
        service = self._service()
        msg = (
            service.users()
            .messages()
            .get(userId="me", id=message_id, format="full")
            .execute()
        )
        payload = msg.get("payload", {})
        headers = {
            h["name"].lower(): h["value"] for h in payload.get("headers", [])
        }
        body = _extract_text_body(payload) or msg.get("snippet", "")
        return {
            "id": message_id,
            "from": headers.get("from", "Unknown sender"),
            "to": headers.get("to", ""),
            "subject": headers.get("subject", "(No subject)"),
            "date": headers.get("date", ""),
            "body": body[:4000],
        }

    def create_draft(self, to: str, subject: str, body: str) -> dict[str, str]:
        """Create a Gmail draft (safer than sending autonomously)."""
        service = self._service()
        email_msg = EmailMessage()
        email_msg["To"] = to
        email_msg["Subject"] = subject
        email_msg.set_content(body)
        encoded = base64.urlsafe_b64encode(email_msg.as_bytes()).decode("ascii")
        created = (
            service.users()
            .drafts()
            .create(userId="me", body={"message": {"raw": encoded}})
            .execute()
        )
        return {
            "status": "draft_created",
            "draft_id": created.get("id", ""),
            "to": to,
            "subject": subject,
        }


def _extract_text_body(payload: dict[str, Any]) -> str:
    """Walk MIME parts recursively to find the best plain-text body."""
    mime = payload.get("mimeType", "")
    body_data = payload.get("body", {}).get("data")
    if mime == "text/plain" and body_data:
        return base64.urlsafe_b64decode(body_data).decode("utf-8", errors="replace")

    for part in payload.get("parts") or []:
        text = _extract_text_body(part)
        if text:
            return text

    if body_data and mime.startswith("text/"):
        return base64.urlsafe_b64decode(body_data).decode("utf-8", errors="replace")
    return ""
