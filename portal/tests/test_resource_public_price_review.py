import json
import re

import pytest
from sqlalchemy import create_engine, select, text

from app import db as database, res_admin, res_wait, resources as rs
from app.db import Resource, ResourceBooking, ResourceWait, SessionLocal
from conftest import client, csrf_of, login
from test_resources import ADMIN, confirm_link, day, make_resource, mails, module_on, public_book, slug_of  # noqa: F401


def test_paused_resource_stays_public_but_hides_unreliable_prices():
    rid = make_resource("Preisprüfung Beispielsäle", units="day", mode="instant", lat=50.1, lon=8.1,
                        price_day=777700, deposit_cents=222200, online_price_review=True, waitlist=True)
    slug = slug_of(rid)
    with client() as c:
        page = c.get(f"/r/{slug}")
        assert page.status_code == 200
        assert 'id="rs-price-review"' in page.text and "Preis auf Anfrage" in page.text
        for wrong in ("kostenlos", "7.777,00", "2.222,00", "Sofort gebucht", 'id="res-form"'):
            assert wrong not in page.text
        for view in ("tabelle", "karten"):
            catalog = c.get("/r", params={"q": "Preisprüfung Beispielsäle", "ansicht": view})
            assert catalog.status_code == 200 and slug in catalog.text and "Preis auf Anfrage" in catalog.text
            assert "7.777,00" not in catalog.text and "kostenlos" not in catalog.text
            assert re.search(r'"price"\s*:\s*"Preis auf Anfrage"', catalog.text)


def test_online_pause_rejects_direct_quotes_and_all_new_requests():
    rid = make_resource("Preisprüfung Direktzugang", units="day", mode="instant", online_price_review=True, waitlist=True)
    slug = slug_of(rid)
    with client() as c:
        details = c.get(f"/r/{slug}")
        data = {"csrf": csrf_of(details.text), "mode": "day", "date_from": day(12).isoformat(),
                "name": "Erika Muster", "title": "Veranstaltung", "email": "pause@example.org"}
        for path in ("quote", "quote?staff=1"):
            result = c.post(f"/r/{slug}/{path}", data=data)
            assert result.status_code == 409
            result = result.json()
            assert result["pricing_paused"] and not result["ok"] and not result["waitlist"]
            assert not ({"total", "lines", "amount_cents"} & result.keys())
        for action in ("book", "add", "wait"):
            result = c.post(f"/r/{slug}/book", data={**data, "action": action}, follow_redirects=False)
            assert result.status_code == 409 and "Online-Anfragen pausiert" in result.text
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == rid)) is None
        assert db.scalar(select(ResourceWait).where(ResourceWait.resource_id == rid)) is None


@pytest.mark.parametrize("action", ["book", "add", "wait"])
def test_pause_committed_during_quote_blocks_new_rows(monkeypatch, action):
    rid = make_resource(f"Späte Preisprüfung {action}", units="day", mode="instant", waitlist=True)
    slug = slug_of(rid)
    day_str = day(10).isoformat()
    data = {"mode": "day", "date_from": day_str, "date_to": day_str, "action": action,
            "email": f"spate-preisprufung-{action}@example.org"}
    original = rs.quote
    if action == "wait":
        with SessionLocal() as db:
            res = db.get(Resource, rid)
            q = original(db, res, rs.FormData(mode="day", date_from=day_str, date_to=day_str), staff=True)
            rs.create(db, res, q, {"name": "Erste", "title": "Reserviert"}, {}, internal=True)
            db.commit()

    def commit_pause_after_old_quote(db, res, values, *args, **kwargs):
        q = original(db, res, values, *args, **kwargs)
        assert not res.online_price_review
        assert bool(q["busy"]) == (action == "wait")
        with SessionLocal() as admin:
            admin.get(Resource, rid).online_price_review = True
            admin.commit()
        return q

    monkeypatch.setattr(rs, "quote", commit_pause_after_old_quote)
    with client() as c:
        response = public_book(c, slug, data)
        assert response.status_code == 409 and "Online-Anfragen pausiert" in response.text
        assert 'id="res-form"' not in response.text
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.email == data["email"])) is None
        assert db.scalar(select(ResourceWait).where(ResourceWait.email == data["email"])) is None
    assert not mails(data["email"])


