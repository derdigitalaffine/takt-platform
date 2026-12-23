"""Sourced payment triggers, independent claims and contract-effect condition."""
from datetime import datetime,timedelta,timezone
import json,re
import pytest
from sqlalchemy import select
from app import resource_payment_terms as terms,resource_price_rules as rules,resources,notify,mailtpl
from app.db import Resource,ResourceBooking,Payment,SessionLocal,to_local,utcnow,LawText
from conftest import client,csrf_of,settings
from test_resource_price_rules import matrix,session
from test_resource_rule_public import setup_public,revisions
from test_resource_deferred_actual import cleanup_actual_payments
from test_resources import confirm_link


def configure(matrix,with_cancel=False):
    staff,url,data=session(matrix);setup_public(matrix)
    payload=data|{"usage":"Fiktive Fälligkeit","amount":"112,00",
        "payment_rent_trigger":"demand","payment_rent_days":"0","payment_rent_locator":"§ 4 Entgelt nach Anforderung",
        "payment_deposit_trigger":"before_start","payment_deposit_days":"1","payment_deposit_locator":"§ 5 Kaution vor Nutzung",
        "payment_deposit_effective":"1"}
    if with_cancel:
        from test_resource_cancellation_policy import terms as cancellation_fields
        payload|=cancellation_fields()
    assert staff.post(url,data=payload).status_code==303
    v={"room_key":"all","tariff_id":data["tariff_id"],"usage":payload["usage"],"am":"2035-09-11","persons":"2"}
    return staff,url,payload,v


def test_explicit_local_wall_time_and_missing_facts():
    policy={"trigger":"demand","days":0,"source_locator":"§ 1"}
    now=datetime(2035,9,12,12)
    assert terms.due_instant(policy,now,"2035-09-11T10:15",now=now)==datetime(2035,9,11,8,15)
    assert terms.due_instant(policy|{"days":2},now,"2035-09-11T10:15",now=now)==datetime(2035,9,13,8,15)
    assert terms.due_instant(policy|{"trigger":"before_start","days":1},datetime(2036,3,30,8))==datetime(2036,3,29,9)
    for invalid in ("2035-09-11","2036-03-30T02:30","2035-09-13T10:15",""):
        with pytest.raises(ValueError):terms.due_instant(policy,now,invalid,now=now)
    with pytest.raises(ValueError):terms.from_form({"payment_rent_trigger":"demand","payment_rent_locator":"§ 3"})
    with pytest.raises(ValueError):terms.canonical({"rent":policy,"deposit":None,"deposit_effectiveness":True})


def test_quote_source_and_required_components(matrix):
    staff,url,payload,v=configure(matrix)
    with SessionLocal() as db:
        r=db.get(Resource,matrix[0]);before=set(db.scalars(select(Payment.id)).all())
        q=rules.quote_rule_booking(db,r,v)
        n=rules.quote_native_request(db,r,v,1)
        assert q["payment_terms"]==n["payment_terms"]
        assert q["payment_terms"]["rent_cents"]==11900 and q["payment_terms"]["deposit_cents"]==1500
        assert q["payment_terms"]["policy"]["deposit_effectiveness"]
        assert set(db.scalars(select(Payment.id)).all())==before
        rule=db.scalar(select(rules.ResourcePriceRule).where(rules.ResourcePriceRule.usage==payload["usage"]))
        assert rules.policies.form_values(rule.policy_json)["payment_rent_days"]=="0"
    invalid=payload|{"usage":"Nur ein Bestandteil","payment_deposit_trigger":"","payment_deposit_days":"","payment_deposit_locator":"","payment_deposit_effective":""}
    assert staff.post(url,data=invalid).status_code==303
    with SessionLocal() as db:
        with pytest.raises(ValueError,match="jeden feststehenden Zahlungsbestandteil"):
            rules.quote_rule_booking(db,db.get(Resource,matrix[0]),v|{"usage":"Nur ein Bestandteil"})


