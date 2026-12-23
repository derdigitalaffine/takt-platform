"""Actual entrance fees: once per event, including source-defined free admissions."""
import json,re
import pytest
from app import resource_actual_costs as actual, resource_price_rules as rules, resources
from app.db import Resource, ResourceBooking, Payment, SessionLocal, User
from conftest import client,csrf_of,settings
from test_resource_price_rules import matrix,session
from test_resource_rule_public import setup_public,revisions
from test_resource_deferred_actual import cleanup_actual_payments
from test_resources import confirm_link
from sqlalchemy import select


def configure(matrix):
    staff,url,data=session(matrix);setup_public(matrix)
    payload=data|{"state":"event_ticket_actual","usage":"Eintritt","amount":"","ticket_percent":"10",
                  "ticket_min":"1,00","ticket_free_counts":"yes"}
    assert staff.post(url,data=payload).status_code==303
    selection={"room_key":"all","tariff_id":data["tariff_id"],"usage":"Eintritt","am":"2035-09-11","persons":"8"}
    return staff,url,selection,payload


def test_ticket_deferred_once_and_percent_deposit_guard(matrix):
    staff,url,selection,payload=configure(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.max_days=3
        q=rules.quote_rule_booking(db,res,selection|{"bis":"2035-09-12","folge_nutzung":"Eintritt"})
        assert q["rent_cents"]==0 and len(q["deferred_extras"])==1
        assert q["deferred_extras"][0]["extra_id"]==0 and all(row["deferred_rent"] for row in q["day_proof"])
        assert len([ln for ln in q["lines"] if ln.get("deferred_rent")])==2
        assert all(ln["cents"]==0 for ln in q["lines"] if ln.get("deferred_rent"))
    assert staff.post(url,data=payload|{"usage":"Eintritt mit Prozentkaution","deposit_from_1":"2030-01-01",
          "deposit_until_1":"2040-01-01","deposit_kind_1":"percent","deposit_value_1":"50","deposit_locator_1":"Anlage K"}).status_code==303
    with SessionLocal() as db:
        res=db.get(Resource,matrix[0])
        with pytest.raises(ValueError,match="Prozentkaution"):
            rules.quote_rule_booking(db,res,selection|{"usage":"Eintritt mit Prozentkaution"})


def test_ticket_group_calculation_is_exact_and_free_admission_explicit():
    policy={"method":"tickets","percent":10,"minimum_cents":100,"count_free":True}
    raw={"ticket_qty_1":"3","ticket_price_1":"0,00","ticket_qty_2":"5","ticket_price_2":"20,00"}
    basis,amount=actual.ticket_actual(policy,raw)
    assert amount==1300 and basis["visitors"]==8
    assert actual.ticket_actual(policy|{"count_free":False},raw)[1]==1000
    assert actual.ticket_actual(policy,{"ticket_qty_1":"1","ticket_price_1":"20,05"})[1]==201
    with pytest.raises(ValueError):
        actual.ticket_actual(policy,raw|{"ticket_qty_3":"1","ticket_price_3":"20,00"})
    with pytest.raises(ValueError):
        actual.ticket_actual(policy,raw|{"ticket_qty_1":"-1"})
    with pytest.raises(ValueError):
        actual.ticket_actual(policy,{})
    assert actual.ticket_actual(policy,{"zero_confirm":"1"})[1]==0


def test_public_ticket_base_payment_and_later_assessment_separate(matrix,cleanup_actual_payments,monkeypatch):
    from app import notify,routes_resources
    from app.db import to_local
    from datetime import timedelta
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    staff,url,selection,payload=configure(matrix)
    rid,slug=matrix[:2]
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    with client() as c:
        home=c.get(f"/r/{slug}")
        endpoint=f"/r/{slug}/book"
        response=c.post(f"/r/{slug}/quote",data=selection|{"csrf":csrf_of(home.text)})
        assert response.status_code==200
        data=response.json()
        assert data["total_is_final"] is False and data["total_cents"] is None and data["known_total_cents"]>=0
        assert data["day_proof"][0]["rent_cents"] is None and next(x for x in data["lines"] if x.get("deferred"))["cents"] is None
        checked=c.post(endpoint,data=selection|{"csrf":csrf_of(home.text),"action":"preview"})
        assert checked.status_code==200 and "Nach tatsächlichem Eintritt, noch offen" in checked.text and "Zusätzliche Istkosten noch offen" in checked.text
        form=selection|revisions(checked.text)|{"csrf":csrf_of(checked.text),"action":"book","accept_price":"1","terms":"1",
          "name":"Fiktiv","title":"Test","email":"ticket-actual@example.org","accept_deferred":"1"}
        assert c.post(endpoint,data=form).status_code==303
        assert c.get(confirm_link(form["email"])).status_code==303
        with SessionLocal() as db:
            b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).one()
            bid,token=b.id,b.token
            assert b.status=="requested" and rules.public_rule_evidence_current(db,b)
            assert resources.can_self_cancel(b)  # unconfirmed withdrawal carries no fee
        detail=f"/resources/bookings/{bid}"
        page=staff.get(detail)
        assert staff.post(detail+"/decide",data={"csrf":csrf_of(page.text),"accept":"1"}).status_code==303
        with SessionLocal() as db:
            b=db.get(ResourceBooking,bid)
            assert b.status=="confirmed" and actual.sealed(b)["entries"]==[]
            assert not resources.can_self_cancel(b)
            assert not any("Eintrittsabhängige Grundmiete" in x["label"] for x in json.loads(b.payment.items_json))
            known=b.total_cents;base=b.payment_id;future=b.ends_at+timedelta(days=1)
            assert "nicht storniert" in resources.cancel(db,b,"Fiktive Verwaltung",staff=True)
            assert b.status=="confirmed"
        monkeypatch.setattr(actual,"utcnow",lambda:future)
        monkeypatch.setattr(routes_resources,"utcnow",lambda:future)
        ticket=detail+"/istkosten/0"
        page=staff.get(ticket)
        assert page.status_code==200 and "Tatsächliche Eintritte je Preisgruppe" in page.text
        data={"csrf":csrf_of(page.text),"ticket_qty_1":"3","ticket_price_1":"0,00","ticket_qty_2":"5","ticket_price_2":"20,00",
             "reference":"Fiktiver Nachweis","reason":"Fiktive Abrechnung","due_date":(to_local(future).date()+timedelta(days=7)).isoformat(),"due_reason":"Fiktive Fälligkeit"}
        checked=staff.post(ticket+"/pruefen",data=data)
        assert checked.status_code==200 and "13,00" in checked.text and "Tatsächliche Eintritte: 8" in checked.text
        rev=re.search(r'name="assessment_revision" value="([a-f0-9]{64})"',checked.text)[1]
        assert staff.post(ticket+"/festsetzen",data=data|{"csrf":csrf_of(checked.text),"assessment_revision":rev,"confirm_assessment":"1"}).status_code==303
        with SessionLocal() as db:
            b=db.get(ResourceBooking,bid)
            assert b.total_cents==known and b.payment_id==base
            entry=actual.records(b)[0];p=actual.payment_for(db,b,entry)
            assert p.kind=="resource_actual" and p.amount_cents==1300
        view=c.get(f"/r/b/{token}")
        assert "13,00" in view.text and "Fiktiver Nachweis" not in view.text
