"""Actual costs are unknown at booking, never an assumed zero."""
import json
import re
import pytest
from app import resource_price_rules as rules, resources
from app.db import Resource, ResourceExtra, ResourceBooking, SessionLocal, User
from conftest import client, csrf_of, settings
from test_resource_price_rules import matrix, session, _native_request_setup
from test_resource_rule_public import setup_public, revisions
from test_resources import confirm_link
from sqlalchemy import select


def configure(matrix,public=True):
    staff,url,data=session(matrix)
    if public:
        setup_public(matrix)
        path=f"/resources/{matrix[0]}/buchungsanfrage-mit-preis"
    else:
        _,path,_=_native_request_setup(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0])
        res.extras.extend([ResourceExtra(name="Messstrom",price_cents=9999,mandatory=True),
                           ResourceExtra(name="Fremdreinigung",price_cents=9999,mandatory=False)])
        db.flush()
        ids=[x.id for x in res.extras[-2:]]
    payload=data|{"usage":"Istkosten","amount":"100,00",
        "rule_extra_id_1":str(ids[0]),"rule_extra_mode_1":"required","rule_extra_locator_1":"§ 3 Messstrom",
        "rule_extra_actual_1":"meter","rule_extra_rate_1":"0,30","rule_extra_unit_1":"kWh",
        "rule_extra_id_2":str(ids[1]),"rule_extra_mode_2":"optional","rule_extra_locator_2":"§ 4 Reinigung",
        "rule_extra_actual_2":"invoice"}
    assert staff.post(url,data=payload).status_code==303
    selection={"room_key":"all","tariff_id":data["tariff_id"],"usage":"Istkosten","am":"2035-09-11","persons":"2",
               f"extra_{ids[0]}":"1",f"extra_{ids[1]}":"1"}
    return staff,path,selection,ids,payload


def test_public_actual_costs_separate_from_known_amount_and_explicit_consent(matrix,cleanup_actual_payments,monkeypatch):
    from app import notify
    staff,path,selection,ids,payload=configure(matrix)
    rid,slug=matrix[:2]
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    with SessionLocal() as db:
        res=db.get(Resource,rid)
        q=rules.quote_rule_booking(db,res,selection)
        assert len(q["deferred_extras"])==2 and q["deferred_extras"][0]["actual"]["rate_cents"]==30
        assert all(x["label"] not in ("Messstrom","Fremdreinigung") for x in q["lines"])
        assert q["total"]==sum(x["cents"] for x in q["lines"])
        assert all(x["sources"][0]["law_id"]==matrix[2] for x in q["deferred_extras"])
        optional=rules.quote_rule_booking(db,res,selection|{f"extra_{ids[1]}":"0"})
        assert len(optional["deferred_extras"])==1 and optional["revision"]!=q["revision"]
    with client() as c:
        home=c.get(f"/r/{slug}")
        endpoint=f"/r/{slug}/book"
        checked=c.post(endpoint,data=selection|{"csrf":csrf_of(home.text),"action":"preview"})
        assert checked.status_code==200 and "Zusätzliche Istkosten noch offen" in checked.text and "0,30" in checked.text
        form=selection|revisions(checked.text)|{"csrf":csrf_of(checked.text),"action":"book","accept_price":"1","terms":"1",
          "name":"Fiktiv","title":"Test","email":"actual-test@example.org"}
        assert c.post(endpoint,data=form).status_code==409
        result=c.post(endpoint,data=form|{"accept_deferred":"1"})
        assert result.status_code==303
        assert c.get(confirm_link(form["email"])).status_code==303
        with SessionLocal() as db:
            b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).one()
            bid=b.id
            assert b.status=="requested" and not b.payment_id and rules.public_rule_evidence_current(db,b)
            assert len(resources.deferred_extras_of(b))==2
        page=c.get(f"/r/b/{b.token}")
        assert "Zusätzliche Istkosten noch offen" in page.text and "Feststehender Betrag" in page.text
    detail=staff.get(f"/resources/bookings/{bid}")
    assert "Zusätzliche Istkosten noch offen" in detail.text
    calls=[]
    monkeypatch.setattr(resources,"_finalize",lambda db,b:calls.append(b.id))
    assert staff.post(f"/resources/bookings/{bid}/decide",data={"csrf":csrf_of(detail.text),"accept":"1"}).status_code==303
    from app import resource_actual_costs as actual
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert b.status=="confirmed" and actual.sealed(b)["entries"]==[] and calls==[bid]


def test_native_actual_requires_explicit_acknowledgement(matrix):
    staff,path,selection,ids,payload=configure(matrix,public=False)
    page=staff.get(path,params=selection)
    assert page.status_code==200 and "Zusätzliche Istkosten noch offen" in page.text
    rev=re.search(r'name="revision" value="([a-f0-9]{64})"',page.text)[1]
    form=selection|{"csrf":csrf_of(page.text),"revision":rev,"name":"Fiktiv"}
    assert staff.post(path,data=form).status_code==409
    assert staff.post(path,data=form|{"accept_deferred":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==matrix[0])).one()
        assert rules.native_rule_evidence_current(db,b)
        assert len(resources.deferred_extras_of(b))==2 and b.status=="requested"


