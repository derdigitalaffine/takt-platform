"""Update-Hinweis: Versionsvergleich, Abruf, Anzeige nur für Admins."""

import httpx

from app import updates

from conftest import login, settings


class _Resp:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        return None


def test_version_compare_and_hint(monkeypatch):
    assert updates.parse("2026.10.1") > updates.parse("2026.10.0") > updates.parse("2026.9.9")
    settings(update_check="1", update_checked_at="", update_latest="")
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Resp("9999.1.0\n"))
    assert updates.check(force=True) == "9999.1.0"
    admin = login("admin@example.org", "admin-passwort-123")
    assert "9999.1.0" in admin.get("/").text
    assert "9999.1.0" in admin.get("/about").text
    settings(update_check="0")
    assert "9999.1.0" not in admin.get("/").text
    assert updates.check(force=True) is None
    settings(update_check="1", update_latest="")


def test_bad_answer_ignored(monkeypatch):
    settings(update_check="1", update_latest="")
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Resp("<html>nope</html>"))
    assert updates.check(force=True) is None


def test_version_parser_rejects_invalid_and_oversized_values():
    for value in ("2026.1\nextra", "２０２６.１", "1." + "2" * 100, "2026.1\n", "1.2.3.4.5"):
        assert updates.parse(value) == (0,)


def test_update_rejects_trailing_data_instead_of_truncating(monkeypatch):
    settings(update_check="1", update_latest="")
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Resp("1." + "2" * 28 + "garbage"))
    assert updates.check(force=True) is None


def test_update_recovers_from_future_and_aware_timestamps(monkeypatch):
    monkeypatch.setattr(httpx, "get", lambda *a, **k: _Resp("9999.1.0"))
    try:
        for timestamp in ("2999-01-01T00:00:00", "2026-01-01T00:00:00+00:00"):
            settings(update_check="1", update_checked_at=timestamp, update_latest="")
            assert updates.check() == "9999.1.0"
    finally:
        settings(update_check="1", update_checked_at="", update_latest="")


def test_update_disabling_during_request_is_respected(monkeypatch):
    settings(update_check="1", update_latest="")
    def response(*args, **kwargs):
        settings(update_check="0")
        return _Resp("9999.1.0")
    monkeypatch.setattr(httpx, "get", response)
    try:
        assert updates.check(force=True) is None
    finally:
        settings(update_check="1", update_checked_at="", update_latest="")
