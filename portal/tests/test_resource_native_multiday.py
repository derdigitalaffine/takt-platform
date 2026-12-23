"""Synthetic period request: exact daily snapshots and canonical period extras."""

import json

import pytest
from sqlalchemy import select

from app import resources
from app.db import Payment, Resource, ResourceBooking, ResourceExtra, SessionLocal
from app.resource_price_rules import ResourceBookingRentReview, ResourceBundlePriceRule
from test_resource_bundle_native_request import configure
from test_resource_price_rules import matrix, session, _native_confirm_form
from conftest import csrf_of


def period(matrix):
    staff, path, selection = configure(matrix)
    _, _, example = session(matrix)
    rid, _, _, rooms, *_ = matrix
    with SessionLocal() as db, db.begin():
        res = db.get(Resource, rid)
        res.max_days = 4
        res.extras.append(ResourceExtra(name="Jeden Nutzungstag", price_cents=200,
                                        per="day", mandatory=True))
    settings = f"/resources/{rid}/raumbuendelpreise"
    fields = {k: v for k, v in example.items() if k != "room_key"}
    fields |= {"rooms": list(map(str, rooms)), "csrf": csrf_of(staff.get(settings).text)}
    assert staff.post(settings, data=fields | {"usage": "Folgetag", "amount": "81,55",
              "source_locator": "Anlage A, Zeile 2", "valid_from": "2035-12-01",
              "valid_until": "2036-01-01"}).status_code == 303
    assert staff.post(settings, data=fields | {"usage": "Folgetag", "amount": "92,06",
              "source_locator": "Anlage A, Zeile 3", "valid_from": "2036-01-01"}).status_code == 303
    return staff, path, selection | {"am": "2035-12-30", "bis": "2036-01-01", "folge_nutzung": "Folgetag"}


def test_multiday_request_uses_exact_days_and_one_period_snapshot(matrix, monkeypatch):
    staff, path, selection = period(matrix)
    for func in ("_mail", "_staff_mail", "_finalize", "new_payment", "sync_dms"):
        monkeypatch.setattr(resources, func, lambda *a, **k: pytest.fail("No settlement from a pending request"))
    page, form = _native_confirm_form(staff, path, selection)
    for label in ("Anlage A, Zeile 1", "Anlage A, Zeile 2", "Anlage A, Zeile 3", "177,34", "81,55", "92,06"):
        assert label in page.text
    result = staff.post(path, data=form)
    assert result.status_code == 303
    detail = staff.get(result.headers["location"])
    assert "Belegte Grundmiete je Nutzungstag" in detail.text
    assert "Anlage A, Zeile 3" in detail.text
    assert staff.get(result.headers["location"] + "/edit").status_code == 409
    assert staff.get(result.headers["location"] + "/preispruefung").status_code == 404
    assert staff.post(path, data=form).status_code == 409
    with SessionLocal() as db:
        b = db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id == matrix[0])).one()
        assert b.status == resources.PRICE_DRAFT and b.internal and b.decided_at is None
        assert b.payment_id is None and b.deposit_payment_id is None
        assert resources.unit_ids(b) == set(matrix[3])
        lines = json.loads(b.lines_json)
        assert [x["cents"] for x in lines if x["kind"] == "rent"] == [17734, 8155, 9206]
        assert [x["cents"] for x in lines if x["kind"] == "extra"] == [500, 600]
        assert [x["cents"] for x in lines if x["kind"] == "deposit"] == [1500]
        assert b.total_cents == 37695 and b.deposit_cents == 1500
        assert [x["cents"] for x in json.loads(b.cancel_json)] == [300]
        checks = db.scalars(select(ResourceBookingRentReview).where(
            ResourceBookingRentReview.booking_id == b.id).order_by(ResourceBookingRentReview.day)).all()
        assert [(x.day, x.amount_cents) for x in checks] == [
            ("2035-12-30", 17734), ("2035-12-31", 8155), ("2036-01-01", 9206)]
        assert len({x.revision for x in checks}) == 3