def setup_booking(matrix,monkeypatch,with_cancel=False):
    staff,url,payload,v=configure(matrix,with_cancel)
    rid,slug=matrix[:2]
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    monkeypatch.setattr(notify,"process_queue",lambda *args,**kw:0)
    c=client();page=c.get(f"/r/{slug}")
    raw=v|{"csrf":csrf_of(page.text),"action":"preview"}
    p=c.post(f"/r/{slug}/book",data=raw)
    assert p.status_code==200 and "Noch keine Zahlungsforderung" in p.text and "§ 5 Kaution vor Nutzung" in p.text
    form=raw|revisions(p.text)|{"action":"book","accept_price":"1","terms":"1","name":"Fiktiv","title":"Fiktiv","email":"terms@example.org"}
    assert c.post(f"/r/{slug}/book",data=form).status_code==303
    assert c.get(confirm_link(form["email"])).status_code==303
    with SessionLocal() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
        assert b.status=="requested" and rules.public_rule_evidence_current(db,b)
        bid,token=b.id,b.token
    detail=f"/resources/bookings/{bid}"
    page=staff.get(detail);assert staff.post(detail+"/decide",data={"csrf":csrf_of(page.text),"accept":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert b.status=="confirmed" and not b.payment_id and not b.deposit_payment_id
        assert terms.record(db,b)[1]["entries"]==[]
        assert resources.new_payment(db,[b]) is None
        assert "gesondert dokumentiert" in resources._values(db,b)["zahl_hinweis"]
    return staff,c,bid,token,detail


def issue(staff,detail,part,raw):
    path=detail+"/faelligkeit/"+part
    page=staff.get(path);assert page.status_code==200
    raw=raw|{"csrf":csrf_of(page.text),"reference":"Fiktiver Nachweis","reason":"Fiktiver Vorgang"}
    checked=staff.post(path+"/pruefen",data=raw)
    assert checked.status_code==200,checked.text[-1000:]
    rev=re.search(r'name="assessment_revision" value="([a-f0-9]{64})"',checked.text)[1]
    form=raw|{"csrf":csrf_of(checked.text),"assessment_revision":rev,"confirm_assessment":"1"}
    assert staff.post(path+"/festsetzen",data=form|{"confirm_assessment":"0"}).status_code==422
    assert staff.post(path+"/festsetzen",data=form|{"reference":"Abweichender Nachweis"}).status_code==409
    assert staff.post(path+"/festsetzen",data=form).status_code==303
    assert staff.post(path+"/festsetzen",data=form).status_code==303


def test_confirm_and_independently_issue_rent_then_deposit(matrix,cleanup_actual_payments,monkeypatch):
    staff,c,bid,token,detail=setup_booking(matrix,monkeypatch)
    page=c.get(f"/r/b/{token}")
    assert "Noch keine entsprechende Zahlungsforderung" in page.text and "Kautionszahlung" in page.text
    assert c.get(detail+"/faelligkeit/rent").status_code!=200
    event=(to_local(utcnow())-timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M")
    issue(staff,detail,"rent",{"event_at":event})
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        p=b.payment;assert p.amount_cents==11900 and p.deposit_cents==0 and p.due_at==terms.utc_from_local(event)
        assert not b.deposit_payment_id
        assert len(terms.record(db,b)[1]["entries"])==1
        p.status="paid";p.method="cash";db.flush()
        assert resources._refund_deposit(db,b,{},0,"Fiktiv")=="Kaution war nicht bezahlt – nichts zu erstatten."
        db.rollback()
    assert "Bei Zahlungsverzug prüft die Verwaltung" in c.get(f"/r/b/{token}").text
    issue(staff,detail,"deposit",{})
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=b.deposit_payment
        assert p.amount_cents==1500 and p.deposit_cents==1500 and p.id!=b.payment_id
        assert p.due_at==b.starts_at-timedelta(days=1)
        assert len(terms.record(db,b)[1]["entries"])==2
        assert db.scalars(select(Payment).where(Payment.subject_id==bid,Payment.kind.in_(("resource","resource_deposit")))).all()
        assert len(db.scalars(select(Payment).where(Payment.subject_id==bid,Payment.kind.in_(("resource","resource_deposit")))).all())==2


def test_changed_law_blocks_new_forderung(matrix,cleanup_actual_payments,monkeypatch):
    staff,c,bid,token,detail=setup_booking(matrix,monkeypatch)
    path=detail+"/faelligkeit/deposit";page=staff.get(path);assert page.status_code==200
    raw={"csrf":csrf_of(page.text),"reference":"Fiktiv","reason":"Fiktiv"}
    checked=staff.post(path+"/pruefen",data=raw);assert checked.status_code==200
    rev=re.search(r'name="assessment_revision" value="([a-f0-9]{64})"',checked.text)[1]
    with SessionLocal.begin() as db:
        db.get(LawText,matrix[2]).body_md+="\nFiktive Änderung"
    assert staff.post(path+"/festsetzen",data=raw|{"assessment_revision":rev,"confirm_assessment":"1"}).status_code==409
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);assert b.status=="confirmed" and b.deposit_payment_id is None and b.payment_id is None


def test_dms_failed_store_rolls_back_claim_and_keeps_open_record(matrix,cleanup_actual_payments,monkeypatch):
    from app import dms
    from app.db import DmsRecord
    settings(module_dms="1")
    staff,c,bid,token,detail=setup_booking(matrix,monkeypatch)
    path=detail+"/faelligkeit/deposit"
    page=staff.get(path)
    raw={"csrf":csrf_of(page.text),"reference":"Fiktive Akte","reason":"Fiktiver Nachweis"}
    checked=staff.post(path+"/pruefen",data=raw)
    rev=re.search(r'name="assessment_revision" value="([a-f0-9]{64})"',checked.text)[1]
    form=raw|{"assessment_revision":rev,"confirm_assessment":"1"}
    stored_paths=[];original=dms._store
    def fail_after_store(*args,**kwargs):
        result=original(*args,**kwargs)
        stored_paths.extend(kwargs.get("written_paths",[]))
        raise OSError("Fiktiver Fehler")
    monkeypatch.setattr(dms,"_store",fail_after_store)
    assert staff.post(path+"/festsetzen",data=form).status_code==409
    assert stored_paths and all(not p.exists() for p in stored_paths)
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert not b.deposit_payment_id and not terms.record(db,b)[1]["entries"]
        assert not db.scalars(select(Payment).where(Payment.subject_id==bid,Payment.kind=="resource_deposit")).all()
        record=db.scalar(select(DmsRecord).where(DmsRecord.booking_id==bid))
        assert record.closed_at is None and record.retention_until is None
    monkeypatch.setattr(dms,"_store",original)
    assert staff.post(path+"/festsetzen",data=form).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);record=db.scalar(select(DmsRecord).where(DmsRecord.booking_id==bid))
        assert b.deposit_payment_id and b.payment_id is None
        assert len([f for f in record.files if "Fälligkeitsnachweis" in f.name and f.sha256])==1
        assert record.closed_at is None
    assert "Fiktive Akte" not in c.get(f"/r/b/{token}").text


def test_native_rule_quote_and_deposit_first_independent(matrix,cleanup_actual_payments,monkeypatch):
    from test_resource_price_rules import _native_confirm_form
    staff,url,payload,v=configure(matrix)
    with SessionLocal.begin() as db:db.get(Resource,matrix[0]).terms_text=""
    path=f"/resources/{matrix[0]}/buchungsanfrage-mit-preis"
    page,form=_native_confirm_form(staff,path,v)
    assert "Noch keine Zahlungsforderung" in page.text
    response=staff.post(path,data=form)
    assert response.status_code==303
    detail=response.headers["location"];bid=int(detail.rsplit("/",1)[-1])
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);assert rules.native_rule_evidence_current(db,b) and b.payment_id is None
    page=staff.get(detail)
    assert staff.post(detail+"/decide",data={"csrf":csrf_of(page.text),"accept":"1"}).status_code==303
    issue(staff,detail,"deposit",{})
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);assert b.deposit_payment_id and not b.payment_id
    event=(to_local(utcnow())-timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M")
    issue(staff,detail,"rent",{"event_at":event})
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);assert len(terms.record(db,b)[1]["entries"])==2 and b.payment.amount_cents==11900
        assert b.deposit_payment.amount_cents==1500


