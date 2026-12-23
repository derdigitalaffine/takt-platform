import json
import pytest
from app import (
    resource_individual_requests as ind,
    resource_price_rules as rules,
    resources as rs,
)
from app.db import LawText, Resource, ResourceBooking, SessionLocal, User
from sqlalchemy import select
from test_resource_price_rules import matrix
from test_resource_individual_decision import configure, decision


def make_inquiry(matrix):
    staff, path, selection = configure(matrix)
    with SessionLocal.begin() as db:
        res = db.get(Resource, matrix[0])
        b = ind.create_inquiry(
            db,
            res,
            selection,
            {
                "name": "Fiktiver Nutzer",
                "email": "individual@example.org",
                "title": "Test",
                "persons": 2,
            },
            {},
        )
        return staff, b.id, b.confirm_code


def verify_and_offer(db, b):
    assert ind.verify_email(b, b.confirm_code)
    proposal, q = ind.prepare_offer(
        db, b, rules.policies.decision_from_form(decision(), 1), 1
    )
    offer, changed = ind.record_offer(
        db, b, proposal["decision"], 1, ind.draft_revision(proposal)
    )
    assert changed
    return offer, q


def test_individual_lifecycle_one_row_no_hold_or_forderung_before_accept(
    matrix, monkeypatch
):
    staff, bid, code = make_inquiry(matrix)
    calls = []
    monkeypatch.setattr(rs, "_finalize", lambda db, b: calls.append(b.id))
    with SessionLocal.begin() as db:
        b = db.get(ResourceBooking, bid)
        assert b.status == rs.INDIVIDUAL_UNVERIFIED and b.pricing_basis == "individual"
        assert b.total_cents == b.deposit_cents == 0 and json.loads(b.lines_json) == []
        assert not rs.conflicts(db, b.resource, rs.unit_ids(b), b.starts_at, b.ends_at)
        assert not rs.new_payment(db, [b]) and not rs.decide(
            db, b, db.get(User, 1), True
        )
        with pytest.raises(ValueError, match="E-Mail"):
            ind.prepare_offer(
                db, b, rules.policies.decision_from_form(decision(), 1), 1
            )
        assert not ind.verify_email(b, "not-correct")
        offer, q = verify_and_offer(db, b)
        assert (
            b.status == rs.INDIVIDUAL_OFFERED
            and b.total_cents == 0
            and not b.payment_id
        )
        assert offer["draft"]["snapshot"]["total"] == q["total"]
        assert not rs.conflicts(db, b.resource, rs.unit_ids(b), b.starts_at, b.ends_at)
        assert not rs.new_payment(db, [b]) and not rs.decide(
            db, b, db.get(User, 1), True
        )
        with pytest.raises(ValueError):
            ind.accept_offer(db, b, "x" * 64)
        ind.accept_offer(db, b, offer["digest"])
        assert (
            b.status == "requested"
            and b.pricing_basis == "rules"
            and b.total_cents == q["total"]
        )
        assert b.deposit_cents == q["deposit"] and not b.payment_id
        assert rules.public_rule_evidence_current(db, b)
        assert (
            len(
                db.scalars(
                    select(ResourceBooking).where(
                        ResourceBooking.resource_id == matrix[0]
                    )
                ).all()
            )
            == 1
        )
        assert rs.decide(db, b, db.get(User, 1), True)
    assert calls == [bid]


def test_stale_price_offer_cannot_be_accepted_or_reused(matrix):
    _, bid, _ = make_inquiry(matrix)
    with SessionLocal.begin() as db:
        b = db.get(ResourceBooking, bid)
        offer, _ = verify_and_offer(db, b)
        new_raw = decision() | {"decision_reference": "Anderer Beleg, gleicher Preis"}
        new_decision = rules.policies.decision_from_form(new_raw, 1)
        draft, _ = ind.prepare_offer(db, b, new_decision, 1)
        latest, changed = ind.record_offer(
            db, b, new_decision, 1, ind.draft_revision(draft)
        )
        assert changed and offer["digest"] != latest["digest"]
        with pytest.raises(ValueError):
            ind.accept_offer(db, b, offer["digest"])
        db.get(LawText, matrix[2]).body_md += "\nNeue Rechtsgrundlage"
        db.flush()
        with pytest.raises(ValueError):
            ind.accept_offer(db, b, latest["digest"])
        assert (
            b.status == rs.INDIVIDUAL_OFFERED
            and b.total_cents == 0
            and not b.payment_id
        )


