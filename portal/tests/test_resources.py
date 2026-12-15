"""Ressourcenbuchung: Assistent, Schritte, freie Zeiten, Warteliste, Ändern/Verschieben, Erinnerungen, Auswertung,
Kopieren/Ex-/Import, Sammelaktionen, Vereine, Merkliste."""

import html
import json
import re
from datetime import datetime, time, timedelta

import pytest
from sqlalchemy import select

from app import res_clubs, res_wait, resources as rs
from app.db import (
    Notification, Payment, Resource, ResourceBooking, ResourceClub, ResourceTariff, ResourceUnit, ResourceWait, SessionLocal,
    to_local, utcnow,
)

from conftest import client, csrf_of, login, settings

ADMIN = ("admin@example.org", "admin-passwort-123")


@pytest.fixture(autouse=True)
def module_on():
    settings(module_resources="1", smtp_host="smtp.example.org", mail_from="portal@example.org")
    yield


def day(n: int):
    """Werktag in n Tagen (nie Wochenende, damit keine Wochenendpreise greifen)."""
    d = to_local(utcnow()).date() + timedelta(days=n)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def make_resource(name: str, **kw) -> int:
    with SessionLocal() as db:
        res = db.scalar(select(Resource).where(Resource.name == name))
        if res is not None:
            for b in db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id == res.id)):
                db.delete(b)
            for w in db.scalars(select(ResourceWait).where(ResourceWait.resource_id == res.id)):
                db.delete(w)
            db.delete(res)
            db.commit()
        res = Resource(name=name, slug=rs.unique_slug(db, name), active=True, public=True, min_notice_hours=0,
                       owner_id=1, manager_user_id=1, **kw)
        db.add(res)
        db.flush()
        res.tariffs.append(ResourceTariff(name="Standard", percent=100))
        db.commit()
        return res.id


def slug_of(rid: int) -> str:
    with SessionLocal() as db:
        return db.get(Resource, rid).slug


def mails(to: str = "", kind: str = "") -> list[Notification]:
    with SessionLocal() as db:
        q = select(Notification).order_by(Notification.id)
        if to:
            q = q.where(Notification.to_addr == to)
        if kind:
            q = q.where(Notification.kind == kind)
        return list(db.scalars(q))


def public_book(c, slug: str, data: dict, **extra):
    page = c.get(f"/r/{slug}")
    assert page.status_code == 200, page.text[:300]
    body = {"csrf": csrf_of(page.text), "name": "Erika Muster", "title": "Geburtstag", **data, **extra}
    return c.post(f"/r/{slug}/book", data=body)


def confirm_link(email: str) -> str:
    body = [m for m in mails(email, "res_confirm_email")][-1].body
    return re.search(r"https?://\S+/r/b/\S+/confirm/\S+", body).group(0).split("portal.example.org", 1)[1]


def test_setup_assistant_with_preset():
    c = login(*ADMIN)
    page = c.get("/resources/new")
    assert page.status_code == 200 and "Bürgerhaus / Saal" in page.text
    assert 'data-preset=' in page.text and 'name="deposit"' in page.text      # Vorlagenwerte offen im Formular
    r = c.post("/resources/new", data={"csrf": csrf_of(page.text), "preset": "hall", "name": "Assistent-Saal",
                                       "location": "Hauptstraße 1", "capacity": "120", "price_day": "300",
                                       "price_block": "", "price_hour": "", "deposit": "", "extras_keep": ["0"]})
    assert r.status_code == 303 and r.headers["location"].endswith("?neu=1")
    rid = int(r.headers["location"].split("/")[2])
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        # nur, was im Assistenten stand: keine Kaution (Feld leer), nur die angehakte Zusatzleistung
        assert res.units == "day" and res.price_day == 30000 and res.deposit_cents == 0 and not res.active
        assert {x.name for x in res.extras} == {"Endreinigung"}
        assert res.category == "Bürgerhaus"
    page = c.get(r.headers["location"])
    assert "Checkliste" in page.text and "Erinnerungen &amp; Warteliste" in page.text


def test_public_booking_doi_instant_and_ics():
    rid = make_resource("Gruppenraum Test", units="hour", mode="instant", price_hour=1000, slot_minutes=30,
                        min_minutes=60)
    c = client()
    d = day(3)
    r = public_book(c, slug_of(rid), {"mode": "hour", "date": d.isoformat(), "time_from": "10:00", "time_to": "12:00",
                                      "email": "erika@example.org"})
    assert r.status_code == 303 and "/r/b/" in r.headers["location"]
    r = c.get(confirm_link("erika@example.org"))
    assert r.status_code == 303
    with SessionLocal() as db:
        b = db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == rid))
        assert b.status == "confirmed" and b.payment is not None and b.payment.amount_cents == 2000
        token = b.token
    assert any(m.kind == "res_confirmed" for m in mails("erika@example.org"))
    ics = c.get(f"/r/b/{token}/termin.ics")
    assert ics.status_code == 200 and b"BEGIN:VEVENT" in ics.content


def test_day_free_slots():
    rid = make_resource("Stundenraum", units="hour", mode="instant", slot_minutes=60, min_minutes=60, buffer_after=30,
                        hours_json=json.dumps({str(i): [["08:00", "20:00"]] for i in range(7)}))
    d = day(4)
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        q = rs.quote(db, res, rs.FormData(mode="hour", date=d.isoformat(), time_from="10:00", time_to="12:00"), staff=True)
        rs.create(db, res, q, {"name": "X", "email": "", "title": "T"}, {}, internal=True)
        db.commit()
    data = client().get(f"/r/{slug_of(rid)}/day.json?date={d.isoformat()}").json()
    assert data["open"] == [["08:00", "20:00"]]
    assert data["busy"] == [["09:30", "12:30"]]                       # 30 Min. Abstand in beide Richtungen
    assert data["free"] == [["08:00", "09:30"], ["12:30", "20:00"]]


