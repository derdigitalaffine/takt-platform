"""Public rule-backed requests and immutable price evidence, with synthetic fixtures only."""
import json
import re

import pytest
from sqlalchemy import select

from app import resource_price_rules as rules, resources
from app.db import LawText, Payment, Resource, ResourceBooking, SessionLocal
from app.resource_price_rules import ResourceBookingRentReview, ResourceBundlePriceRule
from conftest import client, csrf_of, settings
from test_resource_native_multiday import period
from test_resource_price_rules import matrix  # noqa:F401
from test_resources import confirm_link, mails


@pytest.fixture(autouse=True)
def synthetic_mail(monkeypatch):
    from app import notify
    settings(smtp_host="smtp.example.org", mail_from="portal@example.org")
    monkeypatch.setattr(notify, "process_queue", lambda *a, **k: 0)


def setup_public(matrix):
    staff, _, selection = period(matrix)
    with SessionLocal.begin() as db:
        res = db.get(Resource, matrix[0])
        res.mode = "request"
        res.price_rule_mode = "rules"
        res.online_price_review = True
        res.max_advance_days = 5000
        res.terms_text = "Fiktive Nutzungsbedingungen."
    return staff, selection


def revisions(html):
    return {key: re.search(fr'name="{key}" value="([a-f0-9]{{64}})"', html)[1]
            for key in ("revision", "form_revision")}


def preview(c, slug, selection):
    page = c.get(f"/r/{slug}")
    assert "Preis nach Auswahl" in page.text and "kostenlos" not in page.text
    data = selection | {"csrf": csrf_of(page.text), "action": "preview"}
    checked = c.post(f"/r/{slug}/book", data=data)
    assert checked.status_code == 200, checked.text[:1500]
    assert "376,95" in checked.text and "Anlage A, Zeile 3" in checked.text
    return data | revisions(checked.text) | {"action": "book", "accept_price": "1", "terms": "1",
                                          "name": "Erika Muster", "email": "rule-test@example.org", "title": "Kurs"}


def test_public_rule_price_enters_request_never_instant_payment(matrix, monkeypatch):
    staff, selection = setup_public(matrix)
    rid, slug = matrix[:2]
    with client() as c:
        data = preview(c, slug, selection)
        bad = c.post(f"/r/{slug}/book", data=data | {"action": "add"})
        assert bad.status_code == 422
        stale = c.post(f"/r/{slug}/book", data=data | {"revision": "0"*64})
        assert stale.status_code == 409
        assert "Erika Muster" in stale.text
        accepted = c.post(f"/r/{slug}/book", data=data)
        assert accepted.status_code == 303
        assert c.get(confirm_link(data["email"])).status_code == 303
    with SessionLocal() as db:
        b = db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id == rid)).one()
        bid = b.id
        assert b.status == "requested" and b.pricing_basis == "rules" and b.total_cents == 37695
        assert b.payment_id is None and b.deposit_payment_id is None
        evidence = db.scalars(select(ResourceBookingRentReview).where(ResourceBookingRentReview.booking_id == bid)
                              .order_by(ResourceBookingRentReview.day)).all()
        assert len(evidence) == 3 and all(row.revision.startswith("public:") for row in evidence)
        assert rules.public_rule_evidence_current(db, b)
    detail = staff.get(f"/resources/bookings/{bid}")
    assert detail.status_code == 200 and "Anlage A, Zeile 3" in detail.text
    assert staff.get(f"/resources/bookings/{bid}/edit").status_code == 409
    calls = []
    monkeypatch.setattr(resources, "_finalize", lambda db,b: calls.append(b.id))
    assert staff.post(f"/resources/bookings/{bid}/decide",
                      data={"csrf": csrf_of(detail.text), "accept":"1"}).status_code == 303
    assert calls == [bid]
    with SessionLocal() as db:
        assert db.get(ResourceBooking, bid).status == "confirmed"


@pytest.mark.parametrize("change", ["amount", "source", "terms", "mode", "tampered_snapshot"])
def test_public_rule_request_never_settles_changed_evidence(matrix, monkeypatch, change):
    staff, selection = setup_public(matrix)
    rid, slug, law = matrix[:3]
    with client() as c:
        data = preview(c, slug, selection)
        assert c.post(f"/r/{slug}/book", data=data).status_code == 303
        assert c.get(confirm_link(data["email"])).status_code == 303
    with SessionLocal.begin() as db:
        b = db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id == rid)).one()
        bid = b.id
        if change == "amount":
            row = db.scalars(select(ResourceBundlePriceRule).where(
                ResourceBundlePriceRule.resource_id == rid,
                ResourceBundlePriceRule.valid_from == "2036-01-01")).one()
            row.amount_cents += 1
        elif change == "source":
            db.get(LawText, law).body_md += "\nGeänderte Grundlage"
        elif change == "terms":
            b.resource.terms_text += " Abweichung"
        elif change == "mode":
            b.resource.mode = "instant"
        else:
            b.total_cents += 1
        before = list(db.scalars(select(Payment.id)))
    monkeypatch.setattr(resources, "_finalize", lambda *a: pytest.fail("No settlement from stale evidence"))
    detail = staff.get(f"/resources/bookings/{bid}")
    assert staff.post(f"/resources/bookings/{bid}/decide",
                      data={"csrf":csrf_of(detail.text), "accept":"1"}).status_code == 303
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert b.status == "requested" and b.payment_id is None and b.deposit_payment_id is None
        assert list(db.scalars(select(Payment.id))) == before


