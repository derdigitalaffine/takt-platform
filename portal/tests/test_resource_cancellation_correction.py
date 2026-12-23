"""Only unpaid, explicitly sourced reductions; the original fee remains historical."""
import re
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
import pytest
from sqlalchemy import select
from app import resource_cancellation as cancel,resource_cancellation_correction as correction,resources,resource_price_rules as rules,payments as pay,notify
from app.db import Resource,ResourceBooking,Payment,Notification,DmsRecord,LawText,SessionLocal,User,to_local
from conftest import client,csrf_of,settings
from test_resource_price_rules import matrix,session
from test_resource_rule_public import setup_public,revisions
from test_resource_cancellation_policy import terms
from test_resource_deferred_actual import cleanup_actual_payments
from test_resources import confirm_link


@pytest.fixture
def corrected_setup(matrix,cleanup_actual_payments,monkeypatch):
    staff,url,data=session(matrix);setup_public(matrix)
    rid,slug=matrix[:2]
    with SessionLocal.begin() as db:db.get(Resource,rid).pay_methods="transfer"
    payload=data|{"usage":"Berichtigungstest","amount":"100,00"}|terms()
    for i,kind in enumerate(("relet","hardship","discretion"),1):
        payload|={f"cancel_correction_kind_{i}":kind,f"cancel_correction_locator_{i}":f"§ 9 Abs. {i}",
                  f"cancel_correction_authority_{i}":"Fiktive zuständige Stelle",f"cancel_correction_terms_{i}":"Fiktive belegte Voraussetzungen"}
    assert staff.post(url,data=payload).status_code==303
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org",module_dms="1")
    c=client();home=c.get(f"/r/{slug}")
    selection={"room_key":"all","tariff_id":data["tariff_id"],"usage":payload["usage"],"am":"2035-09-11","persons":"2"}
    checked=c.post(f"/r/{slug}/book",data=selection|{"csrf":csrf_of(home.text),"action":"preview"})
    form=selection|revisions(checked.text)|{"csrf":csrf_of(checked.text),"action":"book","accept_price":"1","terms":"1",
                                         "name":"Fiktiv","title":"Test","email":"correction-test@example.org"}
    assert c.post(f"/r/{slug}/book",data=form).status_code==303
    assert c.get(confirm_link(form["email"])).status_code==303
    with SessionLocal() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid));bid,token=b.id,b.token;at=b.starts_at-timedelta(days=6)
    detail=f"/resources/bookings/{bid}"
    page=staff.get(detail);assert staff.post(detail+"/decide",data={"csrf":csrf_of(page.text),"accept":"1"}).status_code==303
    monkeypatch.setattr(cancel,"utcnow",lambda:at)
    monkeypatch.setattr(correction,"utcnow",lambda:at+timedelta(hours=1))
    page=staff.get(detail+"/absage-pruefen")
    rev=re.search(r'name="cancel_revision" value="([a-f0-9]{64})"',page.text)[1]
    assert staff.post(detail+"/cancel",data={"csrf":csrf_of(page.text),"cancel_revision":rev,"confirm_cancel":"1","reason":"Fiktiv"}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=cancel.payment_for(db,b)
        assert b.status=="cancelled" and p.amount_cents==5000 and p.status=="open"
        old_id=p.id
    return staff,c,detail,bid,token,old_id,at


def prepare(staff,path,at,kind="discretion",expected=200,**extra):
    page=staff.get(path);assert page.status_code==200
    raw={"csrf":csrf_of(page.text),"action":"preview","kind":kind,"authority":"Fiktive zuständige Stelle",
         "reference":"Aktenbeleg Fiktiv", "reason":"Fiktive geprüfte Voraussetzungen","cash_confirm":"1"}|extra
    if kind=="discretion" and not extra.get("new_amount"):
        raw|={"new_amount":"25,00","due_date":(to_local(at).date()+timedelta(days=7)).isoformat(),"due_reason":"§ 9 Fälligkeit"}
    r=staff.post(path,data=raw);assert r.status_code==expected,r.text[-3000:]
    if expected!=200:return
    rev=re.search(r'name="revision" value="([a-f0-9]{64})"',r.text)[1]
    return raw|{"csrf":csrf_of(r.text),"action":"settle","revision":rev,"confirm_correction":"1"}


def test_two_downward_corrections_preserve_old_fees_and_stop_stale_mail(corrected_setup):
    staff,c,detail,bid,token,pid,at=corrected_setup;path=detail+"/absage-berichtigen"
    form=prepare(staff,path,at)
    assert staff.post(path,data=form|{"cash_confirm":""}).status_code==409
    assert staff.post(path,data=form).status_code==303
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);old=db.get(Payment,pid);new=cancel.payment_for(db,b);new_id=new.id
        assert old.status=="cancelled" and new.amount_cents==2500 and len(cancel.decision_chain(b))==2
        assert cancel.related_booking(db,old) is b and not pay.mark_paid(db,old,"transfer","Fiktiv")
        old_mail=[n for n in db.scalars(select(Notification).where(Notification.kind=="pay_request")) if old.token in n.body]
        assert old_mail and all(n.status=="failed" and not notify._booking_delivery_allowed(db,n) for n in old_mail)
        assert cancel.decision_of(b)["draft"]["fee_cents"]==2500
    form=prepare(staff,path,at,kind="hardship")
    assert staff.post(path,data=form).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert len(cancel.decision_chain(b))==3 and cancel.decision_of(b)["draft"]["fee_cents"]==0 and cancel.payment_for(db,b) is None
        assert db.get(Payment,new_id).status=="cancelled" and db.get(Payment,pid).status=="cancelled"
        assert b.cancelled_at==at
        r=db.scalar(select(DmsRecord).where(DmsRecord.booking_id==bid))
        assert sum("Berichtigung Absagefestsetzung" in f.name for f in r.files)==2
    assert "berichtigt" in c.get(f"/r/b/{token}").text