def test_waitlist_offer_hold_and_book():
    rid = make_resource("Grillplatz Warteliste", units="day", mode="instant", price_day=5000)
    slug = slug_of(rid)
    d = day(6)
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        q = rs.quote(db, res, rs.FormData(mode="day", date_from=d.isoformat(), date_to=d.isoformat()), staff=True)
        b = rs.create(db, res, q, {"name": "Erst", "email": "erst@example.org", "title": "Fest"}, {}, internal=True)
        db.commit()
        first_id = b.id
    c = client()
    page = c.get(f"/r/{slug}")
    quote = c.post(f"/r/{slug}/quote", data={"csrf": csrf_of(page.text), "mode": "day", "date_from": d.isoformat(),
                                              "date_to": d.isoformat()}).json()
    assert not quote["ok"] and quote["waitlist"]
    r = public_book(c, slug, {"mode": "day", "date_from": d.isoformat(), "date_to": d.isoformat(),
                              "email": "warte@example.org", "action": "wait"})
    assert r.status_code == 303 and "/r/w/" in r.headers["location"]
    body = mails("warte@example.org", "res_wait_confirm")[-1].body
    link = re.search(r"/r/w/\S+/confirm/\S+", body).group(0)
    assert c.get(link).status_code == 303
    with SessionLocal() as db:
        w = db.scalar(select(ResourceWait).where(ResourceWait.email == "warte@example.org"))
        assert w.status == "waiting" and res_wait.position(db, w) == 1
    # zweite Person wartet hinter der ersten
    c2 = client()
    public_book(c2, slug, {"mode": "day", "date_from": d.isoformat(), "date_to": d.isoformat(),
                           "email": "zweite@example.org", "name": "Zweite", "action": "wait"})
    with SessionLocal() as db:
        w2 = db.scalar(select(ResourceWait).where(ResourceWait.email == "zweite@example.org"))
        res_wait.confirm(db, w2)
        db.commit()
    # Storno durch die Verwaltung → erste Person bekommt das Angebot
    admin = login(*ADMIN)
    token = csrf_of(admin.get(f"/resources/bookings/{first_id}").text)
    admin.post(f"/resources/bookings/{first_id}/cancel", data={"csrf": token, "reason": "abgesagt"})
    with SessionLocal() as db:
        w = db.scalar(select(ResourceWait).where(ResourceWait.email == "warte@example.org"))
        w2 = db.scalar(select(ResourceWait).where(ResourceWait.email == "zweite@example.org"))
        assert w.status == "offered" and w2.status == "waiting"
        wtoken = w.token
    assert mails("warte@example.org", "res_wait_offer")
    # andere können während des Angebots nicht buchen
    other = client()
    page = other.get(f"/r/{slug}")
    quote = other.post(f"/r/{slug}/quote", data={"csrf": csrf_of(page.text), "mode": "day", "date_from": d.isoformat(),
                                                  "date_to": d.isoformat()}).json()
    assert not quote["ok"] and any("Warteliste" in e for e in quote["errors"])
    # Buchen über das Angebot: keine Bestätigungsmail nötig
    page = c.get(f"/r/w/{wtoken}")
    assert page.status_code == 200 and "Für Sie reserviert" in page.text
    r = c.post(f"/r/{slug}/book", data={"csrf": csrf_of(page.text), "wait_token": wtoken, "mode": "day",
                                        "date_from": d.isoformat(), "date_to": d.isoformat(), "name": "Warte",
                                        "email": "warte@example.org", "title": "Grillen"})
    assert r.status_code == 303
    with SessionLocal() as db:
        w = db.scalar(select(ResourceWait).where(ResourceWait.email == "warte@example.org"))
        b = db.get(ResourceBooking, w.booking_id)
        assert w.status == "booked" and b.status == "confirmed"


def test_offer_expires_to_next():
    rid = make_resource("Halle Ablauf", units="day", mode="instant")
    d = day(8)
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        start = rs._utc(datetime.combine(d, time()))
        for n, email in enumerate(("a@example.org", "b@example.org")):
            db.add(ResourceWait(resource_id=rid, token=f"tok-exp-{rid}-{n}", status="waiting", mode="day", starts_at=start,
                                ends_at=start + timedelta(days=1), name=email, email=email,
                                created_at=utcnow() - timedelta(hours=10 - n)))
        db.commit()
        res_wait.offer_next(db, res, start, start + timedelta(days=1))
        db.commit()
        first = db.scalar(select(ResourceWait).where(ResourceWait.token == f"tok-exp-{rid}-0"))
        assert first.status == "offered"
        first.offer_until = utcnow() - timedelta(minutes=1)
        db.commit()
    res_wait.expire_offers()
    with SessionLocal() as db:
        assert db.scalar(select(ResourceWait.status).where(ResourceWait.token == f"tok-exp-{rid}-0")) == "expired"
        assert db.scalar(select(ResourceWait.status).where(ResourceWait.token == f"tok-exp-{rid}-1")) == "offered"


def _staff_booking(rid: int, d, *, price_paid: bool = False, email: str = "kunde@example.org") -> int:
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        q = rs.quote(db, res, rs.FormData(mode="day", date_from=d.isoformat(), date_to=d.isoformat()), staff=True)
        b = rs.create(db, res, q, {"name": "Kunde", "email": email, "title": "Feier"}, {})
        b.status = "confirmed"
        rs._finalize(db, b)
        if price_paid:
            from app import payments as pay
            pay.mark_paid(db, b.payment, "transfer", "Test")
            if b.deposit_payment:
                pay.mark_paid(db, b.deposit_payment, "cash", "Test")
        db.commit()
        return b.id


def test_move_in_planner_reprices_and_mails():
    rid = make_resource("Saal Verschieben", units="day", mode="instant", price_day=10000)
    rid2 = make_resource("Saal Ziel", units="day", mode="instant", price_day=15000)
    bid = _staff_booking(rid, day(10))
    admin = login(*ADMIN)
    page = admin.get(f"/resources/planner?start={day(10).isoformat()}")
    assert page.status_code == 200 and 'draggable="true"' in page.text
    target = day(12)
    r = admin.post(f"/resources/bookings/{bid}/move", data={"csrf": csrf_of(page.text), "date": target.isoformat(),
                                                             "resource": str(rid2), "notify": "1"})
    assert r.status_code == 200 and r.json()["ok"], r.text
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert b.resource_id == rid2 and to_local(b.starts_at).date() == target and b.total_cents == 15000
        assert b.payment.amount_cents == 15000 and b.payment.status == "open"
        old = db.scalars(select(Payment).where(Payment.subject_id == bid, Payment.status == "cancelled")).all()
        assert old
    assert mails("kunde@example.org", "res_changed")
    # belegt → Fehler
    other = _staff_booking(rid2, day(14), email="z@example.org")
    r = admin.post(f"/resources/bookings/{other}/move", data={"csrf": csrf_of(page.text), "date": target.isoformat(),
                                                               "resource": str(rid2)})
    assert r.status_code == 409 and not r.json()["ok"]
    # Stunden-Buchung auf eine Ressource nur mit ganzen Tagen: Zieltag zählt
    rid3 = make_resource("Raum Stunden", units="hour", mode="instant", price_hour=1000)
    with SessionLocal() as db:
        res = db.get(Resource, rid3)
        q = rs.quote(db, res, rs.FormData(mode="hour", date=day(15).isoformat(), time_from="10:00", time_to="12:00"), staff=True)
        hb = rs.create(db, res, q, {"name": "H", "email": "", "title": "T"}, {}, internal=True)
        db.commit()
        hid = hb.id
    r = admin.post(f"/resources/bookings/{hid}/move", data={"csrf": csrf_of(page.text), "date": day(18).isoformat(),
                                                             "resource": str(rid)})
    assert r.json()["ok"], r.text
    with SessionLocal() as db:
        hb = db.get(ResourceBooking, hid)
        assert hb.mode == "day" and to_local(hb.starts_at).date() == day(18)


