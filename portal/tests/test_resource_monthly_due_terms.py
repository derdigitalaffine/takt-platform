"""Monthly/periodic terms and an individually documented deposit remain separate."""
import json
from sqlalchemy import select,delete
import pytest
from app import resource_price_rules as rules, resource_payment_terms as terms, res_clubs,notify,resources,payments
from app.db import Resource,ResourceClub,ResourceBooking,Payment,SessionLocal,DmsRecord
from conftest import settings,csrf_of
from test_resource_price_rules import matrix,_native_confirm_form
from test_resource_payment_terms import configure,issue
from test_resource_deferred_actual import cleanup_actual_payments
from test_resource_monthly_billing import club_detail_form
from test_resource_periodic_agreements import periodic_setup,form


@pytest.fixture
def monthly_club(matrix):
    with SessionLocal.begin() as db:
        club=ResourceClub(name="Fiktiver Monatsnutzer",email="due-month@example.org",billing="monthly",
                          monthly_due_days=21,monthly_due_reference="§ 8 Monatsrechnung")
        db.add(club);db.flush();cid=club.id
    yield cid
    with SessionLocal.begin() as db:
        db.execute(delete(ResourceBooking).where(ResourceBooking.club_id==cid))
        db.execute(delete(ResourceClub).where(ResourceClub.id==cid))


def test_monthly_rent_is_not_demanded_twice_with_documented_deposit(matrix,monthly_club,cleanup_actual_payments,monkeypatch):
    cid=monthly_club;staff,url,payload,selection=configure(matrix)
    monkeypatch.setattr(notify,"process_queue",lambda *a,**kw:0)
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org",module_dms="1")
    with SessionLocal.begin() as db:
        db.get(Resource,matrix[0]).terms_text=""
    d=payload|{"usage":"Fiktive Monatsnutzung mit separat fälliger Kaution",
               "payment_rent_trigger":"","payment_rent_days":"","payment_rent_locator":""}
    assert staff.post(url,data=d).status_code==303
    values=selection|{"usage":d["usage"],"quota_club_id":str(cid)}
    with SessionLocal() as db:
        res=db.get(Resource,matrix[0]);q=rules.quote_native_request(db,res,values,1)
        assert q["payment_terms"]["rent_collection"]=="monthly"
        assert q["payment_terms"]["rent_cents"]==11900 and q["payment_terms"]["deposit_cents"]==1500
        with pytest.raises(ValueError,match="Sammelrechnung"):
            rules.quote_native_request(db,res,selection|{"quota_club_id":str(cid)},1)
    path=f"/resources/{matrix[0]}/buchungsanfrage-mit-preis"
    page,data=_native_confirm_form(staff,path,values)
    assert "Sammelrechnung" in page.text and "Noch keine separate Zahlungsforderung" in page.text
    response=staff.post(path,data=data);assert response.status_code==303
    detail=response.headers["location"];bid=int(detail.rsplit("/",1)[-1])
    page=staff.get(detail)
    assert staff.post(detail+"/decide",data={"csrf":csrf_of(page.text),"accept":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);assert b.status=="confirmed" and b.billing=="monthly"
        assert not b.payment_id and not b.deposit_payment_id
        groups=res_clubs.monthly_groups(db,db.get(ResourceClub,cid),"2035-09")
        assert not groups["groups"] and any("Kautionsforderung fehlt" in msg for msg in groups["errors"])
        assert len(terms.rows_for_view(db,b)[0])==1
    assert staff.get(detail+"/faelligkeit/rent").status_code==409
    issue(staff,detail,"deposit",{})
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);assert b.deposit_payment.amount_cents==1500 and not b.payment_id
        groups=res_clubs.monthly_groups(db,db.get(ResourceClub,cid),"2035-09")
        assert not groups["errors"] and groups["groups"][0]["amount"]==11900
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid)
        original=b.payment_terms_record_json
        b.payment_terms_record_json="{}"
        assert res_clubs.monthly_groups(db,db.get(ResourceClub,cid),"2035-09")["errors"]
        b.payment_terms_record_json=original
        payments.mark_paid(db,b.deposit_payment,"cash",who="Fiktive Prüfung")
        b.handover_json=json.dumps({"deposit_done":True})
        record=resources.sync_dms(db,b)
        assert record.closed_at is None and "Monatliche Sammelrechnung noch offen" in record.note
    bill=club_detail_form(staff,cid,"2035-09")
    assert staff.post(f"/resources/clubs/{cid}/bill",data=bill).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,b.billed_payment_id)
        assert p.kind=="resource_club" and p.amount_cents==11900 and p.deposit_cents==0 and not b.payment_id
        assert len(terms.record(db,b)[1]["entries"])==1
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,b.billed_payment_id)
        record=resources.sync_dms(db,b)
        assert record.closed_at is None and record.retention_until is None
        payments.mark_paid(db,p,"transfer",who="Fiktive Prüfung")
    with SessionLocal() as db:
        record=db.scalar(select(DmsRecord).where(DmsRecord.booking_id==bid))
        assert record.closed_at is not None  # Default unsorted area has unlimited retention.


def test_periodic_contract_fee_own_due_additional_booking_due_separate(matrix,periodic_setup):
    staff,url,payload,key,cid=periodic_setup;rid=matrix[0]
    # Configure the independent additional booking obligation prior to contract proof.
    row_id=int(key.split(":")[1])
    with SessionLocal.begin() as db:
        row=db.get(rules.ResourcePriceRule,row_id);policy=rules.policies.load(row.policy_json)
        policy["payment_terms"]={"rent":{"trigger":"signature","days":0,"source_locator":"§ 7 Zusatzbetrag"},
                                 "deposit":None,"deposit_effectiveness":False}
        row.policy_json=json.dumps(rules.policies.canonical(policy))
        res=db.get(Resource,rid);res.deposit_cents=0
    endpoint,data=form(staff,rid,key,cid)
    assert staff.post(endpoint,data=data).status_code==303
    selection={"room_key":"all","tariff_id":payload["tariff_id"],"usage":payload["usage"],"am":"2035-09-11","persons":"2","quota_club_id":str(cid)}
    with SessionLocal() as db:
        res=db.get(Resource,rid);q=rules.quote_native_request(db,res,selection,1)
        assert q["periodic_proof"]["period_amount_cents"]==25075
        assert q["payment_terms"]["rent_cents"]==700 and q["payment_terms"]["policy"]["rent"]["trigger"]=="signature"