@pytest.fixture
def cleanup_actual_payments(matrix):
    from app.db import Payment,DmsRecord,Notification,get_settings,set_setting
    with SessionLocal() as db:
        before=set(db.scalars(select(Payment.id)))
        before_dms=set(db.scalars(select(DmsRecord.id)))
        before_mail=set(db.scalars(select(Notification.id)))
        mail_settings={k:get_settings(db).get(k,"") for k in ("smtp_host","mail_from")}
    yield
    with SessionLocal.begin() as db:
        for obj in db.scalars(select(Payment)).all():
            if obj.id not in before:db.delete(obj)
        for obj in db.scalars(select(DmsRecord)).all():
            if obj.id not in before_dms:db.delete(obj)
        for obj in db.scalars(select(Notification)).all():
            if obj.id not in before_mail:db.delete(obj)
        for key,value in mail_settings.items():set_setting(db,key,value)


def test_post_use_separate_actual_payment_and_explicit_zero(matrix,cleanup_actual_payments,monkeypatch):
    from datetime import timedelta
    from app import notify, routes_resources, resource_actual_costs as actual, dms
    from app.db import Payment,to_local
    staff,path,selection,ids,payload=configure(matrix)
    rid,slug=matrix[:2]
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org",module_dms="1")
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    with client() as c:
        home=c.get(f"/r/{slug}")
        endpoint=f"/r/{slug}/book"
        checked=c.post(endpoint,data=selection|{"csrf":csrf_of(home.text),"action":"preview"})
        form=selection|revisions(checked.text)|{"csrf":csrf_of(checked.text),"action":"book","accept_price":"1","terms":"1",
          "name":"Fiktiv","title":"Test","email":"actual-settle@example.org","accept_deferred":"1"}
        assert c.post(endpoint,data=form).status_code==303
        assert c.get(confirm_link(form["email"])).status_code==303
        with SessionLocal() as db:
            b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).one()
            bid,token=b.id,b.token
        detail=f"/resources/bookings/{bid}"
        page=staff.get(detail)
        assert staff.post(detail+"/decide",data={"csrf":csrf_of(page.text),"accept":"1"}).status_code==303
        with SessionLocal() as db:
            b=db.get(ResourceBooking,bid)
            assert b.status=="confirmed" and b.payment_id and actual.sealed(b)["entries"]==[]
            base_id,known=b.payment_id,b.total_cents
            base_amount=b.payment.amount_cents
            future=b.ends_at+timedelta(days=1)
        meter=detail+f"/istkosten/{ids[0]}"
        assert staff.get(meter).status_code==409
        monkeypatch.setattr(actual,"utcnow",lambda:future)
        monkeypatch.setattr(routes_resources,"utcnow",lambda:future)
        page=staff.get(meter)
        assert page.status_code==200 and "0,30" in page.text
        due=(to_local(future).date()+timedelta(days=7)).isoformat()
        raw={"csrf":csrf_of(page.text),"reading_start":"20,125","reading_end":"23,625","reference":"Fiktiv Z1",
             "reason":"Fiktive Zählerablesung","due_date":due,"due_reason":"Belegte Fälligkeit"}
        checked=staff.post(meter+"/pruefen",data=raw)
        assert checked.status_code==200 and "1,05" in checked.text and "3,5" in checked.text
        rev=re.search(r'name="assessment_revision" value="([a-f0-9]{64})"',checked.text)[1]
        submit=raw|{"csrf":csrf_of(checked.text),"assessment_revision":rev,"confirm_assessment":"1"}
        assert staff.post(meter+"/festsetzen",data=submit|{"confirm_assessment":""}).status_code==422
        assert staff.post(meter+"/festsetzen",data=submit|{"reading_end":"23,626"}).status_code==409
        stored_paths=[]
        original_store=dms._store
        def fail_after_store(*args,**kwargs):
            result=original_store(*args,**kwargs)
            stored_paths.extend(kwargs.get("written_paths") or [])
            raise OSError("Fiktiver Fehler nach Ablage")
        monkeypatch.setattr(dms,"_store",fail_after_store)
        assert staff.post(meter+"/festsetzen",data=submit).status_code==409
        assert stored_paths and all(not p.exists() for p in stored_paths)
        with SessionLocal() as db:
            b=db.get(ResourceBooking,bid)
            assert actual.records(b)==[] and not db.scalars(select(Payment).where(Payment.kind=="resource_actual",Payment.subject_id==bid)).all()
        monkeypatch.setattr(dms,"_store",original_store)
        result=staff.post(meter+"/festsetzen",data=submit)
        assert result.status_code==303,result.text[-3000:]
        assert staff.post(meter+"/festsetzen",data=submit).status_code==303
        with SessionLocal() as db:
            b=db.get(ResourceBooking,bid);records=actual.records(b)
            assert len(records)==1 and records[0]["amount_cents"]==105
            p=actual.payment_for(db,b,records[0])
            assert p and p.kind=="resource_actual" and p.amount_cents==105 and to_local(p.due_at).date().isoformat()==due
            pid=p.id;ptoken=p.token
            assert b.total_cents==known and b.payment_id==base_id and b.payment.amount_cents==base_amount
            assert len([p for p in resources.payments_of(db,b) if p.kind=="resource_actual"])==1
            from app.db import DmsRecord
            record=db.scalar(select(DmsRecord).where(DmsRecord.booking_id==b.id))
            assert record is not None and record.closed_at is None and any("Istkostenfestsetzung" in f.name and f.sha256 for f in record.files)
            resources.on_actual_payment(db,p,"overdue")
            assert b.status=="confirmed"
        cleaning=detail+f"/istkosten/{ids[1]}"
        zero=staff.get(cleaning)
        data={"csrf":csrf_of(zero.text),"amount":"0,00","reference":"Fiktiv R1","reason":"Keine Reinigung angefallen","zero_confirm":"1"}
        assert staff.post(cleaning+"/pruefen",data=data|{"zero_confirm":""}).status_code==422
        checked=staff.post(cleaning+"/pruefen",data=data)
        assert checked.status_code==200 and "Keine Zahlung wird angelegt" in checked.text
        rev=re.search(r'name="assessment_revision" value="([a-f0-9]{64})"',checked.text)[1]
        assert staff.post(cleaning+"/festsetzen",data=data|{"csrf":csrf_of(checked.text),"assessment_revision":rev,"confirm_assessment":"1"}).status_code==303
        with SessionLocal() as db:
            b=db.get(ResourceBooking,bid)
            assert not actual.open_extras(b) and len(actual.records(b))==2
            assert actual.records(b)[1]["payment_id"] is None
            assert len([p for p in resources.payments_of(db,b) if p.kind=="resource_actual"])==1
        view=c.get(f"/r/b/{token}")
        assert ptoken in view.text and "1,05" in view.text and "Fiktiv Z1" not in view.text and "Fiktive Zählerablesung" not in view.text
        assert "Zusätzliche Istkosten noch offen" not in view.text