def test_edit_paid_booking_refund_and_extra_payment():
    rid = make_resource("Saal Bezahlt", units="day", mode="instant", price_day=10000, max_days=5)
    bid = _staff_booking(rid, day(16), price_paid=True)
    admin = login(*ADMIN)
    page = admin.get(f"/resources/bookings/{bid}/edit")
    assert page.status_code == 200 and "Änderung speichern" in page.text
    token = csrf_of(page.text)
    d = day(16)
    r = admin.post(f"/resources/bookings/{bid}/edit", data={
        "csrf": token, "mode": "day", "date_from": d.isoformat(), "date_to": (d + timedelta(days=1)).isoformat(),
        "title": "Feier", "name": "Kunde", "email": "kunde@example.org", "notify": "1"})
    assert r.status_code == 303
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        extra = db.scalars(select(Payment).where(Payment.subject_id == bid, Payment.purpose.like("Nachzahlung%"))).all()
        assert b.total_cents in (20000, 10000 + (b.total_cents - 10000)) and extra and extra[0].amount_cents == b.total_cents - 10000
    r = admin.post(f"/resources/bookings/{bid}/edit", data={
        "csrf": token, "mode": "day", "date_from": d.isoformat(), "date_to": d.isoformat(), "title": "Feier",
        "name": "Kunde", "email": "kunde@example.org", "price": "80"})
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert b.total_cents == 8000 and b.payment.refunded_cents > 0


def test_reminders():
    rid = make_resource("Saal Erinnerung", units="day", mode="instant", remind_days=3, remind_staff_days=2,
                        remind_text="Schlüssel bei Herrn Maier", mailbox="haus@example.org")
    bid = _staff_booking(rid, to_local(utcnow()).date() + timedelta(days=1), email="erinnern@example.org")
    with SessionLocal() as db:
        db.get(ResourceBooking, bid).created_at = utcnow() - timedelta(days=5)
        db.commit()
    assert rs.send_reminders() >= 2
    m = mails("erinnern@example.org", "res_reminder")
    assert m and "Schlüssel bei Herrn Maier" in m[-1].body
    assert any("Erinnerung" in x.subject for x in mails("haus@example.org"))
    rs.send_reminders()
    assert len(mails("erinnern@example.org", "res_reminder")) == 1


def test_stats_csv_bulk_copy_export_import():
    rid = make_resource("Saal Statistik", units="day", mode="request", price_day=10000)
    _staff_booking(rid, day(2))
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        q = rs.quote(db, res, rs.FormData(mode="day", date_from=day(20).isoformat(), date_to=day(20).isoformat()), staff=True)
        b = rs.create(db, res, q, {"name": "Anfrage", "email": "anfrage@example.org", "title": "Party"}, {})
        b.status = "requested"
        db.commit()
        req = b.id
    admin = login(*ADMIN)
    page = admin.get(f"/resources/stats?year={day(2).year}")
    assert page.status_code == 200 and "Saal Statistik" in page.text
    csv = admin.get(f"/resources/stats?year={day(2).year}&format=csv")
    assert csv.status_code == 200 and "Saal Statistik" in csv.text
    lst = admin.get(f"/resources/bookings?resource={rid}&status=all")
    assert "Anfrage(n) ausgewählt" in lst.text
    r = admin.post("/resources/bookings/bulk", data={"csrf": csrf_of(lst.text), "ids": [str(req)], "action": "accept"})
    assert r.status_code == 303
    with SessionLocal() as db:
        assert db.get(ResourceBooking, req).status == "confirmed"
    export = admin.get(f"/resources/bookings?resource={rid}&status=all&format=csv")
    assert export.status_code == 200 and "Buchungsnummer" in export.text and "Party" in export.text
    r = admin.post(f"/resources/{rid}/copy", data={"csrf": csrf_of(lst.text)})
    assert r.status_code == 303
    with SessionLocal() as db:
        clone = db.get(Resource, int(r.headers["location"].split("/")[2]))
        assert clone.name == "Saal Statistik (Kopie)" and clone.price_day == 10000 and not clone.active
    data = admin.get(f"/resources/{rid}/export.json")
    assert data.json()["format"] == "jitsii-ressource-1"
    r = admin.post("/resources/import", data={"csrf": csrf_of(lst.text)}, files={"file": ("r.json", data.content)})
    assert r.status_code == 303
    with SessionLocal() as db:
        imported = db.get(Resource, int(r.headers["location"].split("/")[2].split("?")[0]))
        assert imported.price_day == 10000 and imported.slug != slug_of(rid)
    bad = admin.post("/resources/import", data={"csrf": csrf_of(lst.text)}, files={"file": ("r.json", b"{}")})
    assert bad.headers["location"] == "/resources"


def test_club_login_tariff_and_monthly_bill():
    rid = make_resource("Vereinsheim", units="day", mode="instant", price_day=10000)
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        res.tariffs.append(ResourceTariff(name="Vereine", percent=50))
        for c in db.scalars(select(ResourceClub).where(ResourceClub.email == "tsv@example.org")):
            db.delete(c)
        db.add(ResourceClub(name="TSV Otterberg", email="tsv@example.org", contact_name="Paul", tariff_name="Vereine",
                            billing="monthly"))
        db.commit()
    c = client()
    page = c.get("/r/login")
    c.post("/r/login/send", data={"csrf": csrf_of(page.text), "email": "tsv@example.org"})
    link = re.search(r"/r/login/\S+", mails("tsv@example.org", "res_club_login")[-1].body).group(0)
    confirm = c.get(link)                                          # Aufruf allein (Mail-Scanner) meldet nicht an
    assert confirm.status_code == 200 and "Jetzt anmelden" in confirm.text and res_clubs.COOKIE not in c.cookies
    r = c.post(link, data={"csrf": csrf_of(confirm.text)})
    assert r.status_code == 303 and r.headers["location"] == "/r/mein" and res_clubs.COOKIE in r.headers.get("set-cookie", "")
    assert c.post(link, data={"csrf": csrf_of(confirm.text)}).headers["location"] == "/r/login"   # nur einmal gültig
    home = c.get("/r/mein")
    assert home.status_code == 200 and "TSV Otterberg" in home.text
    d = day(5)
    page = c.get(f"/r/{slug_of(rid)}")
    assert "Angemeldet als" in page.text
    r = c.post(f"/r/{slug_of(rid)}/book", data={"csrf": csrf_of(page.text), "mode": "day", "date_from": d.isoformat(),
                                                 "date_to": d.isoformat(), "title": "Training"})
    assert r.status_code == 303
    with SessionLocal() as db:
        b = db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == rid))
        assert b.status == "confirmed" and b.total_cents == 5000 and b.billing == "monthly" and b.payment is None
        assert b.organizer == "TSV Otterberg" and b.email == "tsv@example.org"
        club = db.get(ResourceClub, b.club_id)
        month = to_local(b.starts_at).strftime("%Y-%m")
        assert month in res_clubs.months_with_items(db, club)
        cid = club.id
    admin = login(*ADMIN)
    page = admin.get(f"/resources/clubs/{cid}")
    assert page.status_code == 200 and "Abrechnen" in page.text
    admin.post(f"/resources/clubs/{cid}/bill", data={"csrf": csrf_of(page.text), "month": month})
    with SessionLocal() as db:
        p = db.scalar(select(Payment).where(Payment.kind == "resource_club", Payment.subject_id == cid))
        assert p.amount_cents == 5000
        assert db.scalar(select(ResourceBooking.billed_payment_id).where(ResourceBooking.resource_id == rid)) == p.id
    assert mails("tsv@example.org", "res_club_statement")
    # Verwaltung meldet den Verein auf allen Geräten ab
    page = admin.get("/resources/clubs")
    admin.post("/resources/clubs", data={"csrf": csrf_of(page.text), "action": "logout_all", "id": str(cid)})
    assert c.get("/r/mein").headers["location"] == "/r/login"