def test_preserves_real_zero_price_and_existing_booking_after_pause():
    rid = make_resource("Kostenlos mit Altbuchung", units="day", mode="instant")
    slug = slug_of(rid)
    with client() as c:
        email = "kostenlos-alt@example.org"
        assert "kostenlos" in c.get(f"/r/{slug}").text
        response = public_book(c, slug, {"mode": "day", "date_from": day(10).isoformat(), "email": email})
        assert response.status_code == 303
        booking_url = response.headers["location"]
        verify_url = confirm_link(email)
        with SessionLocal() as db:
            res = db.get(Resource, rid)
            assert not res.online_price_review
            res.online_price_review = True
            db.commit()
        c.get(verify_url)
        assert c.get(booking_url).status_code == 200
    with SessionLocal() as db:
        saved = db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == rid))
        assert saved.status == "confirmed" and saved.payment is None


def test_waitlist_offer_not_sent_while_paused():
    rid = make_resource("Pause Warteliste", units="day", waitlist=True)
    slug = slug_of(rid)
    day_str = day(10).isoformat()
    email = "pause-warteliste@example.org"
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        q = rs.quote(db, res, rs.FormData(mode="day", date_from=day_str, date_to=day_str), staff=True)
        booking = rs.create(db, res, q, {"name": "Erste", "title": "Reserviert"}, {}, internal=True)
        booking_id = booking.id
        db.commit()
    with client() as c:
        response = public_book(c, slug, {"mode": "day", "date_from": day_str, "date_to": day_str,
                                        "email": email, "action": "wait"})
        assert response.status_code == 303 and "/r/w/" in response.headers["location"]
        verify = re.search(r"/r/w/[^\s]+/confirm/[^\s]+", mails(email, "res_wait_confirm")[-1].body).group()
        assert c.get(verify).status_code == 303
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        w = db.scalar(select(ResourceWait).where(ResourceWait.email == email))
        assert w.status == "waiting"
        assert not res.online_price_review
        with SessionLocal() as admin:
            admin.get(Resource, rid).online_price_review = True
            admin.commit()
        assert not res.online_price_review  # previous ORM state is deliberately stale
        booking = db.get(ResourceBooking, booking_id)
        booking.status = "cancelled"
        assert res_wait.offer_next(db, res, w.starts_at, w.ends_at) == 0
        assert w.status == "waiting"
        db.refresh(res)
        assert res.online_price_review
        res.online_price_review = False
        assert res_wait.offer_next(db, res, w.starts_at, w.ends_at) == 1
        assert w.status == "offered"
        wtoken = w.token
        res.online_price_review = True
        db.commit()
    with client() as c:
        offer = c.get(f"/r/w/{wtoken}")
        assert offer.status_code == 200 and "Online-Anfragen pausiert" in offer.text
        assert all(text not in offer.text for text in ('id="res-form"', "Für Sie reserviert", "kostenlos", email))



def test_upgrade_defaults_existing_resources_to_no_pause(tmp_path, monkeypatch):
    legacy = create_engine(f"sqlite:///{tmp_path / 'old.sqlite'}")
    try:
        database.Base.metadata.create_all(legacy)
        with legacy.begin() as conn:
            conn.execute(Resource.__table__.insert().values(name="Bestehende Ressource", slug="bestandsraum"))
            conn.execute(text("ALTER TABLE resources DROP COLUMN online_price_review"))
        monkeypatch.setattr(database, "engine", legacy)
        database._migrate()
        database._migrate()
        with legacy.connect() as conn:
            assert conn.execute(text("SELECT online_price_review FROM resources")).scalar_one() == 0
    finally:
        legacy.dispose()


def test_editor_pause_is_explicit_and_survives_older_form_submission():
    rid = make_resource("Preisprüfung Verwaltung", units="day")
    with login(*ADMIN) as c:
        url = f"/resources/{rid}/edit"
        page = c.get(url)
        assert "Öffentliche Preise und Buchungsanfragen" in page.text
        data = {"csrf": csrf_of(page.text), "name": "Preisprüfung Verwaltung", "units": "day",
                "active": "1", "public": "1"}
        for selection, expected in (("1", True), (None, True), ("0", False)):
            response = c.post(url, data=data | ({} if selection is None else {"online_price_review": selection}),
                              follow_redirects=False)
            assert response.status_code == 303
            with SessionLocal() as db:
                res = db.get(Resource, rid)
                assert res.online_price_review is expected
                assert json.loads(res_admin.export(res))["resource"]["online_price_review"] is expected