def test_individual_acceptance_missing_digest_blocks_final_decision(
    matrix, monkeypatch
):
    _, bid, _ = make_inquiry(matrix)
    monkeypatch.setattr(
        rs,
        "_finalize",
        lambda *a: pytest.fail("Unbelegte Annahme darf nicht abrechnen"),
    )
    with SessionLocal.begin() as db:
        b = db.get(ResourceBooking, bid)
        offer, _ = verify_and_offer(db, b)
        ind.accept_offer(db, b, offer["digest"])
        b.individual_acceptance_json = "{}"
        assert not rules.public_rule_evidence_current(db, b)
        assert not rs.decide(db, b, db.get(User, 1), True)
        assert not b.payment_id and b.status == "requested"


def test_public_http_individual_offer_full_lifecycle_and_no_private_details(
    matrix, monkeypatch
):
    import re
    from app import notify
    from conftest import client, csrf_of, settings
    from test_resources import mails
    from app import res_admin
    import csv, io

    staff, path, selection = configure(matrix)
    settings(smtp_host="smtp.example.org", mail_from="portal@example.org")
    monkeypatch.setattr(notify, "process_queue", lambda *a, **k: 0)
    rid, slug = matrix[:2]
    endpoint = f"/r/{slug}/einzelfallanfrage"
    email = "individual-http@example.org"
    with client() as c:
        home = c.get(f"/r/{slug}")
        assert endpoint in home.text
        form_page = c.get(endpoint)
        assert form_page.status_code == 200 and "unverbindlich" in form_page.text
        assert (
            'name="price_choice"' not in form_page.text
            and 'name="bis"' not in form_page.text
        )
        values = selection | {
            "name": "Fiktiver Nutzer",
            "title": "Test",
            "email": email,
            "request_offer": "1",
            "csrf": csrf_of(form_page.text),
        }
        submitted = c.post(endpoint, data=values)
        assert submitted.status_code == 303
        status_url = submitted.headers["location"]
        assert status_url.startswith("/r/i/")
        assert c.post(endpoint, data=values).headers["location"] == status_url
        assert len(mails(email, "res_individual_verify")) == 1
        token = status_url.rsplit("/", 1)[1]
        assert c.get("/r/b/" + token).status_code == 404
        unverified = c.get(status_url)
        assert (
            "Bitte bestätigen Sie Ihre E-Mail-Adresse" in unverified.text
            and "0,00 €" not in unverified.text
        )
        verify = re.search(
            r"/r/i/[^\s]+/confirm/[^\s]+", mails(email, "res_individual_verify")[0].body
        )[0]
        with SessionLocal() as db:
            b = db.scalars(
                select(ResourceBooking).where(ResourceBooking.resource_id == rid)
            ).one()
            bid = b.id
            assert b.status == rs.INDIVIDUAL_UNVERIFIED and b.total_cents == 0
            exported = list(
                csv.reader(
                    io.StringIO(
                        res_admin.bookings_csv([b], {rid: True}).lstrip("\ufeff")
                    ),
                    delimiter=";",
                )
            )
            assert exported[1][14:16] == ["", ""]
        staff_url = f"/resources/bookings/{bid}/einzelfallangebot"
        staff_page = staff.get(staff_url)
        assert (
            staff_page.status_code == 200 and "noch nicht bestätigt" in staff_page.text
        )
        raw = decision()
        assert (
            staff.post(
                staff_url + "/pruefen", data=raw | {"csrf": csrf_of(staff_page.text)}
            ).status_code
            == 422
        )
        verified = c.get(verify)
        assert verified.status_code == 303
        verified_url = verified.headers["location"]
        assert verified_url != status_url
        assert c.get(status_url).status_code == 404
        assert c.get(verify).headers["location"] == verified_url
        status_url = verified_url
        assert "Preisangebot angefragt" in c.get(status_url).text
        staff_page = staff.get(staff_url)
        assert "Einzelfallentscheidung dokumentieren" in staff_page.text
        checked = staff.post(
            staff_url + "/pruefen", data=raw | {"csrf": csrf_of(staff_page.text)}
        )
        assert checked.status_code == 200 and "Beschluss ABC/1" in checked.text
        revision = re.search(
            r'name="offer_revision" value="([a-f0-9]{64})"', checked.text
        )[1]
        send = raw | {
            "csrf": csrf_of(checked.text),
            "offer_revision": revision,
            "confirm_offer": "1",
        }
        assert (
            staff.post(
                staff_url + "/senden",
                data=send | {"decision_reason": "Andere Begründung"},
            ).status_code
            == 409
        )
        assert staff.post(staff_url + "/senden", data=send).status_code == 303
        assert staff.post(staff_url + "/senden", data=send).status_code == 303
        assert len(mails(email, "res_individual_offer")) == 1
        offered = c.get(status_url)
        assert (
            offered.status_code == 200 and "Preisangebot der Verwaltung" in offered.text
        )
        assert (
            raw["decision_reference"] not in offered.text
            and raw["decision_reason"] not in offered.text
        )
        assert "77,50" in offered.text
        accepted_rev = re.search(
            r'name="offer_revision" value="([a-f0-9]{64})"', offered.text
        )[1]
        accept_data = {
            "csrf": csrf_of(offered.text),
            "offer_revision": accepted_rev,
            "accept_price": "1",
        }
        with SessionLocal() as db:
            b = db.get(ResourceBooking, bid)
            assert (
                b.status == rs.INDIVIDUAL_OFFERED
                and b.total_cents == 0
                and b.payment_id is None
            )
            assert not rs.conflicts(
                db, b.resource, rs.unit_ids(b), b.starts_at, b.ends_at
            )
        assert (
            c.post(
                status_url + "/annehmen",
                data=accept_data | {"offer_revision": "0" * 64},
            ).status_code
            == 409
        )
        result = c.post(status_url + "/annehmen", data=accept_data)
        assert result.status_code == 303 and "/r/b/" in result.headers["location"]
        assert c.post(status_url + "/annehmen", data=accept_data).status_code == 303
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert b.status == "requested" and rules.public_rule_evidence_current(db, b)
        assert b.payment_id is None and b.deposit_payment_id is None
        assert (
            len(
                db.scalars(
                    select(ResourceBooking).where(ResourceBooking.resource_id == rid)
                ).all()
            )
            == 1
        )
    calls = []
    monkeypatch.setattr(rs, "_finalize", lambda db, b: calls.append(b.id))
    detail = staff.get(f"/resources/bookings/{bid}")
    assert detail.status_code == 200
    assert (
        staff.post(
            f"/resources/bookings/{bid}/decide",
            data={"csrf": csrf_of(detail.text), "accept": "1"},
        ).status_code
        == 303
    )
    assert calls == [bid]