def test_replacement_requires_exact_scope_and_preserves_no_new_fee(corrected_setup):
    staff,c,detail,bid,token,pid,at=corrected_setup;path=detail+"/absage-berichtigen"
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid)
        replacement=ResourceBooking(resource_id=b.resource_id,ref="RB-FIKTIV-ERSATZ",token="synthetic-replacement",
               starts_at=b.starts_at+timedelta(hours=1),ends_at=b.ends_at,mode=b.mode,unit_ids=b.unit_ids,status="confirmed",
               name="Fiktiver Nachnutzer")
        db.add(replacement);db.flush();rid=replacement.id
    prepare(staff,path,at,kind="relet",replacement_id=str(rid),expected=422)
    with SessionLocal.begin() as db:
        db.get(ResourceBooking,rid).starts_at=db.get(ResourceBooking,bid).starts_at
    form=prepare(staff,path,at,kind="relet",replacement_id=str(rid))
    assert staff.post(path,data=form).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert cancel.decision_of(b)["draft"]["fee_cents"]==0 and db.get(Payment,pid).status=="cancelled"
        assert cancel.corrections_of(b)[0]["draft"]["replacement"]["booking_id"]==rid


def test_manual_payment_race_and_source_change_fail_closed(corrected_setup):
    staff,c,detail,bid,token,pid,at=corrected_setup;path=detail+"/absage-berichtigen"
    form=prepare(staff,path,at)
    def paid():
        with SessionLocal.begin() as db:
            return pay.mark_paid(db,db.get(Payment,pid),"transfer","Fiktiver Kassenabgleich")
    with ThreadPoolExecutor(2) as pool:
        a=pool.submit(paid);q=pool.submit(staff.post,path,data=form)
        paid_result=a.result();status=q.result().status_code
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid)
        if paid_result:
            assert p.status=="paid" and len(cancel.decision_chain(b))==1 and status==409
        else:
            assert p.status=="cancelled" and len(cancel.decision_chain(b))==2 and status==303