def test_source_change_after_quote_under_lock_stops_public_submission(matrix, monkeypatch):
    _, selection = setup_public(matrix)
    rid, slug, law = matrix[:3]
    with client() as c:
        data = preview(c, slug, selection) | {"email":"rule-race@example.org"}
        original = rules.quote_rule_booking
        changed = False
        def reprice(db, res, values, **kwargs):
            nonlocal changed
            q = original(db, res, values, **kwargs)
            if not changed:
                changed=True
                with SessionLocal.begin() as admin:
                    admin.get(LawText, law).body_md += "\nNeue Fassung"
            return q
        monkeypatch.setattr(rules, "quote_rule_booking", reprice)
        result = c.post(f"/r/{slug}/book", data=data)
        assert result.status_code == 409
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == rid)) is None
    assert not mails("rule-race@example.org", "res_confirm_email")


def test_doi_never_auto_confirms_rule_booking_after_mode_change(matrix, monkeypatch):
    _, selection = setup_public(matrix)
    rid, slug = matrix[:2]
    with client() as c:
        data = preview(c, slug, selection) | {"email":"rule-doi@example.org"}
        assert c.post(f"/r/{slug}/book", data=data).status_code == 303
        with SessionLocal.begin() as db:
            db.get(Resource, rid).mode = "instant"
        monkeypatch.setattr(resources, "new_payment", lambda *a: pytest.fail("No automated payment"))
        assert c.get(confirm_link(data["email"])).status_code == 303
    with SessionLocal() as db:
        b = db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id == rid)).one()
        assert b.status == "requested" and not b.payment_id


def test_rule_prices_opt_in_and_explicit_safe_pause(matrix):
    staff, _, selection = period(matrix)
    rid = matrix[0]
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        parts = json.dumps([{"id":p.id,"name":p.name} for p in res.parts])
        tariffs = json.dumps([{"id":t.id,"name":t.name,"percent":t.percent} for t in res.tariffs])
    url = f"/resources/{rid}/edit"
    csrf = csrf_of(staff.get(url).text)
    payload = {"csrf": csrf, "active":"1", "public":"1", "mode":"request", "units":"day",
               "units_json":parts,"tariffs_json":tariffs,"name":"Fiktives Kurszentrum"}
    response = staff.post(url, data=payload | {"online_price_review_original":"0", "online_price_review":"2",
                            "online_price_review_revision":"0"})
    assert response.status_code == 303
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        assert res.price_rule_mode == "rules" and res.online_price_review and res.online_price_review_revision == 1
    assert 'name="online_price_review_original" value="2"' in staff.get(url).text
    response = staff.post(url, data=payload | {"online_price_review_original":"2", "online_price_review":"0",
                            "online_price_review_revision":"1"})
    assert response.status_code == 303
    with SessionLocal() as db:
        assert db.get(Resource, rid).price_rule_mode == "rules"
    assert staff.post(url, data=payload | {"online_price_review_original":"2","online_price_review":"1",
                       "online_price_review_revision":"1"}).status_code == 303
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        assert res.price_rule_mode == "legacy" and res.online_price_review and res.online_price_review_revision == 2


def test_rule_pricing_upgrade_preserves_legacy_defaults(tmp_path, monkeypatch):
    from app import db as database
    from sqlalchemy import create_engine, text
    legacy = create_engine(f"sqlite:///{tmp_path/'old-rule-test.sqlite'}")
    try:
        database.Base.metadata.create_all(legacy)
        with legacy.begin() as conn:
            conn.execute(Resource.__table__.insert().values(name="Bestand", slug="bestand"))
            conn.execute(text("ALTER TABLE resources DROP COLUMN price_rule_mode"))
            conn.execute(text("ALTER TABLE resource_bookings DROP COLUMN pricing_basis"))
        monkeypatch.setattr(database,"engine",legacy)
        database._migrate()
        database._migrate()
        with legacy.connect() as conn:
            assert conn.execute(text("SELECT price_rule_mode,online_price_review FROM resources")).one() == ("legacy",0)
            assert "pricing_basis" in {r.name for r in conn.execute(text("PRAGMA table_info(resource_bookings)"))}
    finally:
        legacy.dispose()


def test_public_rule_quote_and_preview_hide_unexpected_exception_details(matrix, monkeypatch):
    from app.resource_input_errors import ResourceInputError
    _, selection = setup_public(matrix)
    rid, slug = matrix[:2]
    with client() as c:
        data = selection | {"csrf": csrf_of(c.get(f"/r/{slug}").text), "action": "preview"}
        # Ordinary validation still gives concrete, useful feedback.
        invalid = c.post(f"/r/{slug}/quote", data=data | {"am": "not-a-date"})
        assert invalid.status_code == 422
        assert invalid.json()["errors"] == ["Bitte ein gültiges Datum wählen."]
        sentinel = "PRIVATE-DB-DETAIL /internal/path/secret"
        def unexpected(*args, **kwargs):
            raise ValueError(sentinel)
        monkeypatch.setattr(rules, "quote_rule_booking", unexpected)
        for endpoint in ("quote", "book"):
            rejected = c.post(f"/r/{slug}/{endpoint}", data=data)
            assert rejected.status_code == 422
            assert sentinel not in rejected.text and "sicher geprüft" in rejected.text
        def expected(*args, **kwargs):
            raise ResourceInputError("Bitte den gewählten Zeitraum prüfen.")
        monkeypatch.setattr(rules, "quote_rule_booking", expected)
        for endpoint in ("quote", "book"):
            rejected = c.post(f"/r/{slug}/{endpoint}", data=data)
            assert rejected.status_code == 422 and "Bitte den gewählten Zeitraum prüfen." in rejected.text
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBooking.id).where(ResourceBooking.resource_id == rid)) is None
