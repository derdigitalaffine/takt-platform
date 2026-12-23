import json
import re

import pytest
from sqlalchemy import create_engine, select, text

from app import db as database, res_admin, res_clubs, res_wait, resources as rs
from app.db import Resource, ResourceBooking, ResourceClub, ResourceWait, SessionLocal
from conftest import client, csrf_of, login
from test_resources import ADMIN, confirm_link, day, make_resource, mails, module_on, public_book, slug_of  # noqa: F401


def _price_review_admin(rid, original, desired, revision, price):
    admin = login(*ADMIN)
    url = f"/resources/{rid}/edit"
    csrf = csrf_of(admin.get(url).text)
    response = admin.post(url, data={"csrf": csrf, "active": "1", "public": "1", "mode": "instant", "units": "day",
                                     "price_day": price, "online_price_review_original": original,
                                     "online_price_review": desired, "online_price_review_revision": revision})
    assert response.status_code == 303
    with SessionLocal() as db:
        current = db.get(Resource, rid)
        assert current.online_price_review is (desired == "1")
        assert current.online_price_review_revision == int(revision) + 1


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
            conn.execute(text("ALTER TABLE resources DROP COLUMN online_price_review_revision"))
            conn.execute(text("ALTER TABLE resource_bookings DROP COLUMN cart_price_review_revision"))
        monkeypatch.setattr(database, "engine", legacy)
        database._migrate()
        database._migrate()
        with legacy.connect() as conn:
            assert conn.execute(text("SELECT online_price_review, online_price_review_revision FROM resources")).one() == (0, 0)
            assert "cart_price_review_revision" in {r.name for r in conn.execute(text("PRAGMA table_info(resource_bookings)"))}
    finally:
        legacy.dispose()


@pytest.mark.parametrize("final_path", ["cart", "other-resource", "club-cart", "club-other-resource"])
def test_paused_cart_position_blocks_finish_but_can_be_removed(monkeypatch, final_path):
    pending_id = make_resource(f"Haus zum Merken {final_path}", units="day", mode="instant", price_day=777700)
    other_id = make_resource(f"Zweites Haus {final_path}", units="day", mode="instant", price_day=1500)
    email = f"cart-{final_path}@example.org"
    if final_path.startswith("club-"):
        with SessionLocal.begin() as db:
            club = ResourceClub(name="Verein Prüfung", email=email, active=True)
            db.add(club)
            db.flush()
            cid = club.id
        monkeypatch.setattr(res_clubs, "current", lambda _, db: db.get(ResourceClub, cid))
    date_str = day(10).isoformat()
    selection = {"mode": "day", "date_from": date_str, "date_to": date_str, "email": email}
    with client() as c:
        response = public_book(c, slug_of(pending_id), selection | {"action": "add"})
        assert response.status_code == 303 and "merkliste" in response.headers["location"]
        before = c.get("/r/merkliste")
        csrf = csrf_of(before.text)
        assert "Alles abschicken" in before.text
        with SessionLocal.begin() as db:
            pending = db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == pending_id))
            token = pending.token
            db.get(Resource, pending_id).online_price_review = True
        if final_path.endswith("other-resource"):
            blocked = public_book(c, slug_of(other_id), selection)
        else:
            blocked = c.post("/r/merkliste", data={"csrf": csrf, "action": "send"})
        assert blocked.status_code == 409
        assert "Preis auf Anfrage" in blocked.text and "Online-Anfragen pausiert" in blocked.text
        assert all(wrong not in blocked.text for wrong in ("7.777,00", "Alles abschicken", ">Summe<"))
        assert not mails(email)
        with SessionLocal() as db:
            booked = db.scalars(select(ResourceBooking).where(ResourceBooking.email == email)).all()
            assert [(b.resource_id, b.status, b.payment_id) for b in booked] == [(pending_id, "unconfirmed", None)]
        # Keep a valid draft, remove only the paused one, and then finish the valid draft.
        assert public_book(c, slug_of(other_id), selection | {"action": "add"}).status_code == 303
        assert c.post("/r/merkliste", data={"csrf": csrf, "action": "remove", "token": token}).status_code == 303
        assert c.post("/r/merkliste", data={"csrf": csrf, "action": "send"}).status_code == 303
        if not final_path.startswith("club-"):
            notification = mails(email, "res_confirm_email")
            assert len(notification) == 1 and "Haus zum Merken" not in notification[0].body
            # This request was already sent when the pause took effect.
            with SessionLocal.begin() as db:
                db.get(Resource, other_id).online_price_review = True
            assert c.get(confirm_link(email)).status_code == 303
        with SessionLocal() as db:
            pending = db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == pending_id))
            valid = db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == other_id))
            assert pending.status == "cancelled" and pending.payment_id is None
            assert valid.status == "confirmed" and valid.payment.amount_cents == 1500