def test_changed_source_and_dms_rollback_leave_original_open(corrected_setup,matrix,monkeypatch):
    from app import dms
    staff,c,detail,bid,token,pid,at=corrected_setup;path=detail+"/absage-berichtigen"
    form=prepare(staff,path,at)
    original=dms._store;written=[]
    def broken(*args,**kwargs):
        original(*args,**kwargs);written.extend(kwargs.get("written_paths") or [])
        raise OSError("Fiktiver Fehler")
    monkeypatch.setattr(dms,"_store",broken)
    assert staff.post(path,data=form).status_code==409
    assert written and all(not p.exists() for p in written)
    monkeypatch.setattr(dms,"_store",original)
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid)
        assert len(cancel.decision_chain(b))==1 and db.get(Payment,pid).status=="open"
        db.get(LawText,matrix[2]).body_md+="\nGeänderte Testgrundlage"
    assert staff.post(path,data=form).status_code==409
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert len(cancel.decision_chain(b))==1 and db.get(Payment,pid).status=="open"


def test_paid_fee_correction_creates_exact_refund_obligation_without_payment(corrected_setup,monkeypatch):
    from app import routes_resources
    staff,c,detail,bid,token,pid,at=corrected_setup;path=detail+"/absage-berichtigen"
    with SessionLocal.begin() as db:
        p=db.get(Payment,pid)
        assert pay.mark_paid(db,p,"transfer","Fiktiver Kassenabgleich",occurred_at=at+timedelta(minutes=10))
    form=prepare(staff,path,at,new_amount="25,00",due_date="",due_reason="")
    assert staff.post(path,data=form).status_code==303
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid)
        assert p.status=="paid" and p.refunded_cents==0 and cancel.payment_for(db,b) is None
        assert len(cancel.decision_chain(b))==2 and cancel.decision_of(b)["draft"]["retained_cents"]==2500
        row,revision=cancel.refund_preview(db,b,pid)
        assert row["remaining"]==2500
        assert pay.refund(db,p,2500,"Fiktiv") and p.refunded_cents==0
        assert db.scalar(select(DmsRecord).where(DmsRecord.booking_id==bid)).closed_at is None
    assert "Erstattung noch offen" in c.get(f"/r/b/{token}").text
    assert staff.get(path).status_code==409
    refund_path=detail+f"/absage-erstattung/{pid}"
    page=staff.get(refund_path);assert page.status_code==200
    data={"csrf":csrf_of(page.text),"revision":revision,"confirm_refund":"1","reference":"Fiktiver Kontoauszug"}
    now=at+timedelta(hours=3)
    monkeypatch.setattr(routes_resources,"utcnow",lambda:now)
    monkeypatch.setattr(pay,"utcnow",lambda:now)
    def local(t):return to_local(t).strftime("%Y-%m-%dT%H:%M")
    assert staff.post(refund_path,data=data|{"actual_datetime":local(at+timedelta(minutes=30))}).status_code==303
    with SessionLocal() as db:assert db.get(Payment,pid).refunded_cents==0
    assert staff.post(refund_path,data=data|{"actual_datetime":local(at+timedelta(hours=2))}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid)
        assert p.status=="partially_refunded" and p.refunded_cents==2500
        assert cancel.refunds_for_view(db,b)[0]["remaining"]==0
        assert db.scalar(select(DmsRecord).where(DmsRecord.booking_id==bid)).closed_at is not None
    assert staff.get(refund_path).status_code==409


def test_full_paid_fee_waiver_preserves_received_booking_and_blocks_generic_refund(corrected_setup):
    staff,c,detail,bid,token,pid,at=corrected_setup;path=detail+"/absage-berichtigen"
    with SessionLocal.begin() as db:
        assert pay.mark_paid(db,db.get(Payment,pid),"transfer","Fiktiv",occurred_at=at+timedelta(minutes=10))
    data=prepare(staff,path,at,kind="hardship")
    assert staff.post(path,data=data).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert cancel.decision_of(b)["draft"]["fee_cents"]==0
        assert cancel.refunds_for_view(db,b)[0]["remaining"]==5000
        assert cancel.payment_for(db,b) is None
    payment=staff.get(f"/payments/{pid}")
    assert payment.status_code==200 and "Historische Zahlung" in payment.text
    assert "Berichtigung und Erstattung am Buchungsvorgang prüfen" in payment.text
    assert f'action="/payments/{pid}/refund"' not in payment.text
    assert staff.post(f"/payments/{pid}/refund",data={"csrf":csrf_of(payment.text),"amount":"50,00","note":"Fiktiv"}).status_code==303
    with SessionLocal() as db:
        p=db.get(Payment,pid)
        assert p.refunded_cents==0 and p.status=="paid"


