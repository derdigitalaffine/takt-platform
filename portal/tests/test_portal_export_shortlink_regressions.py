"""Regression tests for bounded shortlink statistics and export safety."""

from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from app import csvsafe, ics, shortlinks as sl
from app.db import ShortLink, ShortVisit, utcnow
from app.routes_shortlinks import _apply


@pytest.mark.parametrize("value", [
    "https://[broken", "https://:443/path", "https://example.org:abc",
    "https://example.org:99999", "https://example.org/a\\b",
    "https://example.org/a\x00b", "https://example.org/a\nb",
    "https://example.org/" + "x" * 4000,
])
def test_shortlink_invalid_url(value):
    assert sl.clean_url(value) is None


@pytest.mark.parametrize("value,expected", [
    ("example.org/path", "https://example.org/path"),
    ("https://example.org:443/a?x=1#b", "https://example.org:443/a?x=1#b"),
    ("http://[::1]:8080/a", "http://[::1]:8080/a"),
])
def test_shortlink_valid_url(value, expected):
    assert sl.clean_url(value) == expected


@pytest.mark.parametrize("value", ["²", "9" * 100, "-1", str(2**63), "1.5"])
def test_shortlink_invalid_visit_limit(db, value):
    link = ShortLink(code="existing", target_url="https://example.org")
    assert _apply(link, db, {"target_url": link.target_url, "max_visits": value})


def test_shortlink_statistics_and_malformed_referer(db):
    link = ShortLink(code=uuid4().hex, target_url="https://example.org")
    db.add(link)
    db.flush()
    sl.record_visit(db, link, "Mozilla/5.0 Firefox/120", "https://[broken")
    sl.record_visit(db, link, "curl/8", "https://example.org/a")
    db.add_all([
        ShortVisit(link_id=link.id, at=utcnow(), browser="Firefox", device="Desktop", referer_host="example.org")
        for _ in range(1100)
    ])
    db.add(ShortVisit(link_id=link.id, at=utcnow() - timedelta(days=40), browser="Old"))
    db.flush()
    stats = sl.stats(db, link, 30)
    assert stats["total"] == 1101
    assert sum(stats["counts"]) == 1101
    assert stats["browsers"] == [("Firefox", 1101)]
    assert dict(stats["referers"]) == {"example.org": 1100, "–": 1}
    assert sl.stats(db, link, 30, include_bots=True)["total"] == 1102


@pytest.mark.parametrize("value", [" =1+1", "\n=1", "\t@SUM(A1)", "  +1+2", "＝1+1"])
def test_csv_formula_after_whitespace(value):
    assert csvsafe.cell(value) == "'" + value


@pytest.mark.parametrize("value", ["-12,50", "+3", " normal text", 12])
def test_csv_keeps_safe_values(value):
    assert csvsafe.cell(value) == value


def test_ics_single_line_fields():
    payload = ics.build(
        method="REQUEST", uid="test\r\nX-INJECTED:1", sequence=0,
        start=datetime(2026, 12, 7, 10), minutes=30,
        title="Titel\r\nzweite Zeile", description="Text", location="Ort",
        url="https://example.org\r\nX-INJECTED:2",
        organizer=("Name\rX-INJECTED:3", "org@example.org\r\nX-INJECTED:4"),
        attendees=[("Gast\nX-INJECTED:5", "guest@example.org\rX-INJECTED:6")],
    )
    unfolded = payload.replace("\r\n ", "")
    assert not any(line.startswith("X-INJECTED:") for line in unfolded.splitlines())
    assert "SUMMARY:Titel\\nzweite Zeile" in unfolded
    assert 'CN="Name X-INJECTED:3"' in unfolded
    assert "\r" not in unfolded.replace("\r\n", "")