def test_expiry_and_renewal_do_not_create_hold(matrix, monkeypatch):
    from datetime import timedelta
    from app.db import utcnow
    staff, bid, code = make_inquiry(matrix)
    with SessionLocal.begin() as db:
        b = db.get(ResourceBooking, bid)
        b.created_at = utcnow() - timedelta(hours=25)
        assert not ind.verify_email(b, code)
        assert ind.expire_inquiries(db, utcnow()) == 1
        assert b.status == rs.INDIVIDUAL_WITHDRAWN
        assert not b.payment_id and b.total_cents == 0


def test_expired_offer_can_be_renewed_without_hold(matrix):
    from datetime import timedelta
    from app.db import utcnow
    staff, bid, code = make_inquiry(matrix)
    with SessionLocal.begin() as db:
        b = db.get(ResourceBooking, bid)
        offer, q = verify_and_offer(db, b)
        # Simulated time just before the event, with an earlier offer expiry.
        offer["expires_at"] = (utcnow() - timedelta(seconds=1)).isoformat()
        b.individual_offer_json = json.dumps(offer)
        assert ind.expire_inquiries(db, utcnow()) == 1
        assert b.status == rs.INDIVIDUAL_INQUIRY
        assert not rs.conflicts(db, b.resource, rs.unit_ids(b), b.starts_at, b.ends_at)
        draft, q = ind.prepare_offer(db, b, rules.policies.decision_from_form(decision(), 1), 1)
        new, changed = ind.record_offer(db, b, draft["decision"], 1, ind.draft_revision(draft))
        assert changed and new["digest"] != offer["digest"]
        assert not b.payment_id


def test_other_booking_before_acceptance_blocks_offer_without_charge(matrix):
    _, bid, _ = make_inquiry(matrix)
    with SessionLocal.begin() as db:
        b = db.get(ResourceBooking, bid)
        offer, q = verify_and_offer(db, b)
        occupied = rs.create(db, b.resource, q, {"name":"Fiktiver Zweitnutzer", "title":"Belegter Raum", "persons":2}, {}, internal=True)
        assert occupied.status == "confirmed"
        assert rs.conflicts(db, b.resource, rs.unit_ids(b), b.starts_at, b.ends_at)
        with pytest.raises(ValueError):
            ind.accept_offer(db, b, offer["digest"])
        assert b.status == rs.INDIVIDUAL_OFFERED
        assert b.total_cents == 0 and not b.payment_id