def test_paid_correction_refund_fails_closed_after_payment_evidence_changes(corrected_setup):
    staff,c,detail,bid,token,pid,at=corrected_setup
    with SessionLocal.begin() as db:
        assert pay.mark_paid(db,db.get(Payment,pid),"transfer","Fiktiv",occurred_at=at+timedelta(minutes=10))
    path=detail+"/absage-berichtigen"
    assert staff.post(path,data=prepare(staff,path,at,kind="hardship")).status_code==303
    with SessionLocal.begin() as db:
        p=db.get(Payment,pid);p.method="cash"
    assert staff.get(detail+f"/absage-erstattung/{pid}").status_code==409
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid)
        assert cancel.refunds_for_view(db,b)[0]["remaining"] is None and p.refunded_cents==0


def test_generic_payment_cancel_cannot_bypass_fee_correction(corrected_setup):
    staff,c,detail,bid,token,pid,at=corrected_setup
    page=staff.get(f"/payments/{pid}")
    assert page.status_code==200 and f'action="/payments/{pid}/cancel"' not in page.text
    assert staff.post(f"/payments/{pid}/cancel",data={"csrf":csrf_of(page.text),"note":"Fiktiv"}).status_code==303
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid)
        assert p.status=="open" and cancel.payment_for(db,b) is p and len(cancel.decision_chain(b))==1
        assert not pay.cancel(db,p,"Fiktiv")


def _record_provider_fee(pid,at):
    with SessionLocal.begin() as db:
        p=db.get(Payment,pid);p.methods="paypal";p.paypal_order_id="FIKTIV-ORDER"
        assert pay.mark_paid(db,p,"paypal","Fiktiv",capture_id="FIKTIV-CAPTURE",occurred_at=at+timedelta(minutes=10))


def test_provider_fee_correction_only_explicit_exact_refund_and_reconciliation(corrected_setup,monkeypatch):
    staff,c,detail,bid,token,pid,at=corrected_setup
    _record_provider_fee(pid,at)
    calls=[]
    def api(db,method,path,payload=None,request_id=""):
        calls.append((method,path,payload,request_id))
        if path.endswith("FIKTIV-CAPTURE"):
            return {"id":"FIKTIV-CAPTURE","custom_id":str(pid),"status":"COMPLETED","amount":{"currency_code":"EUR","value":"50.00"}}
        if method=="POST":
            assert payload["amount"]=={"currency_code":"EUR","value":"25.00"}
            return {"id":"FIKTIV-REFUND","status":"PENDING","amount":payload["amount"]}
        assert path.endswith("FIKTIV-REFUND")
        return {"id":"FIKTIV-REFUND","status":"COMPLETED","amount":{"currency_code":"EUR","value":"25.00"}}
    monkeypatch.setattr(pay,"_api",api)
    path=detail+"/absage-berichtigen"
    assert staff.post(path,data=prepare(staff,path,at,new_amount="25,00",due_date="",due_reason="")).status_code==303
    assert calls==[]
    refund_path=detail+f"/absage-erstattung/{pid}";page=staff.get(refund_path)
    assert page.status_code==200 and "PayPal-Erstattungsauftrag" in page.text
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid)
        _,rev=cancel.refund_preview(db,b,pid)
        assert pay.refund(db,p,2500,"Fiktiv") and calls==[]
    data={"csrf":csrf_of(page.text),"revision":rev,"confirm_refund":"1"}
    assert staff.post(refund_path,data=data).status_code==303
    assert [x[0] for x in calls]==["GET","POST"]
    with SessionLocal() as db:
        p=db.get(Payment,pid);assert p.refunded_cents==0 and p.active_refund
        assert db.scalar(select(DmsRecord).where(DmsRecord.booking_id==bid)).closed_at is None
    assert staff.post(refund_path,data=data).status_code==303 and len(calls)==2
    with SessionLocal.begin() as db:
        p=db.get(Payment,pid);assert pay.reconcile_refund(db,p)==""
    with SessionLocal() as db:
        p=db.get(Payment,pid);b=db.get(ResourceBooking,bid)
        assert p.refunded_cents==2500 and not p.active_refund and cancel.refunds_for_view(db,b)[0]["remaining"]==0
        assert db.scalar(select(DmsRecord).where(DmsRecord.booking_id==bid)).closed_at is not None