def test_a_hole_or_a_changed_follow_up_never_uses_legacy_or_old_total(matrix):
    staff, path, selection = period(matrix)
    for invalid in ({"folge_nutzung": ""}, {"folge_nutzung": "Ohne Regel"}, {"bis": "2035-12-29"},
                    {"bis": "2036-02-01"}, {"bis": "9999-12-31"}, {"bis": "2035-12-30"}):
        page = staff.get(path, params=selection | invalid)
        assert page.status_code == 422 and 'name="revision"' not in page.text
    _, form = _native_confirm_form(staff, path, selection)
    with SessionLocal() as db, db.begin():
        initial_payments = db.scalars(select(Payment.id)).all()
        rule = db.scalars(select(ResourceBundlePriceRule).where(
            ResourceBundlePriceRule.resource_id == matrix[0],
            ResourceBundlePriceRule.valid_from == "2036-01-01")).one()
        rule.amount_cents += 1
    denied = staff.post(path, data=form)
    assert denied.status_code == 409 and 'name="revision"' not in denied.text
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBooking.id).where(ResourceBooking.resource_id == matrix[0])) is None
        assert db.scalars(select(Payment.id)).all() == initial_payments


def test_period_rechecks_conflict_on_a_following_day(matrix):
    staff, path, selection = period(matrix)
    _, form = _native_confirm_form(staff, path, selection)
    _, conflict = _native_confirm_form(staff, path, selection | {
        "am": selection["bis"], "bis": "", "folge_nutzung": "", "usage": selection["folge_nutzung"],
        "room_key": selection["room_key"],
    })
    assert staff.post(path, data=conflict).status_code == 303
    denied = staff.post(path, data=form)
    assert denied.status_code == 409 and 'name="revision"' not in denied.text
    with SessionLocal() as db:
        b = db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id == matrix[0])).one()
        assert b.status == "requested"
        assert b.total_cents == 11406


def _saved_period(matrix):
    staff, path, selection = period(matrix)
    _, form = _native_confirm_form(staff, path, selection)
    response = staff.post(path, data=form)
    assert response.status_code == 303
    detail = response.headers["location"]
    return staff, detail, int(detail.rsplit("/", 1)[-1])


def test_native_period_admin_paths_never_settle_and_can_discard(matrix, monkeypatch):
    staff, detail, bid = _saved_period(matrix)
    for func in ("_mail", "_staff_mail", "_finalize", "new_payment", "sync_dms"):
        monkeypatch.setattr(resources, func, lambda *a, **k: pytest.fail("A period draft cannot settle or notify its contact"))
    page = staff.get(detail)
    csrf = csrf_of(page.text)
    assert "Interner Mehrtagesentwurf" in page.text and "Entwurf verwerfen" in page.text
    for forbidden in ('name="accept" value="1"', "Link der buchenden Person", "Bestätigung (PDF)"):
        assert forbidden not in page.text
    with SessionLocal() as db:
        token = db.get(ResourceBooking, bid).token
    for suffix in ("", "/pdf", "/confirm/unusable"):
        assert staff.get(f"/r/b/{token}{suffix}").status_code == 404
    assert staff.post(f"/r/b/{token}/cancel", data={"csrf": csrf}).status_code == 404
    assert staff.get(detail + "/pdf").status_code == 409
    assert staff.post(detail + "/edit", data={"csrf": csrf}).status_code == 409
    assert staff.post(detail + "/move", data={"csrf": csrf, "date": "2036-01-21"}).status_code == 409
    assert staff.post(detail + "/cancel", data={"csrf": csrf}).status_code == 409
    for _ in range(2):
        single = staff.post(detail + "/decide", data={"csrf": csrf, "accept": "1"}, follow_redirects=True)
        assert "kann nicht bestätigt oder abgerechnet werden" in single.text
        assert "Zahlungsaufforderung sind unterwegs" not in single.text
        bulk = staff.post("/resources/bookings/bulk", data={"csrf": csrf, "action": "accept", "ids": [str(bid), str(bid)]},
                          follow_redirects=True)
        assert "interne Mehrtagesentwürfe nicht bestätigt" in bulk.text
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert b.status == resources.PRICE_DRAFT and b.decided_at is None
        assert resources.payments_of(db, b) == []
    first = staff.post(detail + "/decide", data={"csrf": csrf, "accept": "0", "message": "Intern"},
                       follow_redirects=True)
    assert "Interner Mehrtagesentwurf verworfen" in first.text
    repeated = staff.post(detail + "/decide", data={"csrf": csrf, "accept": "0", "message": "Nicht speichern"},
                          follow_redirects=True)
    assert "bereits abgeschlossen" in repeated.text
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert b.status == resources.PRICE_DISCARDED and b.message == "Intern"
        assert resources.payments_of(db, b) == []


