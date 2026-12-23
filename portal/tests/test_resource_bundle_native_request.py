import json

import pytest
from sqlalchemy import select

from app import resources
from app.db import LawText, Payment, ResourceBooking, SessionLocal
from app.resource_price_rules import ResourceBookingRentReview
from app.resource_room_bundles import ResourceRoomBundle
from conftest import client, csrf_of
from test_resource_price_rules import matrix, session, _native_request_setup, _native_confirm_form


def configure(matrix):
    staff, request_url, choice = _native_request_setup(matrix)
    _, _, data = session(matrix)
    rid, slug, law_id, rooms, tariffs, *_ = matrix
    url = f"/resources/{rid}/raumbuendelpreise"
    payload = {key: value for key, value in data.items() if key != "room_key"}
    payload.update(rooms=list(map(str, rooms)), csrf=csrf_of(staff.get(url).text))
    assert staff.post(url, data=payload | {"amount": "177,34"}).status_code == 303
    with SessionLocal() as db:
        bundle = db.scalar(select(ResourceRoomBundle.id).where(ResourceRoomBundle.resource_id == rid))
    return staff, request_url, choice | {"tariff_id": str(tariffs[0]), "room_key": f"bundle:{bundle}"}


def test_staff_saves_exact_bundle_as_pending_with_native_components(matrix, monkeypatch):
    staff, url, selection = configure(matrix)
    rid, slug, law_id, rooms, tariffs, *_ = matrix
    for func in ("_mail", "_staff_mail", "_finalize", "new_payment", "sync_dms"):
        monkeypatch.setattr(resources, func, lambda *a, **k: pytest.fail("No settlement from a pending bundle request"))
    page, form = _native_confirm_form(staff, url, selection)
    assert "Raumbündel: Werkraum + Seminarraum" in page.text
    assert "Gesamt inklusive ggf. Kaution: 197,34" in page.text
    assert "177,34" in page.text and "Anlage A, Zeile 1" in page.text
    assert client().get(url).status_code == 303
    saved = staff.post(url, data=form)
    assert saved.status_code == 303
    detail = staff.get(saved.headers["location"])
    assert "Der geprüfte Buchungspreis ist dokumentiert" in detail.text
    assert staff.get(saved.headers["location"] + "/edit").status_code == 409
    assert staff.post(url, data=form).status_code == 409
    with SessionLocal() as db:
        booking = db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id == rid)).one()
        assert booking.status == "requested" and booking.internal and booking.decided_at is None
        assert booking.payment_id is None and booking.deposit_payment_id is None and not booking.email
        assert resources.unit_ids(booking) == set(rooms) and booking.unit_ids
        assert (booking.total_cents, booking.deposit_cents) == (19734, 1500)
        assert [(x["kind"], x["cents"]) for x in json.loads(booking.lines_json)] == [
            ("rent", 17734), ("extra", 500), ("deposit", 1500)]
        assert json.loads(booking.cancel_json)[0]["cents"] == 300
        evidence = db.scalars(select(ResourceBookingRentReview).where(
            ResourceBookingRentReview.booking_id == booking.id)).one()
        assert evidence.room_key == selection["room_key"] and evidence.amount_cents == 17734
        assert evidence.law_id == law_id and evidence.revision.startswith("native:")


def test_native_bundle_lacks_fallback_and_rechecks_when_source_changes(matrix):
    staff, url, selection = configure(matrix)
    rid, slug, law_id, rooms, tariffs, *_ = matrix
    page, form = _native_confirm_form(staff, url, selection)
    for changes in ({"tariff_id": str(tariffs[1])}, {"am": "2040-01-01"},
                    {"room_key": "bundle:9223372036854775808"}, {"room_key": selection["room_key"] + ",1"},
                    {"room_key": ",".join(map(str, rooms))}, {"usage": "Falscher Anlass"}):
        rejected = staff.get(url, params=selection | changes)
        assert rejected.status_code == 422 and 'name="revision"' not in rejected.text
    for key, amount in [("all", "132,00"), (str(rooms[0]), "106,00")]:
        result, _ = _native_confirm_form(staff, url, selection | {"room_key": key})
        assert f"Gesamt inklusive ggf. Kaution: {amount}" in result.text
    with SessionLocal() as db, db.begin():
        initial_payments = db.scalars(select(Payment.id)).all()
        db.get(LawText, law_id).internal = True
    blocked = staff.post(url, data=form)
    assert blocked.status_code == 409 and 'name="revision"' not in blocked.text
    assert "177,34" not in blocked.text and "Anlage A, Zeile 1" not in blocked.text
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBooking.id).where(ResourceBooking.resource_id == rid)) is None
        assert db.scalars(select(Payment.id)).all() == initial_payments


def test_exact_bundle_save_rechecks_all_member_availability_under_existing_lock(matrix):
    staff, url, selection = configure(matrix)
    rid, slug, law_id, rooms, tariffs, *_ = matrix
    _, form_bundle = _native_confirm_form(staff, url, selection)
    _, form_single = _native_confirm_form(staff, url, selection | {"room_key": str(rooms[0])})
    assert staff.post(url, data=form_single).status_code == 303
    blocked = staff.post(url, data=form_bundle)
    assert blocked.status_code == 409 and 'name="revision"' not in blocked.text
    with SessionLocal() as db:
        actual = db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id == rid)).one()
        assert actual.status == "requested" and resources.unit_ids(actual) == {rooms[0]}