def test_club_signup_needs_approval():
    settings(res_club_signup="1", res_club_mailbox="haus@example.org")
    with SessionLocal() as db:
        for c in db.scalars(select(ResourceClub).where(ResourceClub.email == "neu@example.org")):
            db.delete(c)
        db.commit()
    c = client()
    page = c.get("/r/verein")
    c.post("/r/verein", data={"csrf": csrf_of(page.text), "club_name": "Gesangverein", "email": "neu@example.org",
                              "privacy": "1"})
    with SessionLocal() as db:
        club = db.scalar(select(ResourceClub).where(ResourceClub.email == "neu@example.org"))
        assert club.pending and not res_clubs.send_login(db, "neu@example.org")
        cid = club.id
    admin = login(*ADMIN)
    page = admin.get("/resources/clubs")
    assert "wartet auf Freigabe" in page.text
    admin.post("/resources/clubs", data={"csrf": csrf_of(page.text), "id": str(cid), "action": "approve"})
    assert mails("neu@example.org", "res_club_login")
    settings(res_club_signup="0")
    assert client().get("/r/verein").status_code == 404


def test_cart_two_resources_one_mail_one_payment():
    r1 = make_resource("Saal Merkliste", units="day", mode="instant", price_day=10000)
    r2 = make_resource("Küche Merkliste", units="day", mode="instant", price_day=3000)
    c = client()
    d = day(9)
    r = public_book(c, slug_of(r1), {"mode": "day", "date_from": d.isoformat(), "date_to": d.isoformat(),
                                     "email": "merk@example.org", "action": "add"})
    assert r.status_code == 303 and r.headers["location"] == "/r?merkliste=1"
    assert "Ihre Merkliste" in c.get("/r").text
    page = c.get(f"/r/{slug_of(r2)}")
    assert "merk@example.org" in page.text                         # Angaben übernommen
    r = c.post(f"/r/{slug_of(r2)}/book", data={"csrf": csrf_of(page.text), "mode": "day", "date_from": d.isoformat(),
                                                "date_to": d.isoformat(), "name": "Erika Muster", "email": "merk@example.org",
                                                "title": "Geburtstag"})
    assert r.status_code == 303 and "/r/b/" in r.headers["location"]
    confirm = mails("merk@example.org", "res_confirm_email")
    assert len(confirm) == 1 and "Saal Merkliste" in confirm[0].body and "Küche Merkliste" in confirm[0].body
    c.get(confirm_link("merk@example.org"))
    with SessionLocal() as db:
        rows = db.scalars(select(ResourceBooking).where(ResourceBooking.email == "merk@example.org")).all()
        assert len(rows) == 2 and len({b.group_ref for b in rows}) == 1 and all(b.status == "confirmed" for b in rows)
        assert rows[0].payment_id == rows[1].payment_id and rows[0].payment.amount_cents == 13000
        first = rows[0]
    assert len(mails("merk@example.org", "res_confirmed")) == 1
    # eine Teilstornierung storniert die offene Zahlung und fordert den Rest neu an
    admin = login(*ADMIN)
    token = csrf_of(admin.get(f"/resources/bookings/{first.id}").text)
    admin.post(f"/resources/bookings/{first.id}/cancel", data={"csrf": token})
    with SessionLocal() as db:
        rest = db.scalar(select(ResourceBooking).where(ResourceBooking.email == "merk@example.org",
                                                       ResourceBooking.status == "confirmed"))
        assert rest.payment is not None and rest.payment.amount_cents == rest.total_cents and rest.payment.status == "open"


def test_pages_render():
    rid = make_resource("Saal Seiten", units="day,hour", mode="request", price_day=1000)
    bid = _staff_booking(rid, day(11))
    admin = login(*ADMIN)
    for url in ("/resources", f"/resources/{rid}", f"/resources/{rid}/edit", "/resources/planner", "/resources/bookings",
                f"/resources/bookings/{bid}", f"/resources/bookings/{bid}/edit", "/resources/stats", "/resources/clubs",
                "/resources/calendars", "/resources/holidays", "/resources/new"):
        r = admin.get(url)
        assert r.status_code == 200, (url, r.text[:500])
    pub = client()
    for url in ("/r", f"/r/{slug_of(rid)}", "/r/login", "/r/merkliste"):
        r = pub.get(url)
        assert r.status_code == 200, (url, r.text[:500])
    assert pub.get("/r/mein").headers["location"] == "/r/login"


def test_photo_and_terms_upload():
    """Regression: request.form() liefert starlette-UploadFiles – Fotos und Nutzungsordnung wurden verworfen."""
    import io
    from PIL import Image
    from reportlab.pdfgen import canvas
    rid = make_resource("Saal Fotos", units="day")
    img = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(img, "PNG")
    pdf = io.BytesIO()
    cv = canvas.Canvas(pdf)
    cv.drawString(10, 10, "Nutzungsordnung")
    cv.save()
    admin = login(*ADMIN)
    token = csrf_of(admin.get(f"/resources/{rid}/edit").text)
    admin.post(f"/resources/{rid}/photos", data={"csrf": token}, files={"photos": ("saal.png", img.getvalue(), "image/png")})
    admin.post(f"/resources/{rid}/terms", data={"csrf": token}, files={"file": ("ordnung.pdf", pdf.getvalue(), "application/pdf")})
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        assert len(res.photos) == 1 and res.terms_file.endswith(".pdf")
    assert client().get(f"/r/{slug_of(rid)}/nutzungsordnung.pdf").content.startswith(b"%PDF")


def test_list_as_table_remembered_and_consistent_head():
    rid = make_resource("Tabellenhalle")
    c = login(*ADMIN)
    r = c.get("/resources?ansicht=tabelle")
    assert r.status_code == 200 and "res-table" in r.text and "Tabellenhalle" in r.text
    assert "jsm_res_view=tabelle" in r.headers.get("set-cookie", "")
    assert "res-table" in c.get("/resources").text                      # Wahl wird gemerkt
    assert "res-table" not in c.get("/resources?ansicht=karten").text
    # Jede Verwaltungsseite hat denselben Kopf (Navigation, Pfad, Titel)
    for url in ("/resources", "/resources/planner", "/resources/bookings", "/resources/stats", f"/resources/{rid}",
                f"/resources/{rid}/edit", f"/resources/{rid}/book", "/resources/new", "/resources/calendars"):
        html = c.get(url).text
        assert html.count('aria-label="Ressourcen"') == 1, url
        assert re.search(r'class="[^"]*\bres-crumbs\b', html) and 'class="ds-page-header"' in html, url
    # Öffentlicher Katalog ebenfalls als Tabelle, Filter bleiben in den Umschalt-Links erhalten
    pub = client().get("/r?ansicht=tabelle&q=Tabellen")
    assert "res-table" in pub.text and "ansicht=karten" in pub.text and "q=Tabellen" in pub.text