def test_actual_cost_concurrent_settlement_and_tamper_are_fail_closed(matrix,cleanup_actual_payments,monkeypatch):
    from datetime import timedelta
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app import resource_actual_costs as actual
    from app.db import Payment,LawText,to_local
    staff,path,selection,ids,payload=configure(matrix,public=False)
    page=staff.get(path,params=selection)
    rev=re.search(r'name="revision" value="([a-f0-9]{64})"',page.text)[1]
    result=staff.post(path,data=selection|{"csrf":csrf_of(page.text),"revision":rev,"name":"Fiktiv","accept_deferred":"1"})
    assert result.status_code==303
    detail=result.headers["location"]
    bid=int(detail.rsplit("/",1)[1])
    monkeypatch.setattr(resources,"_finalize",lambda *a:None)
    page=staff.get(detail)
    assert staff.post(detail+"/decide",data={"csrf":csrf_of(page.text),"accept":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);future=b.ends_at+timedelta(days=1)
    monkeypatch.setattr(actual,"utcnow",lambda:future)
    raw={"reading_start":"1,000","reading_end":"2,005","reference":"Fiktiver Nachweis","reason":"Test",
         "due_date":(to_local(future).date()+timedelta(days=7)).isoformat(),"due_reason":"Testfrist"}
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);actor=db.get(User,1)
        with pytest.raises(ValueError):
            actual.preview(db,b,ids[0],actor,raw|{"reading_start":"1,0001"})
        with pytest.raises(ValueError):
            actual.preview(db,b,ids[0],actor,raw|{"reading_end":"0"})
        draft,rev,_=actual.preview(db,b,ids[0],actor,raw)
        assert draft["amount_cents"]==30
    barrier=Barrier(2)
    def attempt():
        with SessionLocal() as db:
            barrier.wait(timeout=5)
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
            b=db.get(ResourceBooking,bid);actor=db.get(User,1)
            try:
                actual.settle(db,b,ids[0],actor,raw,rev)
                db.commit()
                return True
            except ValueError:
                db.rollback()
                return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:attempt(),range(2)))
    assert sorted(results)==[False,True]
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);actor=db.get(User,1)
        assert len(actual.records(b))==1 and len(db.scalars(select(Payment).where(Payment.kind=="resource_actual",Payment.subject_id==bid)).all())==1
        saved=b.actual_settlement_json
        bad=json.loads(saved);bad["entries"]=[];b.actual_settlement_json=json.dumps(bad)
        with pytest.raises(ValueError,match="Historie"):
            actual.preview(db,b,ids[1],actor,{"amount":"5,00","reference":"Fiktiv","reason":"Fiktiv","due_date":raw["due_date"],"due_reason":"Fiktiv"})
        b.actual_settlement_json=saved
        db.get(LawText,matrix[2]).body_md+="\nGeänderte Testquelle"
        with pytest.raises(ValueError,match="Rechtsgrundlage"):
            actual.preview(db,b,ids[1],actor,{"amount":"5,00","reference":"Fiktiv","reason":"Fiktiv","due_date":raw["due_date"],"due_reason":"Fiktiv"})