def test_bundle_amount_zero_requires_explicit_free_rule(matrix):
    staff, url, selection = configure(matrix)
    _, _, data = session(matrix)
    rid, slug, law_id, rooms, tariffs, *_ = matrix
    price_url = f"/resources/{rid}/raumbuendelpreise"
    payload = {key: value for key, value in data.items() if key != "room_key"}
    payload.update(rooms=list(map(str, rooms)), csrf=csrf_of(staff.get(price_url).text),
                   tariff_id=str(tariffs[1]), state="free", amount="")
    assert staff.post(price_url, data=payload).status_code == 303
    page, form = _native_confirm_form(staff, url, selection | {"tariff_id": str(tariffs[1])})
    assert "Gesamt inklusive ggf. Kaution: 20,00" in page.text
    result = staff.post(url, data=form)
    assert result.status_code == 303
    with SessionLocal() as db:
        booking = db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id == rid)).one()
        lines = json.loads(booking.lines_json)
        assert [x["cents"] for x in lines if x["kind"] == "rent"] == [0]
        assert booking.total_cents == 2000 and booking.deposit_cents == 1500
    assert staff.get(result.headers["location"] + "/preispruefung").status_code == 404


def test_bundle_rechenprobe_uses_each_days_source_and_changes_no_booking(matrix):
    staff, _, selection = configure(matrix)
    _, _, data = session(matrix)
    rid, _, law_id, rooms, tariffs, *_ = matrix
    url = f"/resources/{rid}/raumbuendelpreise"
    payload = {key: value for key, value in data.items() if key != "room_key"}
    payload.update(rooms=list(map(str, rooms)), csrf=csrf_of(staff.get(url).text),
                   usage="Folgekurs", valid_from="2036-01-01", amount="24,60")
    assert staff.post(url, data=payload).status_code == 303
    params = {"bundle": selection["room_key"].split(":")[1], "tariff_id": str(tariffs[0]),
              "usage": data["usage"], "am": "2035-12-31", "bis": "2036-01-02", "folge_nutzung": "Folgekurs"}
    with SessionLocal() as db:
        initial_payments = db.scalars(select(Payment.id)).all()
    result = staff.get(url, params=params)
    outcome = result.text.split('id="bundle-probe-outcome"', 1)[1].split("</ul>", 1)[0]
    assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
    assert "Summe der geprüften Tagessätze: 226,54" in outcome
    assert outcome.count("/recht/test-gebuehren-matrix/p1") == 3
    assert 'datetime="2035-12-31"' in outcome and 'datetime="2036-01-02"' in outcome
    assert staff.get(url, params=params | {"folge_nutzung": ""}).status_code == 200
    assert "Bitte die Nutzungsart für die Folgetage ausdrücklich wählen" in staff.get(
        url, params=params | {"folge_nutzung": ""}).text
    missing = staff.get(url, params=params | {"folge_nutzung": "Nicht hinterlegt"}).text
    assert "Keine Summe: Mindestens ein Tag ist offen" in missing and "226,54" not in missing
    duplicate = staff.get(url, params=list(params.items()) + [("bis", "2036-01-03")])
    assert "genau ein Bündel" in duplicate.text and "226,54" not in duplicate.text
    with SessionLocal() as db, db.begin():
        db.get(LawText, law_id).internal = True
    stale = staff.get(url, params=params).text
    assert "Rechtsquelle erneut prüfen" in stale and "226,54" not in stale
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBooking.id).where(ResourceBooking.resource_id == rid)) is None
        assert db.scalars(select(Payment.id)).all() == initial_payments


@pytest.mark.parametrize("change", ["none","law","amount"])
def test_new_native_single_request_revalidates_before_settlement(matrix, monkeypatch, change):
    from app.resource_price_rules import ResourceBundlePriceRule
    staff,url,selection=configure(matrix)
    _,form=_native_confirm_form(staff,url,selection)
    result=staff.post(url,data=form)
    assert result.status_code==303
    link=result.headers["location"]
    bid=int(link.rsplit("/",1)[1])
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid)
        assert b.pricing_basis=="native_rules"
        if change=="law":
            db.get(LawText,matrix[2]).body_md+="\nGeänderte Grundlage"
        elif change=="amount":
            db.scalars(select(ResourceBundlePriceRule).where(ResourceBundlePriceRule.resource_id==matrix[0])).one().amount_cents+=1
    calls=[]
    monkeypatch.setattr(resources,"_finalize",lambda db,b:calls.append(b.id))
    assert staff.post(link+"/decide",data={"csrf":csrf_of(staff.get(link).text),"accept":"1"}).status_code==303
    with SessionLocal() as db:
        assert db.get(ResourceBooking,bid).status==("confirmed" if change=="none" else "requested")
    assert calls==([bid] if change=="none" else [])
