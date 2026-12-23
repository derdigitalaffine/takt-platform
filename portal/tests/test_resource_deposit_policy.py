import json
import pytest
from sqlalchemy import select

from app import (
    resource_price_rules as rules,
    resource_rule_policies as policies,
    resources,
)
from app.db import Resource, ResourceBooking, SessionLocal
from app.resource_price_rules import ResourcePriceRule
from test_resource_price_rules import (
    matrix,
    session,
    _native_request_setup,
    _native_confirm_form,
)
from conftest import csrf_of


def deposit_fields():
    return {
        "deposit_from_1": "2030-01-01",
        "deposit_until_1": "2036-01-01",
        "deposit_kind_1": "fixed",
        "deposit_value_1": "33,00",
        "deposit_locator_1": "Kaution § 4 Abs. 1",
        "deposit_from_2": "2036-01-01",
        "deposit_until_2": "2040-01-01",
        "deposit_kind_2": "percent",
        "deposit_value_2": "50",
        "deposit_locator_2": "Kaution § 4 Abs. 2",
    }


def test_deposit_on_first_day_separate_from_rent_and_optional_costs(matrix):
    _native_request_setup(matrix)
    staff, url, data = session(matrix)
    payload = data | {"usage": "Kautionsfall", "amount": "101,01"} | deposit_fields()
    assert staff.post(url, data=payload).status_code == 303
    with SessionLocal.begin() as db:
        res = db.get(Resource, matrix[0])
        res.mode = "request"
        res.max_advance_days = 5000
        res.max_days = 3
        row = db.scalars(
            select(ResourcePriceRule).where(
                ResourcePriceRule.resource_id == res.id,
                ResourcePriceRule.usage == "Kautionsfall",
            )
        ).one()
        assert row.state == "manual" and row.amount_cents is None
        values = {
            "room_key": "all",
            "tariff_id": data["tariff_id"],
            "usage": "Kautionsfall",
            "am": "2035-12-31",
            "bis": "2036-01-01",
            "folge_nutzung": "Kautionsfall",
            "persons": "1",
        }
        q = rules.quote_rule_booking(db, res, values)
        native = rules.quote_native_request(db, res, values, 1)
        assert q["lines"] == native["lines"] and q["rent_cents"] == 20202
        assert (
            q["deposit"] == 3300
            and q["deposit_proof"]["selected"]["source_locator"] == "Kaution § 4 Abs. 1"
        )
        assert len([ln for ln in q["lines"] if ln["kind"] == "deposit"]) == 1
        values |= {"am": "2036-01-01", "bis": "2036-01-02"}
        q = rules.quote_rule_booking(db, res, values)
        assert q["deposit"] == 10101 and q["deposit_proof"]["rent_basis_cents"] == 20202
        single = values | {"bis": "2036-01-01", "folge_nutzung": ""}
        assert rules.quote_rule_booking(db, res, single)["deposit"] == 5051
        assert rules.quote_native_request(db, res, single, 1)["deposit"] == 5051


@pytest.mark.parametrize("kind,value", [("free", ""), ("manual", "")])
def test_explicit_no_deposit_or_manual_never_uses_legacy_amount(matrix, kind, value):
    _native_request_setup(matrix)
    staff, url, data = session(matrix)
    payload = (
        data
        | {"usage": "Kaution", "amount": "30,00"}
        | deposit_fields()
        | {"deposit_kind_1": kind, "deposit_value_1": value}
    )
    assert staff.post(url, data=payload).status_code == 303
    with SessionLocal.begin() as db:
        res = db.get(Resource, matrix[0])
        res.mode = "request"
        res.max_advance_days = 5000
        values = {
            "room_key": "all",
            "tariff_id": data["tariff_id"],
            "usage": "Kaution",
            "am": "2035-12-20",
            "persons": "1",
        }
        if kind == "free":
            q = rules.quote_rule_booking(db, res, values)
            assert (
                q["deposit"] == 0 and q["deposit_proof"]["selected"]["kind"] == "free"
            )
            assert not [x for x in q["lines"] if x["kind"] == "deposit"]
        else:
            with pytest.raises(ValueError, match="Kaution"):
                rules.quote_rule_booking(db, res, values)


@pytest.mark.parametrize(
    "changes",
    [
        {"deposit_from_2": "2035-12-31"},
        {"deposit_from_1": "2029-01-01"},
        {"deposit_until_2": "2041-01-01"},
        {"deposit_value_2": "-2"},
        {"deposit_value_2": "1001"},
        {"deposit_locator_1": ""},
    ],
)
def test_invalid_deposit_schedule_rejected(changes):
    with pytest.raises(ValueError):
        policies.deposit_from_form(
            deposit_fields() | changes, "2030-01-01", "2040-01-01"
        )


def test_internal_deposit_evidence_preserved_and_binding(matrix, monkeypatch):
    staff, path, selection = _native_request_setup(matrix)
    staff, url, data = session(matrix)
    assert (
        staff.post(
            url, data=data | {"usage": "Kautionsfall"} | deposit_fields()
        ).status_code
        == 303
    )
    selection |= {
        "usage": "Kautionsfall",
        "room_key": "all",
        "tariff_id": data["tariff_id"],
    }
    page, form = _native_confirm_form(staff, path, selection)
    assert "Kaution § 4 Abs. 1" in page.text
    result = staff.post(path, data=form)
    assert result.status_code == 303
    bid = int(result.headers["location"].rsplit("/", 1)[1])
    with SessionLocal.begin() as db:
        b = db.get(ResourceBooking, bid)
        assert b.deposit_cents == 3300
        assert (
            json.loads(b.deposit_evidence_json)["selected"]["source_locator"]
            == "Kaution § 4 Abs. 1"
        )
        assert rules.native_rule_evidence_current(db, b)
        evidence = json.loads(b.deposit_evidence_json)
        evidence["selected"]["source_locator"] = "Manipuliert"
        b.deposit_evidence_json = json.dumps(evidence)
    monkeypatch.setattr(
        resources,
        "_finalize",
        lambda *a: pytest.fail("Manipulation must block settlement"),
    )
    assert (
        staff.post(
            result.headers["location"] + "/decide",
            data={
                "csrf": csrf_of(staff.get(result.headers["location"]).text),
                "accept": "1",
            },
        ).status_code
        == 303
    )
    with SessionLocal() as db:
        assert db.get(ResourceBooking, bid).status == "requested"