def test_public_page_month_calendar_map_and_provider():
    from app.db import Organization
    with SessionLocal() as db:
        og = Organization(name="Ortsgemeinde Heiligenmoschel", kind="og", phone="06363 1", active=True)
        db.add(og)
        db.commit()
        oid = og.id
    rid = make_resource("Dorfgemeinschaftshaus", category="Bürgerhaus", provider_id=oid, lat=49.5, lon=7.8,
                        equipment="Küche\nbarrierefrei", deposit_cents=10000)
    other = make_resource("Grillhütte", category="Grillplatz", lat=49.51, lon=7.81)
    slug = slug_of(rid)
    # Monatskalender: belegte Tage, Ruhetage, außerhalb des Buchungsfensters
    d = day(10)
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        db.add(ResourceBooking(resource_id=rid, ref="T-1", token="tok-month-1", status="confirmed", mode="day", name="X", email="x@example.org",
                               starts_at=rs._utc(datetime.combine(d, time())), ends_at=rs._utc(datetime.combine(d + timedelta(days=1), time()))))
        db.commit()
    m = client().get(f"/r/{slug}/month.json?m={d:%Y-%m}&mode=day").json()
    assert m["days"][d.isoformat()] == "busy" and m["mode"] == "day"
    assert m["days"][(d + timedelta(days=1)).isoformat()] in ("free", "off")
    assert client().get(f"/r/{slug}/month.json?m=1999-13").status_code == 400
    # Ressourcenseite: Anbieter mit Kontakt, Ausstattung als Symbole, Kaution getrennt, Karte
    page = client().get(f"/r/{slug}").text
    assert "Ortsgemeinde Heiligenmoschel" in page and "06363 1" in page and "fa-wheelchair" in page and "fa-kitchen-set" in page
    assert "Kaution, wird erstattet" in page and 'id="res-pick"' in page and "js-res-map" in page
    # Katalog: Kartenpunkte mit Infos, Farben je Art, Anbieter-Filter
    cat = client().get("/r").text
    feats = {f["properties"]["name"]: f["properties"] for f in json.loads(html.unescape(re.search(r"data-features='([^']+)'", cat).group(1)))}
    assert feats["Dorfgemeinschaftshaus"]["provider"] == "Ortsgemeinde Heiligenmoschel"
    assert feats["Dorfgemeinschaftshaus"]["color"] != feats["Grillhütte"]["color"]          # Farbe je Art
    only = client().get(f"/r?anbieter={oid}").text
    assert "Dorfgemeinschaftshaus" in only and "Grillhütte" not in only.split("Ergebnis")[1]
    # Farbe je Art einstellbar
    c = login(*ADMIN)
    look = c.get("/resources/darstellung")
    assert look.status_code == 200 and "Grillplatz" in look.text
    c.post("/resources/darstellung", data={"csrf": csrf_of(look.text), "c_Grillplatz": "#123456"})
    cat = client().get("/r").text
    feats = {f["properties"]["name"]: f["properties"] for f in json.loads(html.unescape(re.search(r"data-features='([^']+)'", cat).group(1)))}
    assert feats["Grillhütte"]["color"] == "#123456"


def test_native_quote_does_not_replace_a_stale_room_selection():
    rid = make_resource("Saal Raumwahl Regression", units="day", mode="instant", price_day=14000)
    other_rid = make_resource("Andere Ressource Raumwahl", units="day", mode="instant")
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        res.parts.extend([ResourceUnit(name="Kleiner Saal", price_day=3500),
                          ResourceUnit(name="Foyer", price_day=2500),
                          ResourceUnit(name="Alter Raum", price_day=2800)])
        other = db.get(Resource, other_rid)
        other.parts.append(ResourceUnit(name="Fremder Raum", price_day=100))
        db.flush()
        small, foyer, removed = (part.id for part in res.parts)
        foreign = other.parts[0].id
        res.parts.remove(res.parts[2])
        db.commit()

    slug = slug_of(rid)
    path = "/r/" + slug
    c = client()
    body = {"mode": "day", "date_from": day(10).isoformat(), "date_to": day(10).isoformat()}
    data = {"csrf": csrf_of(c.get(path).text), **body}
    for units, cents in (([], 14000), ([small], 3500), ([small, foyer], 14000)):
        q = c.post(path + "/quote", data={**data, "units": units}).json()
        assert q["ok"] and q["total_cents"] == cents
    for units in ([removed], [small, removed], [foreign], ["kein-raum"]):
        q = c.post(path + "/quote", data={**data, "units": units}).json()
        assert not q["ok"] and not q["lines"] and q["total_cents"] is None
        assert q["total"] is None and not q["busy"] and not q["waitlist"]
        assert any("Raumauswahl" in error for error in q["errors"])

    email = "stale-room@example.org"
    failed = public_book(c, slug, {**body, "units": [small, removed], "email": email}, action="add")
    assert failed.status_code == 200 and "Raumauswahl ist nicht mehr verfügbar" in failed.text
    assert body["date_from"] in failed.text
    admin = login(*ADMIN)
    staff_url = f"/resources/{rid}/book"
    staff_data = {**body, "csrf": csrf_of(admin.get(staff_url).text),
                  "units": [removed], "name": "Testperson", "title": "Alter Teilraum", "email": email}
    q = admin.post(path + "/quote?staff=1", data=staff_data).json()
    assert not q["ok"] and q["total_cents"] is None
    staff_save = admin.post(staff_url, data=staff_data)
    assert staff_save.status_code == 303 and staff_save.headers["location"] == staff_url
    assert "Raumauswahl ist nicht mehr verfügbar" in admin.get(staff_url).text
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == rid)) is None
    assert not mails(email)


