"""Regression coverage for session identifiers and public-domain cache."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import links, sessions


@pytest.mark.parametrize("sid", [None, "", 42, [], {}, "ä" * 32, "x" * 31, "x" * 33, "!" * 32])
def test_invalid_session_identifier_is_not_migrated(sid):
    request = SimpleNamespace(session={"uid": 1, "sid": sid})
    db = Mock()
    assert sessions.validate(request, db, SimpleNamespace(id=1)) is False
    assert sessions.current_hash(request) is None
    sessions.end(request, db)
    assert not db.mock_calls


def test_legacy_cookie_without_sid_is_migrated(monkeypatch):
    request = SimpleNamespace(session={"uid": 1})
    establish = Mock()
    monkeypatch.setattr(sessions, "establish", establish)
    db, user = Mock(), SimpleNamespace(id=1)
    assert sessions.validate(request, db, user)
    establish.assert_called_once_with(request, db, user, method="bestehend")


def test_generated_session_token_valid():
    import secrets
    sid = secrets.token_urlsafe(24)
    assert sessions._valid_sid(sid)
    assert sessions.current_hash(SimpleNamespace(session={"sid": sid})) == sessions._hash(sid)


def test_domain_cache_refresh_at_startup_and_invalidation(monkeypatch):
    clock = [0.1]
    monkeypatch.setattr(links, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(links, "_cache", {"at": None, "cfg": {}})
    get_settings = Mock(side_effect=[
        {"domain_forms": "first.example.org"},
        {"domain_forms": "second.example.org"},
        {"domain_forms": "third.example.org"},
    ])
    monkeypatch.setattr(links, "get_settings", get_settings)
    assert links.base("forms").endswith("first.example.org")
    clock[0] = 4.9
    assert links.base("forms").endswith("first.example.org")
    assert get_settings.call_count == 1
    links.invalidate()
    assert links.base("forms").endswith("second.example.org")
    clock[0] = 10.0
    assert links.base("forms").endswith("third.example.org")
    assert get_settings.call_count == 3
