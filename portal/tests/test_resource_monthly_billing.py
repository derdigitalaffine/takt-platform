"""Monthly invoice amounts, split accounting, frozen due terms and writer race."""
import json,re
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import pytest
from sqlalchemy import select,delete

from app import res_clubs,resource_price_rules as rules,resources,notify,payments as pay
from app.db import Resource,ResourceBooking,ResourceClub,Payment,SessionLocal,User,to_local
from conftest import client,login,csrf_of,settings
from test_resource_price_rules import matrix,ADMIN,session,_native_confirm_form
from test_resource_deferred_actual import cleanup_actual_payments
from test_resource_periodic_booking import contract,public_preview
from test_resource_periodic_agreements import periodic_setup
from test_resource_annual_quota import club_client
from test_resources import confirm_link


def club_detail_form(staff,cid,month,index=0):
    page=staff.get(f"/resources/clubs/{cid}")
    assert page.status_code==200
    keys=re.findall(r'name="group_key" value="([a-f0-9]{64})"',page.text)
    revs=re.findall(r'name="revision" value="([a-f0-9]{64})"',page.text)
    return {"csrf":csrf_of(page.text),"month":month,"group_key":keys[index],"revision":revs[index]}


def test_monthly_period_booking_does_not_bill_kaution_twice(matrix,contract):
    staff,selection,cid,aid=contract;rid,slug=matrix[:2]
    with SessionLocal.begin() as db:
        club=db.get(ResourceClub,cid);club.billing="monthly";club.monthly_due_days=21;club.monthly_due_reference="§ 8 belegte Fälligkeit"
        db.get(Resource,rid).cost_center="KST-A"
    public=club_client("periodic-test@example.org")
    data=public_preview(public,slug,selection)
    result=public.post(f"/r/{slug}/book",data=data);assert result.status_code==303
    assert public.get(confirm_link("periodic-test@example.org")).status_code==303
    with SessionLocal() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid));bid=b.id
        assert b.billing=="monthly" and rules.public_rule_evidence_current(db,b)
    detail=staff.get(f"/resources/bookings/{bid}")
    assert staff.post(f"/resources/bookings/{bid}/decide",data={"csrf":csrf_of(detail.text),"accept":"1"}).status_code==303
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid)
        assert b.status=="confirmed" and b.payment_id is None and b.deposit_payment_id
        amount=b.total_cents-b.deposit_cents
        club=db.get(ResourceClub,cid)
        month=to_local(b.starts_at).strftime("%Y-%m")
        group=res_clubs.monthly_groups(db,club,month)["groups"][0]
        assert group["amount"]==amount and group["due_days"]==21
        # Later master changes must not rewrite a confirmed accounting proof.
        club.monthly_due_days=5;db.get(Resource,rid).cost_center="KST-NEW"
    page=staff.get(f"/resources/clubs/{cid}")
    assert "KST-A" in page.text and "Kaution separat" in page.text and "21 Kalendertagen" in page.text
    form=club_detail_form(staff,cid,month)
    assert staff.post(f"/resources/clubs/{cid}/bill",data=form|{"revision":"a"*64}).status_code==303
    with SessionLocal() as db:
        assert db.get(ResourceBooking,bid).billed_payment_id is None
    assert staff.post(f"/resources/clubs/{cid}/bill",data=form).status_code==303
    assert staff.post(f"/resources/clubs/{cid}/bill",data=form).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,b.billed_payment_id)
        assert p.kind=="resource_club" and p.amount_cents==amount and p.deposit_cents==0 and p.cost_center=="KST-A"
        assert p.due_at is not None
        assert len(list(db.scalars(select(Payment).where(Payment.kind=="resource_club",Payment.subject_id==cid))))==1
        assert db.scalar(select(Payment.id).where(Payment.kind=="resource_periodic")) is None


@pytest.fixture
def legacy(matrix,cleanup_actual_payments,monkeypatch):
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    rid=matrix[0]
    with SessionLocal.begin() as db:
        club=ResourceClub(name="Fiktiver Sammelverein",email="monthly-test@example.org",billing="monthly")
        db.add(club);db.flush();cid=club.id
        res=db.get(Resource,rid)
        other=db.scalar(select(Resource).where(Resource.slug=="test-andere-matrix"))
        res.cost_center="A";other.cost_center="B"
        bookings=[]
        for i,(r,total,deposit) in enumerate([(res,10000,3000),(res,5000,5000),(other,8000,2000)],1):
            b=ResourceBooking(resource_id=r.id,ref=f"RB-MONTH-{i}",mode="day",starts_at=datetime(2035,9,i),
               ends_at=datetime(2035,9,i+1),status="confirmed",token=f"synthetic-monthly-{i}",name=club.name,
               email=club.email,club_id=cid,billing="monthly",total_cents=total,deposit_cents=deposit)
            db.add(b);db.flush();resources._new_deposit_payment(db,b);bookings.append(b.id)
    yield cid,bookings
    with SessionLocal.begin() as db:
        db.execute(delete(ResourceBooking).where(ResourceBooking.id.in_(bookings)))
        db.delete(db.get(ResourceClub,cid))


