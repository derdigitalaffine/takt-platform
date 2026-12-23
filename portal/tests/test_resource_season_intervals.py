"""Recurring seasonal rule tests use synthetic prices and legal sources."""
import json
from datetime import date

import pytest
from sqlalchemy import select

from app import resource_rule_policies as policy, resource_price_rules as rules
from app.db import Resource, ResourceBooking, SessionLocal
from app.resource_price_rules import ResourcePriceRule, ResourceBundlePriceRule
from conftest import csrf_of
from test_resource_price_rules import matrix, session, _native_request_setup  # noqa:F401


def fields():
    return {"state":"season","amount":"","season_from_1":"04-01","season_until_1":"11-01",
            "season_state_1":"fixed","season_amount_1":"120,05","season_locator_1":"Anlage S Zeile 1",
            "season_from_2":"11-01","season_until_2":"04-01","season_state_2":"fixed",
            "season_amount_2":"90,07","season_locator_2":"Anlage S Zeile 2"}


@pytest.mark.parametrize("when,amount", [("2035-04-01",12005),("2035-10-31",12005),
                                           ("2035-11-01",9007),("2035-12-31",9007),
                                           ("2036-01-01",9007),("2036-02-29",9007),("2036-03-31",9007)])
def test_recurring_half_open_intervals(when, amount):
    configured=policy.load(policy.from_form(fields()))
    assert policy.on_date(configured,date.fromisoformat(when))["amount_cents"]==amount


@pytest.mark.parametrize("changes", [{"season_from_2":"10-31"},{"season_until_1":"02-29"},
    {"season_from_1":"04-31"},{"season_until_1":"04-01"},
    {"season_amount_1":"0"},{"season_amount_1":"-1"},{"season_locator_1":""},
    {"season_state_1":"free"},{"season_amount_2":"NaN"}])
def test_bad_intervals_and_amounts_fail_closed(changes):
    with pytest.raises(ValueError):
        policy.from_form(fields()|changes)


@pytest.mark.parametrize("bundle", [False, True])
def test_season_admin_and_actual_rule_quotes_share_selection(matrix,bundle):
    staff, _, selection = _native_request_setup(matrix)
    staff, url, data = session(matrix)
    rid,slug,_,rooms,tariffs,*_=matrix
    payload=data|fields()|{"usage":"Saison"}
    if bundle:
        url=f"/resources/{rid}/raumbuendelpreise"
        payload.pop("room_key")
        payload["rooms"]=list(map(str,rooms))
        payload["csrf"]=csrf_of(staff.get(url).text)
    response=staff.post(url,data=payload)
    assert response.status_code==303,response.text[:500]
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid)
        res.mode="request";res.price_rule_mode="rules";res.online_price_review=True;res.max_advance_days=5000
        res.max_days=3
        model=ResourceBundlePriceRule if bundle else ResourcePriceRule
        row=db.scalars(select(model).where(model.resource_id==rid,model.usage=="Saison")).one()
        assert row.state=="manual" and row.amount_cents is None
        room=row.room_key
        values={"room_key":room,"tariff_id":str(tariffs[0]),"usage":"Saison",
                "am":"2035-10-31","bis":"2035-11-01","folge_nutzung":"Saison","persons":"10"}
        public=rules.quote_rule_booking(db,res,values)
        internal=rules.quote_native_request(db,res,values,1)
        assert public["lines"]==internal["lines"]
        assert [x["rent_cents"] for x in public["day_proof"]]==[12005,9007]
        assert [x["source_locator"] for x in public["day_proof"]]==["Anlage S Zeile 1","Anlage S Zeile 2"]
        for day,amount in [("2035-10-31",12005),("2035-11-01",9007)]:
            v=values|{"am":day,"bis":day,"folge_nutzung":""}
            p=rules.quote_rule_booking(db,res,v)
            native=rules.quote_native_request(db,res,v,1)
            assert p["rent_cents"]==native["rent_cents"]==amount
        old_revision=public["revision"]
        loaded=json.loads(row.policy_json)
        loaded["rows"][0]["source_locator"]="Gleicher Preis, andere Fundstelle"
        row.policy_json=json.dumps(loaded)
        db.flush()
        assert rules.quote_rule_booking(db,res,values)["revision"]!=old_revision
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid)) is None


def test_season_gap_and_manual_do_not_fall_back(matrix):
    staff,url,data=session(matrix)
    empty={f"season_{k}_2":"" for k in ("from","until","state","amount","locator")}
    assert staff.post(url,data=data|fields()|empty).status_code==303
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.mode="request";res.max_advance_days=5000
        values={"room_key":"all","tariff_id":str(matrix[4][0]),"usage":"Kurs","am":"2035-12-01",
                "persons":"1"}
        with pytest.raises(ValueError,match="Kein eindeutig"):
            rules.quote_rule_booking(db,res,values)


def test_complex_editor_revision_protects_existing_policy(matrix):
    staff,url,data=session(matrix)
    assert staff.post(url,data=data|fields()).status_code==303
    with SessionLocal() as db:
        row=db.scalars(select(ResourcePriceRule).where(ResourcePriceRule.resource_id==matrix[0])).one()
        rid=row.id
        original=row.policy_json
    old_form=data|{"rule_id":str(rid),"state":"fixed","amount":"50"}
    denied=staff.post(url,data=old_form)
    assert denied.status_code==200 and "inzwischen geändert" in denied.text
    editor=staff.get(url,params={"regel":rid})
    assert "Anlage S Zeile 1" in editor.text
    good=staff.post(url,data=data|fields()|{"rule_id":str(rid),"policy_revision":policy.digest(original),
                                         "season_amount_1":"130,00"})
    assert good.status_code==303
    with SessionLocal() as db:
        assert db.get(ResourcePriceRule,rid).policy_json!=original