def test_native_period_acceptance_blocked_for_two_stale_decision_snapshots(matrix):
    from app.db import User

    _, _, bid = _saved_period(matrix)
    with SessionLocal() as first, SessionLocal() as second:
        before_one, before_two = first.get(ResourceBooking, bid), second.get(ResourceBooking, bid)
        reviewer_one = first.scalar(select(User).where(User.active.is_(True)).limit(1))
        reviewer_two = second.get(User, reviewer_one.id)
        assert before_one.status == before_two.status == resources.PRICE_DRAFT
        assert before_one.payment_id is before_two.payment_id is None
        assert before_one.deposit_payment_id is before_two.deposit_payment_id is None
        assert not resources.decide(first, before_one, reviewer_one, True)
        first.commit()
        assert not resources.decide(second, before_two, reviewer_two, True)
        second.commit()
        verify = first.get(ResourceBooking, bid)
        assert resources.payments_of(first, verify) == []
        assert verify.status == resources.PRICE_DRAFT


def test_native_period_bulk_reject_is_idempotent(matrix, monkeypatch):
    staff, detail, bid = _saved_period(matrix)
    csrf = csrf_of(staff.get(detail).text)
    calls = []
    real_release = resources.release

    def audit_release(db, b):
        calls.append(b.id)
        return real_release(db, b)

    monkeypatch.setattr(resources, "release", audit_release)
    for _ in range(2):
        response = staff.post("/resources/bookings/bulk",
                              data={"csrf": csrf, "action": "reject", "ids": [str(bid), str(bid)]})
        assert response.status_code == 303
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert b.status == resources.PRICE_DISCARDED
        assert resources.payments_of(db, b) == []
    assert calls == []


def test_unpayable_period_total_is_documented_not_clamped_or_charged(matrix):
    from app.payments import MAX_CENTS

    staff, path, selection = period(matrix)
    with SessionLocal() as db, db.begin():
        bfr = db.get(Resource, matrix[0])
        bfr.extras.append(ResourceExtra(name="Synthetische Pflichtleistung", price_cents=MAX_CENTS // 2,
                                        per="day", mandatory=True))
    _, form = _native_confirm_form(staff, path, selection)
    saved = staff.post(path, data=form, follow_redirects=False)
    assert saved.status_code == 303
    detail = saved.headers["location"]
    csrf = csrf_of(staff.get(detail).text)
    response = staff.post(detail + "/decide", data={"csrf": csrf, "accept": "1"}, follow_redirects=True)
    assert "kann nicht bestätigt oder abgerechnet werden" in response.text
    with SessionLocal() as db:
        b = db.get(ResourceBooking, int(detail.rsplit("/", 1)[-1]))
        assert b.total_cents - b.deposit_cents > MAX_CENTS and not b.payment_id and not b.deposit_payment_id
        assert resources.payments_of(db, b) == []