def test_schema_addition_preserves_old_booking_and_is_idempotent(matrix,tmp_path,monkeypatch):
    import sqlite3
    from sqlalchemy import create_engine,text
    from app import db as schema
    with SessionLocal.begin() as db:
        b=ResourceBooking(resource_id=matrix[0],ref="OLD-FIKTIV",token="old-fiktiv-term",mode="day",status="confirmed",
            starts_at=datetime(2035,9,11),ends_at=datetime(2035,9,12),name="Fiktiv",
            total_cents=1234,deposit_cents=55,rule_inputs_json="{}",pricing_basis="legacy")
        db.add(b);db.flush();bid=b.id
    target=tmp_path/"migration.db"
    with sqlite3.connect(target) as out:
        connection=schema.engine.raw_connection()
        try:connection.driver_connection.backup(out)
        finally:connection.close()
        out.execute("ALTER TABLE resource_bookings DROP COLUMN payment_terms_record_json")
        old=out.execute("SELECT ref,status,pricing_basis,total_cents,deposit_cents,rule_inputs_json FROM resource_bookings WHERE id=?",(bid,)).fetchone()
    engine=create_engine(f"sqlite:///{target}")
    monkeypatch.setattr(schema,"engine",engine)
    try:
        schema._migrate();schema._migrate()
        with engine.connect() as conn:
            actual=conn.execute(text("SELECT ref,status,pricing_basis,total_cents,deposit_cents,rule_inputs_json,payment_terms_record_json FROM resource_bookings WHERE id=:bid"),{"bid":bid}).one()
            assert tuple(actual)==old+("{}",)
    finally:engine.dispose()