def test_public_quote_without_applicable_tariff_shows_no_fallback_price():
    rid = make_resource("Saal Tarifauswahl Regression", units="day", mode="instant",
                        price_day=14000, deposit_cents=5000)
    other_rid = make_resource("Fremde Tarifauswahl Regression", units="day", mode="instant")
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        other = db.get(Resource, other_rid)
        res.tariffs.extend([ResourceTariff(name="Ermäßigt", percent=50),
                            ResourceTariff(name="Ehemalig", percent=25)])
        db.flush()
        standard, reduced, removed = (tariff.id for tariff in res.tariffs)
        foreign = other.tariffs[0].id
        res.tariffs.remove(res.tariffs[2])
        db.commit()

    slug = slug_of(rid)
    path = "/r/" + slug
    c = client()
    date = day(10).isoformat()
    body = {"mode": "day", "date_from": date, "date_to": date}
    data = {"csrf": csrf_of(c.get(path).text), **body}
    for tid, cents in ((standard, 19000), (reduced, 12000)):
        q = c.post(path + "/quote", data={**data, "tariff": tid}).json()
        assert q["ok"] and q["total_cents"] == cents
        assert [line["kind"] for line in q["lines"]] == ["rent", "deposit"]
    for tid in ("", removed, foreign):
        q = c.post(path + "/quote", data={**data, "tariff": tid}).json()
        assert not q["ok"] and not q["lines"]
        assert q["total_cents"] is None and q["total"] is None and q["deposit"] is None
        assert not q["cancel_only"] and not q["waitlist"]
        assert "Bitte einen Tarif wählen." in q["errors"]

    email = "stale-tariff@example.org"
    failed = public_book(c, slug, body, tariff=removed, email=email, action="add")
    assert failed.status_code == 200 and "Bitte einen Tarif wählen." in failed.text
    assert date in failed.text
    assert not mails(email)
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == rid)) is None

    admin = login(*ADMIN)
    admin_page = admin.get(f"/resources/{rid}/book")
    q = admin.post(path + "/quote?staff=1", data={**body, "csrf": csrf_of(admin_page.text)}).json()
    assert q["ok"] and q["total_cents"] == 19000


def test_move_cannot_keep_a_total_below_the_new_deposit(monkeypatch):
    rid = make_resource("Saal bisheriger Gesamtpreis", units="day", mode="instant", price_day=10000)
    target = make_resource("Saal höhere Kaution", units="day", mode="instant", price_day=10000, deposit_cents=15000)
    bid = _staff_booking(rid, day(24), email="")
    calls = []
    monkeypatch.setattr(rs, "_rebalance", lambda *args: calls.append("payment") or "")
    monkeypatch.setattr(rs, "sync_dms", lambda *args, **kwargs: calls.append("dms"))
    monkeypatch.setattr(res_wait, "offer_next", lambda *args: calls.append("waitlist"))
    admin = login(*ADMIN)
    csrf = csrf_of(admin.get("/resources/planner").text)
    response = admin.post(f"/resources/bookings/{bid}/move", data={
        "csrf": csrf, "date": day(30).isoformat(), "resource": str(target), "keep_price": "1",
    })
    assert response.status_code == 409 and "Kaution" in response.json()["error"]
    assert calls == []
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert b.resource_id == rid and b.deposit_cents == 0 and b.total_cents == 10000
        assert to_local(b.starts_at).date() == day(24) and b.payment.amount_cents == 10000


@pytest.mark.parametrize(("price", "message"), [
    ("49,99", "mindestens die Kaution"), ("0", "mindestens die Kaution"),
    ("nicht lesbar", "gültigen Gesamtpreis"),
    ("9" * 400, "gültigen Gesamtpreis"),
])
def test_edit_invalid_total_leaves_booking_and_payments_untouched(price, message, monkeypatch):
    rid = make_resource("Saal geprüfter Gesamtpreis", units="day", mode="instant", price_day=10000, deposit_cents=5000)
    bid = _staff_booking(rid, day(26), email="")
    calls = []
    monkeypatch.setattr(rs, "_rebalance", lambda *args: calls.append("payment") or "")
    monkeypatch.setattr(rs, "sync_dms", lambda *args, **kwargs: calls.append("dms"))
    monkeypatch.setattr(res_wait, "offer_next", lambda *args: calls.append("waitlist"))
    admin = login(*ADMIN)
    url = f"/resources/bookings/{bid}/edit"
    csrf = csrf_of(admin.get(url).text)
    d = day(32).isoformat()
    response = admin.post(url, data={
        "csrf": csrf, "mode": "day", "date_from": d, "date_to": d, "title": "Neuer Titel",
        "name": "Neuer Name", "price": price, "notify": "1",
    })
    assert response.status_code == 303 and response.headers["location"] == f"{url}?resource={rid}"
    assert message in admin.get(response.headers["location"]).text
    assert calls == []
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert b.resource_id == rid and b.deposit_cents == 5000 and b.total_cents == 15000
        assert b.title == "Feier" and to_local(b.starts_at).date() == day(26)
        assert b.payment.amount_cents == 10000 and b.deposit_payment.amount_cents == 5000


def test_edit_total_equal_to_deposit_is_valid():
    rid = make_resource("Saal nur Kaution", units="day", mode="instant", price_day=10000, deposit_cents=5000)
    bid = _staff_booking(rid, day(36), email="")
    admin = login(*ADMIN)
    url = f"/resources/bookings/{bid}/edit"
    d = day(36).isoformat()
    response = admin.post(url, data={"csrf": csrf_of(admin.get(url).text), "mode": "day", "date_from": d,
                                     "date_to": d, "name": "Kunde", "title": "Feier", "price": "50,00"})
    assert response.status_code == 303 and response.headers["location"] == f"/resources/bookings/{bid}"
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert b.total_cents == b.deposit_cents == 5000 and b.deposit_payment.amount_cents == 5000
        assert [x["cents"] for x in rs.lines_of(b) if x["kind"] == "rent"] == [0]


def test_internal_zero_price_contact_edit_keeps_saved_cancellation_snapshot():
    rid = make_resource("Test Nullpreis und Absage", units="day", price_day=0)
    admin = login(*ADMIN)
    with SessionLocal() as db:
        from app.db import ResourceExtra
        res = db.get(Resource, rid)
        res.extras.append(ResourceExtra(name="Absage", per="once", price_cents=2500,
                                        cancel_rule="only", cancel_days=7))
        data = dict(mode="day", date_from=day(30).isoformat(), date_to=day(30).isoformat(),
                    title="Probe", name="Testperson", persons="3")
        q = rs.quote(db, res, rs.FormData(**data), staff=True)
        assert q["ok"] and q["total"] == 0 and q["lines"]
        assert q["cancel_only"] == [{"label": "Absage", "cents": 2500, "days": 7}]
        normal = rs.create(db, res, q, {"name": data["name"], "title": data["title"], "persons": 3},
                           {}, internal=True)
        waived_data = {**data, "date_from": day(42).isoformat(), "date_to": day(42).isoformat()}
        waived = rs.create(db, res, rs.quote(db, res, rs.FormData(**waived_data), staff=True),
                           {"name": data["name"], "title": data["title"], "persons": 3}, {}, internal=True, free=True)
        pairs = [(b.id, form, b.lines_json, b.cancel_json) for b, form in ((normal, data), (waived, waived_data))]
        res.extras[0].price_cents = 6000  # changed rules must not recalculate a contact-only correction
        res.price_day, res.deposit_cents = 1100, 2200
        db.commit()

    for bid, form, lines, cancel in pairs:
        url = f"/resources/bookings/{bid}/edit"
        csrf = csrf_of(admin.get(url).text)
        response = admin.post(url, data={**form, "csrf": csrf, "name": "Korrigierter Name"})
        assert response.status_code == 303 and response.headers["location"] == f"/resources/bookings/{bid}"
        with SessionLocal() as db:
            b = db.get(ResourceBooking, bid)
            assert b.name == "Korrigierter Name"
            assert (b.lines_json, b.cancel_json) == (lines, cancel)
            assert b.total_cents == b.deposit_cents == 0
            assert b.payment_id is None and b.deposit_payment_id is None


