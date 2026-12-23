"""Actual costs may be collected separately or in an exact, owner-only monthly batch."""
from datetime import timedelta
import re
from concurrent.futures import ThreadPoolExecutor
import pytest
from sqlalchemy import select,delete

from app import resource_actual_costs as actual,resource_club_actual as batch,resources,notify
from app.db import Resource,ResourceClub,ResourceBooking,Payment,DmsRecord,LawText,SessionLocal,to_local,User
from conftest import client,login,csrf_of,settings
from test_resource_price_rules import matrix,ADMIN,_native_confirm_form
from test_resource_deferred_actual import configure,cleanup_actual_payments
from test_resource_annual_quota import club_client


@pytest.fixture
def monthly_actual(matrix,cleanup_actual_payments,monkeypatch):
    staff,path,selection,ids,payload=configure(matrix,public=False);rid=matrix[0]
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org",module_dms="1")
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid);res.pay_methods="transfer";res.cost_center="KST-A"
        # This fixture checks the actual-cost invoice and its DMS completion.
        # A separately outstanding deposit is covered by the dedicated settlement tests.
        res.deposit_cents=0
        club=ResourceClub(name="Fiktiver Istkostenverein",email="monthly-actual@example.org",billing="monthly",
                          monthly_due_days=15,monthly_due_reference="§ 8")
        db.add(club);db.flush();cid=club.id
    booking_ids=[]
    for day in ("2035-09-11","2035-09-12"):
        page,form=_native_confirm_form(staff,path,selection|{"am":day,"quota_club_id":str(cid)})
        r=staff.post(path,data=form|{"accept_deferred":"1"});assert r.status_code==303,r.text[-3000:]
        detail=r.headers["location"];bid=int(detail.rsplit("/",1)[1]);booking_ids.append(bid)
        detail_page=staff.get(detail)
        assert staff.post(detail+"/decide",data={"csrf":csrf_of(detail_page.text),"accept":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,booking_ids[-1])
        assert b.status=="confirmed" and b.billing=="monthly"
        future=b.ends_at+timedelta(days=2)
    from app import routes_resources
    monkeypatch.setattr(actual,"utcnow",lambda:future)
    monkeypatch.setattr(routes_resources,"utcnow",lambda:future)
    due=(to_local(future).date()+timedelta(days=8)).isoformat()
    yield staff,cid,booking_ids,ids,due
    with SessionLocal.begin() as db:
        db.execute(delete(batch.ResourceClubActualBatch).where(batch.ResourceClubActualBatch.club_id==cid))
        db.execute(delete(ResourceBooking).where(ResourceBooking.resource_id==rid))
        db.delete(db.get(ResourceClub,cid))


def assess(staff,bid,eid,due,*,meter=False,collection="monthly",expected=200,**extra):
    path=f"/resources/bookings/{bid}/istkosten/{eid}"
    page=staff.get(path);assert page.status_code==200,page.text[-2000:]
    raw={"csrf":csrf_of(page.text),"reference":"Fiktiver Aufwand","reason":"Beleg geprüft","due_date":due,
          "due_reason":"§ 9 tatsächliche Fälligkeit","collection":collection,"billing_month":"2035-09" if collection=="monthly" else ""}
    raw|={"reading_start":"10,00","reading_end":"20,00"} if meter else {"amount":"20,00"}
    raw|=extra
    r=staff.post(path+"/pruefen",data=raw);assert r.status_code==expected,r.text[-3000:]
    if expected!=200:return
    rev=re.search(r'name="assessment_revision" value="([a-f0-9]{64})"',r.text)[1]
    result=staff.post(path+"/festsetzen",data=raw|{"csrf":csrf_of(r.text),"assessment_revision":rev,"confirm_assessment":"1"})
    assert result.status_code==303,result.text[-3000:]


def group_form(staff,cid,index=0):
    page=staff.get(f"/resources/clubs/{cid}")
    assert page.status_code==200
    part=page.text.split("Gesonderte Sammelzusatzrechnungen (Istkosten)")[-1]
    keys=re.findall(r'name="group_key" value="([a-f0-9]{64})"',part)
    revs=re.findall(r'name="revision" value="([a-f0-9]{64})"',part)
    return {"csrf":csrf_of(page.text),"group_key":keys[index],"revision":revs[index]}


def test_group_exact_costs_once_no_public_booking_token_leak(matrix,monthly_actual):
    staff,cid,bids,ids,due=monthly_actual
    assess(staff,bids[0],ids[0],due,meter=True)
    assess(staff,bids[0],ids[1],due)
    assess(staff,bids[1],ids[0],due,meter=True)
    assess(staff,bids[1],ids[1],due,collection="separate")
    with SessionLocal() as db:
        club=db.get(ResourceClub,cid);actor=db.get(User,1)
        state=batch.groups(db,club,actor)
        assert len(state["groups"])==1 and state["groups"][0]["amount_cents"]==2600
        assert len(state["groups"][0]["entries"])==3
        b=db.get(ResourceBooking,bids[0]);token=b.token
        assert len(actual.pending_monthly(b))==2 and not actual.open_extras(b)
        record=db.scalar(select(DmsRecord).where(DmsRecord.booking_id==b.id))
        assert not record.closed_at
        from pypdf import PdfReader
        from io import BytesIO
        pdf_text=" ".join(page.extract_text() for page in PdfReader(BytesIO(resources.confirmation_pdf(db,b))).pages)
        assert "Sammelzusatzrechnung vorgemerkt" in pdf_text and "nachgewiesener Nullbetrag" not in pdf_text
        assert db.scalar(select(Payment.id).where(Payment.kind=="resource_club_actual")) is None
    data=group_form(staff,cid);url=f"/resources/clubs/{cid}/istkosten-abrechnen"
    assert staff.post(url,data=data|{"revision":"0"*64}).status_code==303
    assert staff.post(url,data=data).status_code==303
    assert staff.post(url,data=data).status_code==303
    with SessionLocal() as db:
        row=db.scalar(select(batch.ResourceClubActualBatch));payment=batch.batch_payment(db,row);ptoken=payment.token
        assert payment.amount_cents==2600 and payment.deposit_cents==0 and to_local(payment.due_at).date().isoformat()==due
        for bid in bids:
            b=db.get(ResourceBooking,bid)
            assert not actual.pending_monthly(b)
            for entry in actual.records(b):
                if entry["assessment"].get("collection")=="monthly":
                    assert actual.payment_for(db,b,entry).id==payment.id
            assert all(p.kind!="resource_club_actual" for p in resources.payments_of(db,b))
        assert db.scalar(select(DmsRecord).where(DmsRecord.booking_id==bids[0])).closed_at is not None
        assert len(list(db.scalars(select(Payment).where(Payment.kind=="resource_club_actual"))))==1
    anonymous=client();page=anonymous.get(f"/r/b/{token}")
    assert ptoken not in page.text and "Abgerechnet im Vereinsbereich" in page.text
    own=club_client("monthly-actual@example.org")
    assert f"/pay/{ptoken}" in own.get("/r/mein").text


def test_recheck_source_and_split_due_dates(monthly_actual,matrix):
    staff,cid,bids,ids,due=monthly_actual
    assess(staff,bids[0],ids[0],due,meter=True)
    later=(__import__("datetime").date.fromisoformat(due)+timedelta(days=1)).isoformat()
    assess(staff,bids[0],ids[1],later)
    with SessionLocal.begin() as db:
        club=db.get(ResourceClub,cid);actor=db.get(User,1)
        assert len(batch.groups(db,club,actor)["groups"])==2
        law=db.get(LawText,matrix[2]);law.body_md+="\nGeänderte Testgrundlage"
        checked=batch.groups(db,club,actor)
        assert checked["errors"] and not checked["groups"]


def test_collection_choice_required_and_parallel_group_once(monthly_actual):
    staff,cid,bids,ids,due=monthly_actual
    assess(staff,bids[0],ids[0],due,meter=True,collection="",expected=422)
    assess(staff,bids[0],ids[0],due,meter=True)
    clients=[staff,login(*ADMIN)]
    forms=[group_form(c,cid) for c in clients]
    endpoint=f"/resources/clubs/{cid}/istkosten-abrechnen"
    with ThreadPoolExecutor(2) as pool:
        out=list(pool.map(lambda p:p[0].post(endpoint,data=p[1]).status_code,zip(clients,forms)))
    assert out==[303,303]
    with SessionLocal() as db:
        assert len(list(db.scalars(select(batch.ResourceClubActualBatch))))==1
        b=db.get(ResourceBooking,bids[0])
        assert len(actual.records(b))==1 and actual.records(b)[0]["payment_id"]
    # A subsequent individual actual obligation remains independently payable.
    assess(staff,bids[0],ids[1],due,collection="separate")