def test_period_draft_never_occupies_slots_feeds_or_handover(matrix, monkeypatch):
    from datetime import datetime, timezone

    from app import routes_resources_public
    from app.db import ResourceCalendar, User

    staff, detail, bid = _saved_period(matrix)
    with SessionLocal.begin() as db:
        b = db.get(ResourceBooking, bid)
        b.resource.public = True
        b.name = "Nebenwirkungsprobe vertraulich"
        b.email = "synthetic-draft@example.test"
        slug, rid = b.resource.slug, b.resource_id
        evidence = db.scalars(select(ResourceBookingRentReview).where(ResourceBookingRentReview.booking_id == bid)).first()
        owner = db.get(User, evidence.actor_id)
        owner_id = owner.id
        db.add(ResourceCalendar(name="Test Vollzugriff", token="cal-native-draft-full", resource_ids=str(rid),
                                level="full", tentative=True, created_by_id=owner.id))
    now = datetime(2035, 12, 30, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(routes_resources_public, "utcnow", lambda: now)
    params = {"start": "2035-12-29", "end": "2036-01-03"}
    assert staff.get(f"/r/{slug}/busy.json", params=params).json() == []
    result = staff.get("/r/cal/cal-native-draft-full.ics")
    assert result.status_code == 200 and result.text.startswith("BEGIN:VCALENDAR")
    assert all(x not in result.text for x in ("VEVENT", "Nebenwirkungsprobe", "synthetic-draft"))
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert not resources.conflicts(db, b.resource, resources.unit_ids(b), b.starts_at, b.ends_at)
        assert resources.calendar_events(db, [b.resource], b.starts_at, b.ends_at, "full") == []
        assert resources.booking_counts(db, [rid])["requested"] == []
        assert all(t["booking"].id != bid for t in resources.booking_tasks(db, db.get(User, owner_id)))
        with pytest.raises(ValueError):
            resources.record_handover(db, b, "Admin", "back", {"deposit_defer": "1"})
        with pytest.raises(ValueError):
            resources.release_deposit(db, b, db.scalar(select(User).limit(1)))
        with pytest.raises(ValueError):
            resources.protocol_pdf(db, b)
        assert not resources.handover(b)
        assert resources.new_payment(db, [b]) is None
        assert resources.sync_dms(db, b) is None
    page = staff.get(detail)
    csrf = csrf_of(page.text)
    assert 'id="uebergabe"' not in page.text
    for route in ("handover", "deposit-release", "cancel"):
        denied = staff.post(detail + "/" + route, data={"csrf": csrf, "part": "back", "deposit_defer": "1"})
        assert denied.status_code == 409
    assert staff.get(detail + "/protokoll.pdf").status_code == 409
    assert "Nebenwirkungsprobe" not in staff.get("/resources/bookings?status=all&when=all").text
    assert "Nebenwirkungsprobe" in staff.get("/resources/bookings?status=price_draft&when=all").text

    # A real booking can use the same span and appears in both calendars.
    with SessionLocal.begin() as db:
        b = db.get(ResourceBooking, bid)
        q = resources.quote(db, b.resource, resources.FormData(mode="day", date_from="2035-12-30", date_to="2036-01-01"),
                            staff=True)
        assert q["ok"], q["errors"]
        real = resources.create(db, b.resource, q, {"name": "Echte Vergleichsbuchung", "title": "Buchung Vergleich"},
                                {}, internal=True)
        db.flush()
        assert real.status == "confirmed"
    assert staff.get(f"/r/{slug}/busy.json", params=params).json()
    full = staff.get("/r/cal/cal-native-draft-full.ics").text
    assert "Buchung Vergleich" in full and "Nebenwirkungsprobe" not in full
    with SessionLocal() as db:
        assert db.get(ResourceBooking, bid).status == resources.PRICE_DRAFT
    # View-only resource access must not disclose draft data or its files.
    orig_level = resources.level
    monkeypatch.setattr(resources, "level", lambda db, user, res:
                        min(2, orig_level(db, user, res)) if res and res.id == rid else orig_level(db, user, res))
    assert staff.get(detail).status_code == 404
    assert "Nebenwirkungsprobe" not in staff.get("/resources/bookings?status=price_draft&when=all").text


def test_public_rule_price_candidate_uses_the_same_exact_period_plan(matrix):
    from app import resource_price_rules as rules

    _, _, selection = period(matrix)
    with SessionLocal.begin() as db:
        res = db.get(Resource, matrix[0])
        res.mode = "request"
        res.online_price_review = True
        res.max_advance_days = 5000
        internal = rules.quote_native_request(db, res, selection, 1)
        public = rules.quote_rule_booking(db, res, selection)
        assert public["lines"] == internal["lines"]
        assert public["day_proof"] == internal["day_proof"]
        assert public["total"] == 37695 and public["deposit"] == 1500
        assert public["room_key"] == selection["room_key"]
        for invalid in ({"units": list(map(str, matrix[3]))}, {"mode": "hour"},
                        {"action": "add"}, {"folge_nutzung": ""}, {"room_key": "missing"},
                        {"tariff_id": str(matrix[-1])}, {"persons": "100001"}):
            with pytest.raises(ValueError):
                rules.quote_rule_booking(db, res, selection | invalid)
        res.max_advance_days = 1
        with pytest.raises(ValueError, match="im Voraus"):
            rules.quote_rule_booking(db, res, selection)
        res.max_advance_days = 5000
        row = db.scalars(select(ResourceBundlePriceRule).where(
            ResourceBundlePriceRule.resource_id == res.id,
            ResourceBundlePriceRule.valid_from == "2036-01-01")).one()
        row.amount_cents += 1
        db.flush()
        renewed = rules.quote_rule_booking(db, res, selection)
        assert renewed["total"] == public["total"] + 1 and renewed["revision"] != public["revision"]
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == res.id)) is None
