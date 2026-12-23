"""Contract-covered single bookings use a separate fee and no false free price."""
import json,re
import pytest
from sqlalchemy import select,delete

from app import resource_periodic_agreements as agreements,resource_price_rules as rules,resource_rule_policies as policies,resources,notify
from app.db import Resource,ResourceClub,ResourceBooking,Payment,SessionLocal
from conftest import client,csrf_of,settings
from test_resource_price_rules import matrix,_native_confirm_form
from test_resource_periodic_agreements import periodic_setup,form
from test_resource_rule_public import revisions
from test_resource_annual_quota import club_client
from test_resources import confirm_link
from test_resource_deferred_actual import cleanup_actual_payments


@pytest.fixture
def contract(matrix,periodic_setup,cleanup_actual_payments,monkeypatch):
    staff,url,payload,key,cid=periodic_setup;rid=matrix[0]
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid);res.terms_text="";res.max_days=4;res.max_advance_days=5000
        row=db.get(rules.ResourcePriceRule,int(key.split(":")[1]))
        p=policies.load(row.policy_json)
        p["deposit_schedule"]=[{"from":"2030-01-01","until":"2040-01-01","kind":"fixed","value":1500,
                "source_locator":"§ 7 Kaution für die einzelne Nutzung"}]
        row.policy_json=json.dumps(policies.canonical(p))
    endpoint,data=form(staff,rid,key,cid)
    assert staff.post(endpoint,data=data).status_code==303
    with SessionLocal() as db:
        a=db.scalar(select(agreements.ResourcePeriodicAgreement));aid=a.id
    selection={"room_key":"all","tariff_id":payload["tariff_id"],"usage":payload["usage"],"am":"2035-09-11","persons":"2"}
    yield staff,selection,cid,aid
    with SessionLocal.begin() as db:
        db.execute(delete(ResourceBooking).where(ResourceBooking.resource_id==rid))


def public_preview(c,slug,selection):
    home=c.get(f"/r/{slug}")
    checked=c.post(f"/r/{slug}/book",data=selection|{"csrf":csrf_of(home.text),"action":"preview"})
    assert checked.status_code==200,checked.text[-3000:]
    assert "Vertragsgebühr wird separat abgerechnet" in checked.text and "250,75" in checked.text
    return selection|revisions(checked.text)|{"csrf":csrf_of(checked.text),"action":"book","accept_price":"1","title":"Fiktive Nutzung","accept_periodic":"1","terms":"1"}


def test_public_contract_booking_charges_only_additional_costs_and_deposit(matrix,contract,monkeypatch):
    staff,selection,cid,aid=contract;rid,slug=matrix[:2]
    anonymous=client();page=anonymous.get(f"/r/{slug}")
    assert anonymous.post(f"/r/{slug}/book",data=selection|{"csrf":csrf_of(page.text),"action":"preview"}).status_code==422
    c=club_client("periodic-test@example.org")
    data=public_preview(c,slug,selection)
    quote=c.post(f"/r/{slug}/quote",data=selection|{"csrf":data["csrf"]}).json()
    assert quote["total_cents"] is None and quote["periodic_summary"]["period_amount_cents"]==25075
    assert quote["additional_booking_total_cents"]>0
    assert c.post(f"/r/{slug}/book",data=data|{"accept_periodic":""}).status_code==409
    final=c.post(f"/r/{slug}/book",data=data);assert final.status_code==303,final.text[-3000:]
    assert c.get(confirm_link("periodic-test@example.org")).status_code==303
    with SessionLocal() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid));bid=b.id
        assert b.periodic_agreement_id==aid and b.club_id==cid and b.status=="requested"
        assert rules.public_rule_evidence_current(db,b)
        assert [x["cents"] for x in resources.lines_of(b) if x["kind"]=="rent"]==[0]
        assert b.total_cents==quote["additional_booking_total_cents"] and not b.payment_id
    detail=staff.get(f"/resources/bookings/{bid}")
    assert "Vertragsgebühr separat" in detail.text
    assert staff.post(f"/resources/bookings/{bid}/decide",data={"csrf":csrf_of(detail.text),"accept":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert b.status=="confirmed"
        assert b.payment is not None and b.deposit_payment is not None
        assert b.payment.amount_cents+b.deposit_payment.amount_cents==b.total_cents
        assert db.scalar(select(Payment.id).where(Payment.kind=="resource_periodic")) is None


def test_native_contract_booking_requires_ack_and_rechecks_snapshot(matrix,contract):
    staff,selection,cid,aid=contract;rid=matrix[0]
    path=f"/resources/{rid}/buchungsanfrage-mit-preis"
    selection|={"quota_club_id":str(cid)}
    page,data=_native_confirm_form(staff,path,selection)
    assert "Vertragsgebühr wird separat abgerechnet" in page.text
    assert staff.post(path,data=data).status_code==409
    assert staff.post(path,data=data|{"accept_periodic":"1"}).status_code==303
    with SessionLocal.begin() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
        assert b.periodic_agreement_id==aid and rules.native_rule_evidence_current(db,b)
        saved=b.rule_inputs_json;obj=json.loads(saved);obj.pop("periodic_ack_digest");b.rule_inputs_json=json.dumps(obj)
        assert not rules.native_rule_evidence_current(db,b)
        b.rule_inputs_json=saved
        a=db.get(agreements.ResourcePeriodicAgreement,aid)
        a.reference+=" verändert"
        assert not rules.native_rule_evidence_current(db,b)


def test_native_contract_period_draft_and_no_outside_contract(matrix,contract):
    staff,selection,cid,aid=contract;rid=matrix[0]
    path=f"/resources/{rid}/buchungsanfrage-mit-preis"
    selection|={"quota_club_id":str(cid),"am":"2035-09-30","bis":"2035-10-01","folge_nutzung":"Monatliche Nutzung"}
    _,data=_native_confirm_form(staff,path,selection)
    r=staff.post(path,data=data|{"accept_periodic":"1"});assert r.status_code==303
    link=r.headers["location"]
    page=staff.get(link+"/uebernehmen");assert page.status_code==200
    rev=re.search(r'name="revision" value="([a-f0-9]{64})"',page.text)[1]
    assert staff.post(link+"/uebernehmen",data={"csrf":csrf_of(page.text),"revision":rev,"confirm_promotion":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
        assert rules.native_rule_evidence_current(db,b)
        assert [x["cents"] for x in resources.lines_of(b) if x["kind"]=="rent"]==[0,0]
        with pytest.raises(ValueError,match="Nutzungsvertrag"):
            rules.quote_native_request(db,b.resource,selection|{"am":"2036-01-02","bis":"","folge_nutzung":""},1)


def test_nonverified_or_noncontract_club_and_no_global_deposit_assumption(matrix,periodic_setup):
    staff,url,payload,key,cid=periodic_setup;rid=matrix[0]
    endpoint,data=form(staff,rid,key,cid);assert staff.post(endpoint,data=data).status_code==303
    selection={"room_key":"all","tariff_id":payload["tariff_id"],"usage":payload["usage"],"am":"2035-09-11","persons":"2"}
    with SessionLocal() as db:
        club=db.get(ResourceClub,cid);res=db.get(Resource,rid)
        with pytest.raises(ValueError,match="Kaution"):
            rules.quote_rule_booking(db,res,selection,club=club)
        with pytest.raises(ValueError,match="Nutzungsvertrag|Vertrag"):
            rules.quote_rule_booking(db,res,selection)