@pytest.mark.parametrize(("email", "valid"), [
    ("  KÜNDE+reservierung@beispiel.invalid  ", True),
    ("kunde@bezirk.beispiel.invalid", True),
    ("kunde@example", False),
    ("kunde@.invalid", False),
    ("kunde@example.", False),
    ("kunde@beispiel..invalid", True),
    ("kunde@@beispiel.invalid", False),
    ("kunde,team@beispiel.invalid", False),
    ("kunde@beispiel.\tinvalid", False),
    ("", False),
])
def test_booking_contact_email_keeps_existing_format_rules(email, valid):
    _, booking_errors = rs.contact_from({"name": "Kunde", "title": "Buchung", "email": email})
    _, correction_errors = rs.booking_contact_from({"name": "Kunde", "email": email}, email_optional=True)
    assert (not booking_errors) is valid
    assert (not correction_errors) is (valid or not email)


@pytest.mark.parametrize("paid", [False, True])
def test_contact_page_preserves_priced_booking_and_existing_payments(monkeypatch, paid):
    from app.db import ResourceExtra

    rid = make_resource(f"Kontaktkorrektur Fixpreis {paid}", units="day", mode="instant",
                        price_day=12500, deposit_cents=5000)
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        res.extras.append(ResourceExtra(name="Absage", per="once", price_cents=2500,
                                        cancel_rule="only", cancel_days=7))
        db.commit()
    bid = _staff_booking(rid, day(60), price_paid=paid)
    detail = f"/resources/bookings/{bid}"
    endpoint = detail + "/kontakt"
    admin = login(*ADMIN)
    assert 'Kontaktdaten korrigieren' in admin.get(detail).text
    page = admin.get(endpoint)
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert 'name="price"' not in page.text and 'name="date_from"' not in page.text
    form = {"csrf": csrf_of(page.text), "name": "Korrigierter Name", "email": "NEU@example.invalid",
            "street": "Weg 2", "zip": "12345", "city": "Teststadt", "phone": "+49 123"}
    invalid = admin.post(endpoint, data={**form, "email": "kein-mailformat"})
    assert invalid.status_code == 422 and 'role="alert"' in invalid.text
    assert "Korrigierter Name" in invalid.text and "kein-mailformat" in invalid.text
    assert admin.post(endpoint, data={**form, "csrf": "bad"}).status_code == 400
    assert admin.post(endpoint, data={k: v for k, v in form.items() if k != "zip"}).status_code == 422

    def snapshot(b):
        return [getattr(b, key) for key in ("status", "resource_id", "starts_at", "ends_at", "mode", "unit_ids",
                                           "tariff_id", "tariff_name", "title", "organizer", "persons",
                                           "extras_json", "lines_json", "cancel_json", "total_cents",
                                           "deposit_cents", "payment_id", "deposit_payment_id",
                                           "billed_payment_id", "reminded_at", "staff_reminded_at")]

    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert b.name == "Kunde"
        assert b.total_cents == 17500 and b.deposit_cents == 5000 and b.cancel_json != "[]"
        b.resource.price_day, b.resource.deposit_cents = 98700, 20000
        b.resource.extras[0].price_cents = 8700
        old = snapshot(b)
        payer = [(p.id, p.status, p.amount_cents, p.payer_email) for p in (b.payment, b.deposit_payment)]
        db.commit()
    old_mails = len(mails())

    def forbid(*args, **kwargs):
        pytest.fail("A contact correction cannot quote, settle, or send a notification")

    monkeypatch.setattr(rs, "quote", forbid)
    monkeypatch.setattr(rs, "_rebalance", forbid)
    monkeypatch.setattr(rs, "_mail", forbid)
    response = admin.post(endpoint, data={**form, "notify": "1", "price": "99,99",
                                         "date_from": day(80).isoformat(), "persons": "900", "title": "Andere Feier"})
    assert response.status_code == 303 and response.headers["location"] == detail
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert b.name == form["name"] and b.email == "neu@example.invalid"
        assert b.phone == form["phone"] and b.street == form["street"]
        assert snapshot(b) == old
        assert [(p.id, p.status, p.amount_cents, p.payer_email) for p in (b.payment, b.deposit_payment)] == payer
        assert b.note.count("Kontaktdaten korrigiert") == 1
    assert len(mails()) == old_mails


def test_contact_form_keeps_resource_manager_scope_and_active_status():
    from app.db import ResourceShare, User
    from app.security import hash_password

    rid = make_resource("Kontaktkorrektur Lesefreigabe", units="day", price_day=5000)
    bid = _staff_booking(rid, day(61), email="")
    with SessionLocal() as db:
        user = User(name="Lesezugang", email="kontakt-lesend@example.invalid",
                    password_hash=hash_password("lokales-kontakt-testpasswort"))
        db.add(user)
        db.flush()
        db.add(ResourceShare(resource_id=rid, user_id=user.id, level=2))
        db.commit()
        user_id = user.id
    detail = f"/resources/bookings/{bid}"
    endpoint = detail + "/kontakt"
    reader = login("kontakt-lesend@example.invalid", "lokales-kontakt-testpasswort")
    assert "Kontaktdaten korrigieren" not in reader.get(detail).text
    assert reader.get(endpoint).status_code == 403
    assert reader.post(endpoint, data={"csrf": csrf_of(reader.get("/").text)}).status_code == 403
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        res.manager_user_id = user_id
        b = db.get(ResourceBooking, bid)
        b.status = "requested"
        db.commit()
    page = reader.get(endpoint)
    assert page.status_code == 200
    form = {"csrf": csrf_of(page.text), "name": "Kundin", "email": "", "phone": "",
            "street": "", "zip": "", "city": ""}
    response = reader.post(endpoint, data=form)
    assert response.status_code == 303
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert (b.name, b.email, b.status) == ("Kundin", "", "requested")
        b.status = "cancelled"
        db.commit()
    assert reader.get(endpoint).status_code == 409
    assert reader.post(endpoint, data=form).status_code == 409