def test_split_cost_centers_and_only_deposit_never_rebilled(legacy):
    cid,ids=legacy;staff=login(*ADMIN)
    with SessionLocal() as db:
        groups=res_clubs.monthly_groups(db,db.get(ResourceClub,cid),"2035-09")["groups"]
        assert {g["cost_center"]:g["amount"] for g in groups}=={"A":7000,"B":6000}
    endpoint=f"/resources/clubs/{cid}/bill";page=staff.get(f"/resources/clubs/{cid}")
    # Missing group selection cannot merge distinct cost centers.
    assert staff.post(endpoint,data={"csrf":csrf_of(page.text),"month":"2035-09"}).status_code==303
    with SessionLocal() as db:
        assert all(db.get(ResourceBooking,x).billed_payment_id is None for x in ids)
    form=club_detail_form(staff,cid,"2035-09")
    assert staff.post(endpoint,data=form).status_code==303
    form=club_detail_form(staff,cid,"2035-09")
    assert staff.post(endpoint,data=form).status_code==303
    with SessionLocal() as db:
        p=list(db.scalars(select(Payment).where(Payment.kind=="resource_club",Payment.subject_id==cid)))
        assert {x.cost_center:x.amount_cents for x in p}=={"A":7000,"B":6000}
        assert db.get(ResourceBooking,ids[1]).billed_payment_id is None
        assert res_clubs.months_with_items(db,db.get(ResourceClub,cid))==[]


def test_parallel_batch_once_and_cap_is_not_silently_clamped(legacy):
    cid,ids=legacy;clients=[login(*ADMIN),login(*ADMIN)]
    forms=[club_detail_form(c,cid,"2035-09") for c in clients]
    endpoint=f"/resources/clubs/{cid}/bill"
    with ThreadPoolExecutor(2) as pool:
        out=list(pool.map(lambda p:p[0].post(endpoint,data=p[1]).status_code,zip(clients,forms)))
    assert out==[303,303]
    with SessionLocal.begin() as db:
        assert len(list(db.scalars(select(Payment).where(Payment.kind=="resource_club",Payment.subject_id==cid))))==1
        b=db.get(ResourceBooking,ids[2]);b.total_cents=pay.MAX_CENTS+b.deposit_cents+1
        group=res_clubs.monthly_groups(db,db.get(ResourceClub,cid),"2035-09")["groups"][0]
        assert group["error"]
    page=clients[0].get(f"/resources/clubs/{cid}")
    assert "Zahlungsobergrenze" in page.text


def test_monthly_due_required_for_new_sourced_club(matrix,contract):
    staff,selection,cid,aid=contract;rid=matrix[0]
    with SessionLocal.begin() as db:
        club=db.get(ResourceClub,cid);club.billing="monthly"
        with pytest.raises(ValueError,match="Fälligkeit"):
            rules.quote_rule_booking(db,db.get(Resource,rid),selection,club=club)
        club.monthly_due_days=0;club.monthly_due_reference="§ 8"
        assert rules.quote_rule_booking(db,db.get(Resource,rid),selection,club=club)["club_billing"]["monthly_due_days"]==0


def test_ordinary_native_club_exact_tariff_respects_assigned_group(matrix,cleanup_actual_payments):
    staff,url,data=session(matrix);rid=matrix[0]
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid);res.mode="request";res.price_rule_mode="rules";res.online_price_review=True
        club=ResourceClub(name="Fiktiv",email="ordinary-rule-club@example.org",tariff_name="Standard",billing="invoice")
        db.add(club);db.flush();cid=club.id
    assert staff.post(url,data=data).status_code==303
    path=f"/resources/{rid}/buchungsanfrage-mit-preis"
    selection={"room_key":"all","tariff_id":data["tariff_id"],"usage":data["usage"],"am":"2035-09-11","persons":"2","quota_club_id":str(cid)}
    try:
        page,payload=_native_confirm_form(staff,path,selection)
        assert "Einzelrechnung" in page.text
        assert staff.post(path,data=payload).status_code==303
        with SessionLocal.begin() as db:
            b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
            assert b.club_id==cid and b.billing=="invoice" and rules.native_rule_evidence_current(db,b)
            b.club.tariff_name="Fremder Tarif"
            assert not rules.native_rule_evidence_current(db,b)
    finally:
        with SessionLocal.begin() as db:
            db.execute(delete(ResourceBooking).where(ResourceBooking.resource_id==rid))
            db.delete(db.get(ResourceClub,cid))