def test_provider_amount_currency_and_capture_identity_must_match(corrected_setup,monkeypatch):
    staff,c,detail,bid,token,pid,at=corrected_setup
    _record_provider_fee(pid,at)
    path=detail+"/absage-berichtigen"
    assert staff.post(path,data=prepare(staff,path,at,kind="hardship")).status_code==303
    refund_path=detail+f"/absage-erstattung/{pid}";page=staff.get(refund_path)
    with SessionLocal() as db:_,rev=cancel.refund_preview(db,db.get(ResourceBooking,bid),pid)
    calls=[]
    def bad_capture(db,method,path,*args,**kw):
        calls.append(method)
        return {"id":"FIKTIV-CAPTURE","custom_id":str(pid),"status":"COMPLETED","amount":{"currency_code":"USD","value":"50.00"}}
    monkeypatch.setattr(pay,"_api",bad_capture)
    data={"csrf":csrf_of(page.text),"revision":rev,"confirm_refund":"1"}
    assert staff.post(refund_path,data=data).status_code==303 and calls==["GET"]
    with SessionLocal.begin() as db:
        p=db.get(Payment,pid);assert p.refunded_cents==0 and not p.active_refund
        p.paypal_capture_id="DIFFERENT-CAPTURE"
    assert staff.get(refund_path).status_code==409
    assert staff.post(refund_path,data=data).status_code==303 and calls==["GET"]


def test_provider_uncertainty_reuses_same_id_and_never_repeats_with_changed_capture(corrected_setup,monkeypatch):
    staff,c,detail,bid,token,pid,at=corrected_setup
    _record_provider_fee(pid,at)
    path=detail+"/absage-berichtigen"
    assert staff.post(path,data=prepare(staff,path,at,kind="hardship")).status_code==303
    calls=[]
    def api(db,method,path,payload=None,request_id=""):
        if method=="GET":
            return {"id":"FIKTIV-CAPTURE","custom_id":str(pid),"status":"COMPLETED","amount":{"currency_code":"EUR","value":"50.00"}}
        calls.append(request_id)
        if len(calls)==1:raise pay.PayPalError("Fiktive Zeitüberschreitung")
        return {"id":"FIKTIV-REFUND","status":"COMPLETED","amount":{"currency_code":"EUR","value":"50.00"}}
    monkeypatch.setattr(pay,"_api",api)
    refund_path=detail+f"/absage-erstattung/{pid}";page=staff.get(refund_path)
    with SessionLocal() as db:_,rev=cancel.refund_preview(db,db.get(ResourceBooking,bid),pid)
    data={"csrf":csrf_of(page.text),"revision":rev,"confirm_refund":"1"}
    assert staff.post(refund_path,data=data).status_code==303 and len(calls)==1
    with SessionLocal.begin() as db:
        p=db.get(Payment,pid);assert p.refunded_cents==0 and p.active_refund
        p.paypal_capture_id="DIFFERENT-CAPTURE"
    with SessionLocal.begin() as db:
        p=db.get(Payment,pid);assert pay.reconcile_refund(db,p) and len(calls)==1
        p.paypal_capture_id="FIKTIV-CAPTURE"
    with SessionLocal.begin() as db:
        p=db.get(Payment,pid);assert pay.reconcile_refund(db,p)==""
        assert calls[0]==calls[1] and p.refunded_cents==5000
    assert staff.get(refund_path).status_code==409


def test_provider_money_cannot_be_rounded_or_interpreted_as_localized_text():
    for bad in ("50,00", "50.001", "50.000", "EUR50.00", 50, None):
        assert not pay._exact_provider_amount({"currency_code":"EUR","value":bad},"EUR",5000)
    assert pay._exact_provider_amount({"currency_code":"EUR","value":"50.00"},"EUR",5000)
    assert not pay._exact_provider_amount({"currency_code":"USD","value":"50.00"},"EUR",5000)