def test_source_cancellation_before_deposit_claim_refunds_only_received_rent(matrix,cleanup_actual_payments,monkeypatch):
    from app import resource_cancellation as cancellation
    staff,c,bid,token,detail=setup_booking(matrix,monkeypatch,with_cancel=True)
    event=(to_local(utcnow())-timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M")
    issue(staff,detail,"rent",{"event_at":event})
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=b.payment;p.method="cash";p.status="paid";p.paid_at=utcnow()
        db.flush()
        draft,rev=cancellation.preview(db,b)
        assert draft["fee_cents"]==0 and draft["deposit_payment"] is None
        assert draft["refund_plan"][0]["amount_cents"]==11900 and draft["refund_plan"][0]["payment_id"]==p.id
        assert resources._refund_deposit(db,b,{},0,"Fiktiv")=="Kaution war nicht bezahlt – nichts zu erstatten."


def test_pdf_and_payment_page_use_local_time_and_hide_internal_proof(matrix,cleanup_actual_payments,monkeypatch):
    from io import BytesIO
    from pypdf import PdfReader
    staff,c,bid,token,detail=setup_booking(matrix,monkeypatch)
    event=(to_local(utcnow())-timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M")
    issue(staff,detail,"rent",{"event_at":event})
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=b.payment
        label=to_local(p.due_at).strftime("%d.%m.%Y %H:%M Uhr")
        assert label in resources.pay._mail_values(db,p)["zahlbar_bis"]
        page=c.get(f"/pay/{p.token}")
        assert label in page.text
        pdf=resources.confirmation_pdf(db,b)
        text=" ".join(" ".join(page.extract_text() for page in PdfReader(BytesIO(pdf)).pages).split())
        assert "Belegte Fälligkeit" in text and "§ 4 Entgelt nach Anforderung" in text and "Fälligkeitsnachweis" not in text
        assert "Fiktiver Nachweis" not in text and label in text


def test_source_claim_integrity_and_generic_cancel_are_guarded(matrix,cleanup_actual_payments,monkeypatch):
    staff,c,bid,token,detail=setup_booking(matrix,monkeypatch)
    issue(staff,detail,"deposit",{})
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=b.deposit_payment
        pid,ptoken=p.id,p.token
        assert terms.protected_claim(db,p) and terms.claim_valid(db,p)
        assert not resources.pay.cancel(db,p,"Fiktiv","Unbelegte direkte Aufhebung")
        assert p.status=="open"
        p.amount_cents+=1
        db.flush()
        assert not terms.claim_valid(db,p) and not resources.pay.request_payment(db,p)
    assert c.get(f"/pay/{ptoken}").status_code==409
    page=staff.get(f"/payments/{pid}")
    assert page.status_code==200 and 'name="note" placeholder="Grund (optional)"' not in page.text
    assert staff.post(f"/payments/{pid}/paid",data={"csrf":csrf_of(page.text),"method":"cash"}).status_code==303
    with SessionLocal() as db:assert db.get(Payment,pid).status=="open"


def test_concurrent_faelligkeit_posts_create_at_most_one_claim(matrix,cleanup_actual_payments,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from conftest import login
    from test_resource_price_rules import ADMIN
    staff,c,bid,token,detail=setup_booking(matrix,monkeypatch)
    path=detail+"/faelligkeit/deposit"
    page=staff.get(path)
    raw={"reference":"Fiktiver Nachweis","reason":"Fiktive Dokumentation"}
    preview=staff.post(path+"/pruefen",data=raw|{"csrf":csrf_of(page.text)})
    assert preview.status_code==200
    rev=re.search(r'name="assessment_revision" value="([a-f0-9]{64})"',preview.text)[1]
    clients=[login(*ADMIN),login(*ADMIN)]
    csrf=[csrf_of(cl.get(path).text) for cl in clients]
    barrier=Barrier(2)
    def send(index):
        barrier.wait(timeout=5)
        return clients[index].post(path+"/festsetzen",data=raw|{"csrf":csrf[index],"assessment_revision":rev,"confirm_assessment":"1"}).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        result=list(pool.map(send,(0,1)))
    assert result==[303,303],result
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert b.deposit_payment_id is not None and b.payment_id is None
        assert len(terms.record(db,b)[1]["entries"])==1
        assert len(db.scalars(select(Payment).where(Payment.subject_id==bid,Payment.kind=="resource_deposit")).all())==1


def test_duration_quote_revision_binds_separate_forderung_configuration(matrix):
    staff,url,payload,v=configure(matrix)
    with SessionLocal.begin() as db:
        r=db.get(Resource,matrix[0]);r.units="day,hour";r.slot_minutes=15;r.min_minutes=15
        r.pay_methods="transfer"
    specific=payload|{"usage":"Fiktive Stunde mit Fälligkeit","state":"duration","amount":"","duration_mode":"hour",
                      "duration_method_1":"hour_started","duration_amount_1":"30,00","duration_locator_1":"§ 2 Stunden"}
    assert staff.post(url,data=specific).status_code==303
    choice=v|{"usage":specific["usage"],"mode":"hour","time_from":"09:00","time_to":"10:00"}
    with SessionLocal.begin() as db:
        r=db.get(Resource,matrix[0]);p=rules.quote_rule_booking(db,r,choice);n=rules.quote_native_request(db,r,choice,1)
        r.pay_methods="cash";db.flush()
        q=rules.quote_rule_booking(db,r,choice);m=rules.quote_native_request(db,r,choice,1)
        assert p["total"]==q["total"] and n["total"]==m["total"]
        assert p["revision"]!=q["revision"] and n["revision"]!=m["revision"]
        assert q["payment_terms"]["rent_methods"]=="cash"
