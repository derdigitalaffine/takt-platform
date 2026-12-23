"""Sourced admission surcharge is additional to known rent, not a second rent."""
import json,re
from datetime import timedelta
import pytest
from sqlalchemy import select
from app import notify,resource_actual_costs as actual,resource_price_rules as rules,resource_rule_policies as policy,resources,routes_resources
from app.db import Resource,ResourceExtra,ResourceBooking,SessionLocal,to_local
from conftest import client,csrf_of,settings
from test_resource_price_rules import matrix,session
from test_resource_rule_public import setup_public,revisions
from test_resource_deferred_actual import cleanup_actual_payments
from test_resources import confirm_link


def configure(matrix):
    staff,url,data=session(matrix);setup_public(matrix)
    with SessionLocal.begin() as db:
        r=db.get(Resource,matrix[0])
        # Deliberately nonzero legacy amount must never leak into a deferred tariff.
        x=ResourceExtra(name="Fiktives Eintrittszusatzentgelt",price_cents=1234,mandatory=False,max_qty=1,per="once")
        r.extras.append(x);db.flush();eid=x.id
    payload=data|{"usage":"Fiktives Entgelt mit Eintritt","amount":"172,50",
        "rule_extra_id_1":str(eid),"rule_extra_mode_1":"required","rule_extra_locator_1":"§ 3 Eintritt zusätzlich",
        "rule_extra_actual_1":"tickets","rule_extra_ticket_percent_1":"10","rule_extra_ticket_min_1":"1,00","rule_extra_ticket_free_counts_1":"no"}
    assert staff.post(url,data=payload).status_code==303
    selection={"room_key":"all","tariff_id":data["tariff_id"],"usage":payload["usage"],"am":"2035-09-11","persons":"8"}
    return staff,url,payload,selection,eid


