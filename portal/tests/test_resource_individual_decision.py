import json
import re
import pytest
from app import resource_price_rules as rules, resources
from app.db import LawText, Resource, ResourceBooking, SessionLocal
from app.resource_price_rules import ResourcePriceRule
from sqlalchemy import select
from conftest import client, csrf_of
from test_resource_price_rules import matrix, session, _native_request_setup


def configure(matrix, allow_free=False):
    _, path, selection = _native_request_setup(matrix)
    staff, url, data = session(matrix)
    fields = data | {
        "state": "individual",
        "amount": "",
        "usage": "Einzelfall",
        "individual_authority": "Zuständiger Ausschuss",
        "individual_terms": "Entscheidung nach dokumentierten Einnahmen und Anlass.",
        "individual_allow_free": "1" if allow_free else "",
    }
    assert staff.post(url, data=fields).status_code == 303
    selection |= {
        "usage": "Einzelfall",
        "room_key": "all",
        "tariff_id": data["tariff_id"],
    }
    with SessionLocal.begin() as db:
        res = db.get(Resource, matrix[0])
        res.price_rule_mode = "rules"
        res.online_price_review = True
        res.max_advance_days = 5000
        row = db.scalars(
            select(ResourcePriceRule).where(
                ResourcePriceRule.resource_id == res.id,
                ResourcePriceRule.usage == "Einzelfall",
            )
        ).one()
        assert row.state == "manual" and row.amount_cents is None
    return staff, path, selection


def decision():
    return {
        "decision_state": "fixed",
        "decision_amount": "77,50",
        "decision_reference": "Beschluss ABC/1",
        "decision_authority": "Zuständiger Ausschuss",
        "decision_reason": "Synthetische Prüfung der Fallvoraussetzungen",
    }


def preview(staff, path, selection, raw):
    initial = staff.get(path, params=selection)
    assert (
        initial.status_code == 200
        and "Belegte Einzelfallentscheidung dokumentieren" in initial.text
    )
    assert 'name="revision"' not in initial.text
    return staff.post(
        path + "/pruefen", data=selection | raw | {"csrf": csrf_of(initial.text)}
    )


def confirmed_payload(staff, path, selection, raw):
    checked = preview(staff, path, selection, raw)
    assert checked.status_code == 200, checked.text[-3000:]
    revision = re.search(r'name="revision" value="([a-f0-9]{64})"', checked.text)
    assert revision and "Beschluss ABC/1" in checked.text
    return (
        selection
        | raw
        | {
            "revision": revision[1],
            "csrf": csrf_of(checked.text),
            "name": "Fiktiver Nutzer",
        }
    )


def test_staff_individual_decision_required_and_bound_to_actor(matrix, monkeypatch):
    staff, path, selection = configure(matrix)
    wrong = preview(
        staff, path, selection, decision() | {"decision_authority": "Andere Stelle"}
    )
    assert wrong.status_code == 422 and "Entscheidungsstelle" in wrong.text
    free = preview(
        staff,
        path,
        selection,
        decision() | {"decision_state": "free", "decision_amount": ""},
    )
    assert free.status_code == 422 and "nicht zulässig" in free.text
    raw = decision()
    form = confirmed_payload(staff, path, selection, raw)
    assert (
        staff.post(
            path,
            data=form | {"decision_reason": "Andere Begründung bei gleichem Betrag"},
        ).status_code
        == 409
    )
    assert (
        staff.post(
            path, data={k: v for k, v in form.items() if not k.startswith("decision_")}
        ).status_code
        == 409
    )
    response = staff.post(path, data=form)
    assert response.status_code == 303
    bid = int(response.headers["location"].rsplit("/", 1)[1])
    with SessionLocal.begin() as db:
        b = db.get(ResourceBooking, bid)
        assert b.status == "requested" and not b.payment_id
        assert (
            sum(x["cents"] for x in resources.lines_of(b) if x["kind"] == "rent")
            == 7750
        )
        evidence = json.loads(b.individual_evidence_json)
        assert evidence["decision"]["reference"] == raw["decision_reference"]
        assert evidence["decision"]["actor_id"] > 0
        assert rules.native_rule_evidence_current(db, b)
        evidence["decision"]["reference"] = "Anderer Beleg"
        b.individual_evidence_json = json.dumps(evidence)
    monkeypatch.setattr(
        resources,
        "_finalize",
        lambda *a: pytest.fail("Manipulation must block settlement"),
    )
    assert (
        staff.post(
            response.headers["location"] + "/decide",
            data={
                "csrf": csrf_of(staff.get(response.headers["location"]).text),
                "accept": "1",
            },
        ).status_code
        == 303
    )
    with SessionLocal() as db:
        assert db.get(ResourceBooking, bid).status == "requested"


def test_public_direct_quote_never_sets_individual_price(matrix):
    staff, path, selection = configure(matrix)
    slug = matrix[1]
    with client() as c:
        page = c.get(f"/r/{slug}")
        form = selection | {"csrf": csrf_of(page.text), "action": "preview"}
        result = c.post(f"/r/{slug}/quote", data=form)
        assert result.status_code == 422 and "total" not in result.json()
        assert "individuelles Preisangebot" in result.json()["errors"][0]
        forged = c.post(f"/r/{slug}/book", data=form | decision())
        assert forged.status_code == 422 and "Verwaltung vorbehalten" in forged.text
    with SessionLocal() as db:
        assert (
            db.scalar(
                select(ResourceBooking).where(ResourceBooking.resource_id == matrix[0])
            )
            is None
        )


def test_explicit_free_and_source_change_before_save(matrix):
    staff, path, selection = configure(matrix, allow_free=True)
    raw = decision() | {"decision_state": "free", "decision_amount": ""}
    form = confirmed_payload(staff, path, selection, raw)
    with SessionLocal.begin() as db:
        db.get(LawText, matrix[2]).body_md += "\nNeue Rechtsgrundlage"
    assert staff.post(path, data=form).status_code == 409
    with SessionLocal() as db:
        assert (
            db.scalar(
                select(ResourceBooking).where(ResourceBooking.resource_id == matrix[0])
            )
            is None
        )
