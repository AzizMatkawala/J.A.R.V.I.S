"""Tests for GmailClient MIME extraction and error handling."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from jarvis.gmail_client import GmailClient, GmailNotConfiguredError, _extract_text_body


def test_missing_credentials_raises_clear_error(tmp_path: Path) -> None:
    client = GmailClient(tmp_path / "credentials.json", tmp_path / "token.json")
    assert not client.is_connected()
    assert "Missing credentials.json" in client.status_summary()
    with pytest.raises(GmailNotConfiguredError):
        client.list_latest_emails()


def test_extract_nested_plain_text_body() -> None:
    encoded = base64.urlsafe_b64encode(b"Hello sir, systems nominal.").decode("ascii")
    payload = {
        "mimeType": "multipart/alternative",
        "parts": [
            {"mimeType": "text/html", "body": {"data": ""}},
            {"mimeType": "text/plain", "body": {"data": encoded}},
        ],
    }
    assert _extract_text_body(payload) == "Hello sir, systems nominal."