def test_ticket_addition_is_once_required_and_known_rent_preserved(matrix):
    staff,url,payload,selection,eid=configure(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.max_days=3
        q=rules.quote_rule_booking(db,res,selection)
        native=rules.quote_native_request(db,res,selection,1)
        assert q["rent_cents"]==17250 and q["lines"]==native["lines"]
        assert q["total"]==17250+1500+500+200
        assert len(q["deferred_extras"])==1 and q["deferred_extras"]==native["deferred_extras"]
        assert q["deferred_extras"][0]["extra_id"]==eid and q["deferred_extras"][0]["actual"]=={"method":"tickets","percent":10,"minimum_cents":100,"count_free":False}
        assert not any(row.get("deferred_rent") for row in q["lines"])
        assert q["extra_rule_evidence"][0]["effective_unit_cents"] is None
        assert rules.quote_rule_booking(db,res,selection|{f"extra_{eid}":"0"})["deferred_extras"]==q["deferred_extras"]
        span=rules.quote_rule_booking(db,res,selection|{"bis":"2035-09-12","folge_nutzung":selection["usage"]})
        assert span["rent_cents"]==34500 and len(span["deferred_extras"])==1
        row=db.scalar(select(rules.ResourcePriceRule).where(rules.ResourcePriceRule.resource_id==res.id,rules.ResourcePriceRule.usage==payload["usage"]))
        values=policy.form_values(row.policy_json)
        assert values["rule_extra_ticket_percent_1"]=="10" and values["rule_extra_ticket_min_1"]=="1,00" and values["rule_extra_ticket_free_counts_1"]=="no"


@pytest.mark.parametrize("changes",[{"rule_extra_ticket_free_counts_1":""},{"rule_extra_mode_1":"optional"},
    {"rule_extra_ticket_percent_1":"101"},{"rule_extra_ticket_min_1":""},{"rule_extra_rate_1":"0,10"},
    {"rule_extra_actual_1":"meter"},{"rule_extra_daily_1":"1"}])
def test_invalid_ticket_extra_does_not_save(matrix,changes):
    staff,url,payload,selection,eid=configure(matrix)
    r=staff.post(url,data=payload|{"usage":"Ungültig"}|changes)
    assert r.status_code!=303
    with SessionLocal() as db:
        assert not db.scalar(select(rules.ResourcePriceRule.id).where(rules.ResourcePriceRule.resource_id==matrix[0],rules.ResourcePriceRule.usage=="Ungültig"))


def test_double_ticket_assessment_rejected(matrix):
    staff,url,payload,selection,eid=configure(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);ex=ResourceExtra(name="Fiktive zweite Position",price_cents=5,per="once",max_qty=1)
        res.extras.append(ex);db.flush();eid2=ex.id
    payload2={key.replace("_1","_2"):value for key,value in payload.items() if key.startswith("rule_extra_")}
    payload2["rule_extra_id_2"]=str(eid2)
    assert staff.post(url,data=payload|payload2|{"usage":"Doppelter Eintritt"}).status_code!=303
    assert staff.post(url,data=payload|{"usage":"Ersetzende und zusätzliche Position","state":"event_ticket_actual","amount":"","ticket_percent":"10","ticket_min":"1,00","ticket_free_counts":"no"}).status_code!=303
    with SessionLocal() as db:
        for usage in ("Doppelter Eintritt","Ersetzende und zusätzliche Position"):
            assert db.scalar(select(rules.ResourcePriceRule.id).where(rules.ResourcePriceRule.usage==usage)) is None


def test_public_captured_supplement_settles_later_without_replacing_rent(matrix,cleanup_actual_payments,monkeypatch):
    staff,url,payload,selection,eid=configure(matrix)
    rid,slug=matrix[:2];settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    monkeypatch.setattr(notify,"process_queue",lambda *a,**kw:0)
    c=client();home=c.get(f"/r/{slug}")
    raw=selection|{"csrf":csrf_of(home.text),"action":"preview"}
    response=c.post(f"/r/{slug}/quote",data=raw)
    q=response.json()
    assert response.status_code==200 and not q["total_is_final"] and q["total_cents"] is None and q["known_total_cents"]==19450
    checked=c.post(f"/r/{slug}/book",data=raw)
    assert checked.status_code==200 and "172,50" in checked.text and "§ 3 Eintritt zusätzlich" in checked.text and "Freikarten sind ausgenommen" in checked.text
    form=raw|revisions(checked.text)|{"action":"book","accept_price":"1","terms":"1","name":"Fiktiv","title":"Test","email":"supplement@example.org"}
    assert c.post(f"/r/{slug}/book",data=form).status_code==409
    assert c.post(f"/r/{slug}/book",data=form|{"accept_deferred":"1"}).status_code==303
    assert c.get(confirm_link(form["email"])).status_code==303
    with SessionLocal() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
        assert b.status=="requested" and rules.public_rule_evidence_current(db,b)
        bid=b.id
    detail=f"/resources/bookings/{bid}"
    page=staff.get(detail)
    assert staff.post(detail+"/decide",data={"csrf":csrf_of(page.text),"accept":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);assert b.status=="confirmed"
        known=b.total_cents;base=b.payment_id;future=b.ends_at+timedelta(days=1)
        assert any(row["unit_cents"]==17250 for row in json.loads(b.payment.items_json))
        assert not any("Eintrittszusatzentgelt" in row["label"] for row in json.loads(b.payment.items_json))
    monkeypatch.setattr(actual,"utcnow",lambda:future);monkeypatch.setattr(routes_resources,"utcnow",lambda:future)
    ticket=detail+f"/istkosten/{eid}"
    page=staff.get(ticket);assert page.status_code==200 and "Tatsächliche Eintritte je Preisgruppe" in page.text
    data={"csrf":csrf_of(page.text),"ticket_qty_1":"3","ticket_price_1":"0,00","ticket_qty_2":"5","ticket_price_2":"20,00",
          "reference":"Fiktiver Nachweis","reason":"Fiktive Abrechnung","due_date":(to_local(future).date()+timedelta(days=7)).isoformat(),"due_reason":"Fiktive Fälligkeit"}
    checked=staff.post(ticket+"/pruefen",data=data)
    assert checked.status_code==200 and "10,00" in checked.text
    rev=re.search(r'name="assessment_revision" value="([a-f0-9]{64})"',checked.text)[1]
    assert staff.post(ticket+"/festsetzen",data=data|{"csrf":csrf_of(checked.text),"assessment_revision":rev,"confirm_assessment":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert b.total_cents==known and b.payment_id==base
        entry=actual.records(b)[0];p=actual.payment_for(db,b,entry)
        assert entry["extra_id"]==eid and p.kind=="resource_actual" and p.amount_cents==1000