def test_editor_pause_is_explicit_and_stale_tabs_do_not_overwrite():
    rid = make_resource("Preisprüfung Verwaltung", units="day")
    with login(*ADMIN) as c:
        url = f"/resources/{rid}/edit"
        page = c.get(url)
        assert "Öffentliche Preise und Buchungsanfragen" in page.text
        assert 'name="online_price_review_original" value="0"' in page.text
        data = {"csrf": csrf_of(page.text), "name": "Preisprüfung Verwaltung", "units": "day",
                "active": "1", "public": "1"}

        def post(expected, **changes):
            response = c.post(url, data=data | changes, follow_redirects=False)
            assert response.status_code == 303
            with SessionLocal() as db:
                res = db.get(Resource, rid)
                assert res.online_price_review is expected
                assert json.loads(res_admin.export(res))["resource"]["online_price_review"] is expected
            return response

        post(True, online_price_review_original="0", online_price_review="1", online_price_review_revision="0")
        post(True, online_price_review="0")  # old form without original field
        post(True, online_price_review_original="0", online_price_review="0", online_price_review_revision="0", description="Zusatzinfo")
        with SessionLocal() as db:
            assert db.get(Resource, rid).description == "Zusatzinfo"
        conflict = post(True, online_price_review_original="0", online_price_review="1", online_price_review_revision="0", description="Nicht speichern")
        assert "inzwischen geändert" in c.get(conflict.headers["location"]).text
        with SessionLocal() as db:
            assert db.get(Resource, rid).description == "Zusatzinfo"
        post(False, online_price_review_original="1", online_price_review="0", online_price_review_revision="1")
        rebound = post(False, online_price_review_original="0", online_price_review="1", online_price_review_revision="0")
        assert "inzwischen geändert" in c.get(rebound.headers["location"]).text


