"""Regression coverage for notification queue and background worker."""
import asyncio
import smtplib
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import notify, worker

CFG = {"smtp_host": "smtp.example.org", "mail_from": "portal@example.org"}


@pytest.mark.parametrize("value", ["0", "-1", "65536", "bad", None])
def test_invalid_mail_port_uses_default(value):
    assert notify._port(value, 587) == 587


def test_smtp_login_failure_closes_connection(monkeypatch):
    server = Mock()
    server.login.side_effect = smtplib.SMTPAuthenticationError(535, b"failed")
    monkeypatch.setattr(notify.smtplib, "SMTP", Mock(return_value=server))
    with pytest.raises(notify.MailError):
        notify._smtp_connect({**CFG, "smtp_security": "plain", "smtp_user": "user"})
    server.close.assert_called_once()


def test_imap_login_failure_closes_connection(monkeypatch):
    conn = Mock()
    conn.login.side_effect = notify.imaplib.IMAP4.error("failed")
    monkeypatch.setattr(notify.imaplib, "IMAP4_SSL", Mock(return_value=conn))
    with pytest.raises(notify.MailError):
        notify._imap_connect({"imap_host": "imap.example.org"})
    conn.shutdown.assert_called_once()


@pytest.mark.parametrize("payload", ["{", "{}", "[1]", '"text"'])
def test_bad_attachment_does_not_block_next_message(monkeypatch, payload):
    def item(identifier, data, kind="plain"):
        return SimpleNamespace(id=identifier, kind=kind, attachments_json=data,
            attempts=0, status="pending", error=None, to_addr="user@example.org",
            subject="Test", body="Text", reply_to=None)
    bad = item(1, payload, "krank")
    good = item(2, None)
    db = Mock()
    db.scalars.return_value.all.return_value = [bad, good]
    monkeypatch.setattr(notify, "SessionLocal", lambda: nullcontext(db))
    monkeypatch.setattr(notify, "get_settings", lambda db: CFG)
    deliver = Mock()
    monkeypatch.setattr(notify, "deliver", deliver)
    assert notify.process_queue() == 1
    assert bad.status == "failed" and bad.attempts == 1
    assert bad.attachments_json is None and bad.body != "Text"
    assert good.status == "sent"
    deliver.assert_called_once()


def test_bad_mail_header_is_permanent(monkeypatch):
    monkeypatch.setattr(notify, "_sender", lambda cfg: cfg["mail_from"])
    smtp = Mock()
    monkeypatch.setattr(notify, "_smtp_connect", smtp)
    with pytest.raises(notify.InvalidMail):
        notify.deliver(CFG, "user@example.org", "Test\nBroken", "Text")
    smtp.assert_not_called()


def test_worker_prunes_finished_poll_entries(monkeypatch):
    db = Mock()
    db.scalars.return_value.all.side_effect = [[], [], [2]]
    monkeypatch.setattr(worker, "SessionLocal", lambda: nullcontext(db))
    monkeypatch.setattr(worker, "_last_poll", {1: 1.0, 2: 100.0})
    monkeypatch.setattr(worker, "time", SimpleNamespace(monotonic=lambda: 100.0))
    asyncio.run(worker.pipeline_tick())
    assert worker._last_poll == {2: 100.0}


def test_missing_meeting_owner_falls_back_to_global_key(monkeypatch):
    monkeypatch.setattr(worker, "get_settings", lambda db: {
        "sm_api_key_enc": "global", "sm_project_slug": "default",
        "sm_api_url": "https://example.org", "allow_user_keys": "1",
    })
    monkeypatch.setattr(worker, "decrypt", lambda value: value)
    assert worker.resolve_credentials(Mock(), SimpleNamespace(owner=None)) == (
        "https://example.org", "global", "default")