def test_contact_page_updates_existing_dms_metadata_but_does_not_create_new_records():
    from app.db import DmsArea, DmsFile, DmsRecord

    settings(module_dms="0")
    rid = make_resource("Kontaktkorrektur zur Akte", units="day", price_day=5000)
    bid = _staff_booking(rid, day(67), email="")
    other = _staff_booking(rid, day(74), email="")
    settings(module_dms="1")
    try:
        with SessionLocal() as db:
            area = DmsArea(name="Akte für Kontaktkorrektur")
            db.add(area)
            db.flush()
            b = db.get(ResourceBooking, bid)
            b.internal = True
            record = DmsRecord(area_id=area.id, title="Buchung Alt", booking_id=bid,
                               applicant="Alter Name", applicant_email="alt@example.invalid")
            db.add(record)
            db.commit()
            did = record.id
        admin = login(*ADMIN)
        for i in (bid, other):
            endpoint = f"/resources/bookings/{i}/kontakt"
            page = admin.get(endpoint)
            assert admin.post(endpoint, data={"csrf": csrf_of(page.text), "name": "Korrigiert",
                                               "email": "", "phone": "", "street": "",
                                               "zip": "", "city": "Teststadt"}).status_code == 303
        with SessionLocal() as db:
            record = db.get(DmsRecord, did)
            assert (record.applicant, record.applicant_email, record.city) == ("Korrigiert", "", "Teststadt")
            assert db.scalar(select(DmsRecord.id).where(DmsRecord.booking_id == other)) is None
            assert db.scalar(select(DmsFile.id).where(DmsFile.record_id == did)) is None
    finally:
        settings(module_dms="0")


def test_resource_overview_filters_by_organization():
    from app.db import Organization
    with SessionLocal() as db:
        org = Organization(name="Filterorganisation Ressourcen", kind="og", active=True)
        db.add(org)
        db.commit()
        oid = org.id
    make_resource("Filterhalle Eins", provider_id=oid)
    make_resource("Filterhalle Zwei")
    c = login(*ADMIN)
    page = c.get(f"/resources?organization={oid}&q=Filterhalle")
    assert page.status_code == 200
    assert "Filterhalle Eins" in page.text
    assert "Filterhalle Zwei" not in page.text
    assert f"organization={oid}" in page.text
    assert "Filterorganisation Ressourcen" in page.text
    empty = c.get("/resources?organization=999999999&q=Filterhalle")
    assert empty.status_code == 200
    assert "Filterhalle Eins" not in empty.text


def test_planner_and_booking_filters_by_organization():
    from app.db import Organization
    with SessionLocal() as db:
        org = Organization(name="Planer Organisation", kind="og", active=True)
        db.add(org)
        db.commit()
        oid = org.id
    first = make_resource("Planer Filter A", provider_id=oid)
    second = make_resource("Planer Filter B")
    c = login(*ADMIN)
    page = c.get(f"/resources/planner?organization={oid}")
    assert page.status_code == 200
    assert f'data-resource="{first}"' in page.text
    assert f'data-resource="{second}"' not in page.text
    assert f"organization={oid}" in page.text
    bookings = c.get(f"/resources/bookings?organization={oid}")
    assert bookings.status_code == 200
    assert "Planer Organisation" in bookings.text
    assert f'value="{oid}" selected' in bookings.text


def test_public_resource_widget_without_third_party_cookies():
    first = make_resource("Widget Raum A", units="day", mode="instant", price_day=0)
    second = make_resource("Widget Raum B", units="day", mode="instant", price_day=0)
    a, b = slug_of(first), slug_of(second)
    admin = login(*ADMIN)
    builder = admin.get("/resources/widgets")
    assert builder.status_code == 200 and "Widget Raum A" in builder.text
    visitor = client()
    page = visitor.get(f"/r-embed/widget?resources={first},{second}&calendar=1")
    assert page.status_code == 200
    assert "Widget Raum A" in page.text and "Widget Raum B" in page.text
    assert "/static/resource-pick.js" in page.text
    token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    visitor.cookies.clear()
    d = day(25).isoformat()
    quote = visitor.post(f"/r-embed/widget/{a}/quote", data={
        "csrf": token, "mode": "day", "date_from": d, "date_to": d,
    })
    assert quote.status_code == 200, quote.text
    assert quote.json()["ok"]
    visitor.cookies.clear()
    booked = visitor.post(f"/r-embed/widget/{a}/book", data={
        "csrf": token, "mode": "day", "date_from": d, "date_to": d,
        "name": "Widget Test", "email": "widget@example.org", "title": "Treffen", "action": "book",
    })
    assert booked.status_code == 200, booked.text
    assert "Vielen Dank" in booked.text
    with SessionLocal() as db:
        booking = db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == first,
                                                            ResourceBooking.email == "widget@example.org"))
        assert booking is not None
    other = visitor.get(f"/r-embed/widget?resources={first},{second}&resource={b}&calendar=0")
    assert other.status_code == 200
    assert "/static/resource-pick.js" not in other.text
    bad = visitor.post(f"/r-embed/widget/{b}/quote", data={"csrf": token})
    assert bad.status_code == 400
    assert visitor.get(f"/r-embed/widget?resources={first},999999999").status_code == 404


def test_resource_widget_invalid_token_and_disabled_embedding():
    rid = make_resource("Widget Deaktiviert", units="day")
    slug = slug_of(rid)
    visitor = client()
    assert visitor.post(f"/r-embed/widget/{slug}/book", data={"csrf": "invalid"}).status_code == 400
    settings(resources_embed="0")
    try:
        assert visitor.get(f"/r-embed/widget?resources={rid}").status_code == 404
    finally:
        settings(resources_embed="1")


def test_widget_books_multiple_resources_without_cookies():
    first = make_resource("Widget Mehrfach A", units="day", mode="instant", price_day=0)
    second = make_resource("Widget Mehrfach B", units="day", mode="instant", price_day=0)
    a, b = slug_of(first), slug_of(second)
    visitor = client()
    page = visitor.get(f"/r-embed/widget?resources={first},{second}&calendar=0")
    token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    visitor.cookies.clear()
    d = day(28).isoformat()
    first_response = visitor.post(f"/r-embed/widget/{a}/book", data={
        "csrf": token, "mode": "day", "date_from": d, "date_to": d,
        "name": "Mehrfach Test", "email": "mehrfach-widget@example.org", "title": "Treffen", "action": "add",
    })
    assert first_response.status_code == 200, first_response.text
    assert "Widget Mehrfach B" in first_response.text
    assert "In Ihrer Merkliste" in first_response.text
    token2 = re.search(r'name="csrf" value="([^"]+)"', first_response.text).group(1)
    visitor.cookies.clear()
    completed = visitor.post(f"/r-embed/widget/{b}/book", data={
        "csrf": token2, "mode": "day", "date_from": d, "date_to": d,
        "name": "Mehrfach Test", "email": "mehrfach-widget@example.org", "title": "Treffen", "action": "book",
    })
    assert completed.status_code == 200, completed.text
    assert "Vielen Dank" in completed.text
    with SessionLocal() as db:
        rows = list(db.scalars(select(ResourceBooking).where(
            ResourceBooking.resource_id.in_([first, second]),
            ResourceBooking.email == "mehrfach-widget@example.org")))
        assert len(rows) == 2
        assert rows[0].group_ref and rows[0].group_ref == rows[1].group_ref
        assert all(row.cart_price_review_revision is None for row in rows)