@pytest.mark.parametrize("final_path", ["cart", "other-resource", "club-cart", "club-other-resource"])
def test_a_reopened_resource_never_revives_old_cart_price_or_hold(monkeypatch, final_path):
    rid = make_resource(f"Altpreis {final_path}", units="day", mode="instant", price_day=777700)
    other = make_resource(f"Parallel {final_path}", units="day", mode="instant")
    email = f"neu {final_path}@example.org".replace(" ", "-")
    if final_path.startswith("club-"):
        with SessionLocal.begin() as db:
            club = ResourceClub(name="Verein Wiederfreigabe", email=email, active=True)
            db.add(club)
            db.flush()
            cid = club.id
        monkeypatch.setattr(res_clubs, "current", lambda _, db: db.get(ResourceClub, cid))
    date_str = day(10).isoformat()
    selection = {"mode": "day", "date_from": date_str, "date_to": date_str, "email": email}
    with client() as c:
        assert public_book(c, slug_of(rid), selection | {"action": "add"}).status_code == 303
        start = c.get("/r/merkliste")
        csrf = csrf_of(start.text)
        assert "7.777,00" in start.text
        _price_review_admin(rid, "0", "1", "0", "7777,00")
        _price_review_admin(rid, "1", "0", "1", "31,00")
        reopened = c.get("/r/merkliste")
        assert "Preis neu prüfen" in reopened.text and "7.777,00" not in reopened.text
        if final_path.endswith("other-resource"):
            blocked = public_book(c, slug_of(other), selection)
        else:
            blocked = c.post("/r/merkliste", data={"csrf": csrf, "action": "send"})
        assert blocked.status_code == 409 and "Preis neu prüfen" in blocked.text
        assert not mails(email)
        with SessionLocal() as db:
            rows = db.scalars(select(ResourceBooking).where(ResourceBooking.email == email)).all()
            assert [(b.resource_id, b.status, b.payment_id) for b in rows] == [(rid, "unconfirmed", None)]
            old_token = rows[0].token
            fresh_quote = rs.quote(db, db.get(Resource, rid), rs.FormData(mode="day", date_from=date_str, date_to=date_str))
            assert fresh_quote["ok"] and fresh_quote["total"] == 3100
        assert c.get(f"/r/b/{old_token}").status_code == 404
        assert c.post("/r/merkliste", data={"csrf": csrf, "action": "remove", "token": old_token}).status_code == 303
        assert public_book(c, slug_of(rid), selection | {"action": "add"}).status_code == 303
        assert c.post("/r/merkliste", data={"csrf": csrf, "action": "send"}).status_code == 303
        if not final_path.startswith("club-"):
            note = mails(email, "res_confirm_email")
            assert len(note) == 1 and "7.777,00" not in note[0].body
            # A dispatched DOI does not become a stale cart when the tariff status changes again.
            _price_review_admin(rid, "0", "1", "2", "31,00")
            _price_review_admin(rid, "1", "0", "3", "51,00")
            assert c.get(confirm_link(email)).status_code == 303
        with SessionLocal() as db:
            confirmed = db.scalar(select(ResourceBooking).where(ResourceBooking.email == email,
                                                                ResourceBooking.status == "confirmed"))
            assert confirmed.payment.amount_cents == 3100 and confirmed.cart_price_review_revision is None
            old = db.scalar(select(ResourceBooking).where(ResourceBooking.token == old_token))
            assert old.status == "cancelled" and old.payment_id is None


@pytest.mark.parametrize("action", ["book", "add", "wait"])
@pytest.mark.parametrize("field,new", [("price_day", 9200), ("deposit_cents", 4500), ("mode", "request")])
def test_changed_booking_conditions_between_validation_and_write(monkeypatch, action, field, new):
    rid = make_resource(f"Preiswechsel {action} {field}", units="day", mode="instant",
                        price_day=1200, deposit_cents=500, waitlist=True)
    date_str = day(10).isoformat()
    email = f"preiswechsel-{action}-{field}@example.org"
    original = rs.quote
    if action == "wait":
        with SessionLocal.begin() as db:
            res = db.get(Resource, rid)
            q = original(db, res, rs.FormData(mode="day", date_from=date_str), staff=True)
            assert q["ok"]
            rs.create(db, res, q, {"name": "Belegt", "title": "Reserviert"}, {}, internal=True)

    changed = False

    def change_after_quote(db, res, values, *args, **kwargs):
        nonlocal changed
        q = original(db, res, values, *args, **kwargs)
        if not changed:
            changed = True
            with SessionLocal.begin() as admin:
                setattr(admin.get(Resource, rid), field, new)
        return q

    monkeypatch.setattr(rs, "quote", change_after_quote)
    with client() as c:
        response = public_book(c, slug_of(rid), {"mode": "day", "date_from": date_str,
                               "email": email, "action": action})
        assert response.status_code == 409
        assert "Preisstand" in response.text
        assert email in response.text
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.email == email)) is None
        assert db.scalar(select(ResourceWait).where(ResourceWait.email == email)) is None
    assert not mails(email)