def test_public_deposit_revision_binds_fundstelle_and_amount(matrix, monkeypatch):
    from app import notify
    from test_resource_rule_public import setup_public, revisions
    from test_resources import confirm_link
    from conftest import client, settings

    staff, url, data = session(matrix)
    setup_public(matrix)
    settings(smtp_host="smtp.example.org", mail_from="portal@example.org")
    monkeypatch.setattr(notify, "process_queue", lambda *a, **k: 0)
    assert (
        staff.post(
            url, data=data | {"usage": "Kautionsfall"} | deposit_fields()
        ).status_code
        == 303
    )
    rid, slug = matrix[:2]
    with client() as c:
        page = c.get(f"/r/{slug}")
        form = {
            "csrf": csrf_of(page.text),
            "room_key": "all",
            "tariff_id": data["tariff_id"],
            "usage": "Kautionsfall",
            "am": "2035-09-11",
            "persons": "2",
            "action": "preview",
        }
        checked = c.post(f"/r/{slug}/book", data=form)
        assert (
            checked.status_code == 200
            and "Kaution § 4 Abs. 1" in checked.text
            and "33,00" in checked.text
        )
        submit = (
            form
            | revisions(checked.text)
            | {
                "name": "Synthetische Anfrage",
                "title": "Fest",
                "email": "deposit-test@example.org",
                "action": "book",
                "accept_price": "1",
                "terms": "1",
            }
        )
        assert c.post(f"/r/{slug}/book", data=submit).status_code == 303
        assert c.get(confirm_link(submit["email"])).status_code == 303
    with SessionLocal.begin() as db:
        b = db.scalars(
            select(ResourceBooking).where(ResourceBooking.resource_id == rid)
        ).one()
        bid = b.id
        assert b.deposit_cents == 3300 and rules.public_rule_evidence_current(db, b)
        assert (
            json.loads(b.deposit_evidence_json)["selected"]["source_locator"]
            == "Kaution § 4 Abs. 1"
        )
        row = db.scalars(
            select(ResourcePriceRule).where(
                ResourcePriceRule.resource_id == rid,
                ResourcePriceRule.usage == "Kautionsfall",
            )
        ).one()
        current = json.loads(row.policy_json)
        current["deposit_schedule"][0]["source_locator"] = (
            "Abweichende Fundstelle bei gleichem Betrag"
        )
        row.policy_json = json.dumps(current)
    monkeypatch.setattr(
        resources,
        "_finalize",
        lambda *a: pytest.fail("Stale deposit source must not settle"),
    )
    assert (
        staff.post(
            f"/resources/bookings/{bid}/decide",
            data={
                "csrf": csrf_of(staff.get(f"/resources/bookings/{bid}").text),
                "accept": "1",
            },
        ).status_code
        == 303
    )
    with SessionLocal() as db:
        assert db.get(ResourceBooking, bid).status == "requested"


def test_event_deposit_percent_applies_to_event_rent_only(matrix):
    _native_request_setup(matrix)
    staff, url, data = session(matrix)
    assert (
        staff.post(
            url,
            data=data
            | {"usage": "Kautionsfest", "state": "event_person", "amount": "2,50"}
            | deposit_fields(),
        ).status_code
        == 303
    )
    with SessionLocal.begin() as db:
        res = db.get(Resource, matrix[0])
        res.mode = "request"
        res.max_advance_days = 5000
        q = rules.quote_rule_booking(
            db,
            res,
            {
                "room_key": "all",
                "tariff_id": data["tariff_id"],
                "usage": "Kautionsfest",
                "am": "2036-02-01",
                "bis": "2036-02-02",
                "folge_nutzung": "Kautionsfest",
                "persons": "17",
            },
        )
        assert q["rent_cents"] == 4250 and q["deposit"] == 2125
        assert q["deposit_proof"]["rent_basis_cents"] == 4250


def test_season_deposit_editor_round_trip(matrix):
    from test_resource_season_intervals import fields

    staff, url, data = session(matrix)
    assert staff.post(url, data=data | fields() | deposit_fields()).status_code == 303
    with SessionLocal() as db:
        row = db.scalars(
            select(ResourcePriceRule).where(ResourcePriceRule.resource_id == matrix[0])
        ).one()
        raw = row.policy_json
        rid = row.id
        shown = policies.form_values(raw)
        assert (
            shown["season_amount_1"] == "120,05" and shown["deposit_value_1"] == "33,00"
        )
        assert shown["policy_revision"] == policies.digest(raw)
    assert (
        staff.post(
            url, data=data | shown | {"rule_id": str(rid), "deposit_value_1": "34,00"}
        ).status_code
        == 303
    )
    with SessionLocal() as db:
        updated = json.loads(db.get(ResourcePriceRule, rid).policy_json)
        assert (
            updated["deposit_schedule"][0]["value"] == 3400
            and updated["rows"][0]["amount_cents"] == 12005
        )
