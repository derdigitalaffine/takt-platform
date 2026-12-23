"""The payment record and queue must not bypass a sourced obligation."""
from datetime import timedelta
from sqlalchemy import select
import pytest
from app import resource_payment_terms as terms,payments as pay,notify,resources
from app.db import ResourceBooking,Payment,Notification,PaymentReceipt,SessionLocal,to_local,utcnow
from conftest import csrf_of
from test_resource_price_rules import matrix
from test_resource_payment_terms import setup_booking,issue
from test_resource_deferred_actual import cleanup_actual_payments


def test_source_claim_queue_rechecks_and_generic_payment_actions_fail_closed(matrix,cleanup_actual_payments,monkeypatch):
    staff,c,bid,token,detail=setup_booking(matrix,monkeypatch)
    issue(staff,detail,"deposit",{})
    endpoint=None
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=b.deposit_payment
        pid=p.id;endpoint=f"/payments/{pid}"
        assert terms.claim_valid(db,p) and pay.send_mail(db,p,"pay_request")
        db.flush()
        n=db.scalars(select(Notification).where(Notification.kind=="pay_request",Notification.to_addr==p.payer_email).order_by(Notification.id.desc())).first()
        nid=n.id;assert notify._booking_delivery_allowed(db,n)
        original=b.payment_terms_record_json
        original_due=p.due_at
        p.due_at=original_due+timedelta(minutes=1)
        assert not notify._booking_delivery_allowed(db,n)
        p.due_at=original_due
        original_email=p.payer_email;p.payer_email="unrelated@example.org"
        assert not terms.claim_valid(db,p) and not pay.send_mail(db,p,"pay_request")
        p.payer_email=original_email
        original_items=p.items_json;p.items_json="[]"
        assert not terms.claim_valid(db,p)
        p.items_json=original_items
        p.subject_id=None
        assert terms.protected_claim(db,p) and not terms.claim_valid(db,p)
        assert not notify._booking_delivery_allowed(db,n)
        p.subject_id=bid
        assert notify._booking_delivery_allowed(db,n)
        b.payment_terms_record_json="{}"
    page=staff.get(endpoint);assert page.status_code==200 and "nicht eindeutig" in page.text
    assert f'action="{endpoint}/remind"' not in page.text
    assert staff.post(endpoint+"/remind",data={"csrf":csrf_of(page.text)}).status_code==303
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid);n=db.get(Notification,nid)
        assert not notify._booking_delivery_allowed(db,n)
        assert not pay.send_mail(db,p,"pay_reminder")
        assert not pay.request_payment(db,p)
        assert not pay.mark_paid(db,p,"transfer","Fiktiv")
        assert not db.scalars(select(PaymentReceipt).where(PaymentReceipt.payment_id==pid)).all()
        monkeypatch.setattr(pay,"_api",lambda *args,**kw:pytest.fail("no provider call for invalid claim"))
        with pytest.raises(pay.PayPalError):pay.start_paypal(db,p)
        p.paypal_order_id="FIKTIV"
        assert "Keine Abbuchung" in pay.finish_paypal(db,p,"FIKTIV")
        assert p.status=="open"
        b.payment_terms_record_json=original
        p.paypal_order_id=""
        assert notify._booking_delivery_allowed(db,n)
        assert pay.mark_paid(db,p,"transfer","Fiktiv")
        assert not notify._booking_delivery_allowed(db,n)
    page=staff.get(endpoint)
    assert "Erstattung am Buchungsvorgang prüfen" in page.text
    assert f'action="{endpoint}/refund"' not in page.text
    assert staff.post(endpoint+"/refund",data={"csrf":csrf_of(page.text),"amount":"15,00","refund_method":"transfer"}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid)
        assert p.refunded_cents==0 and p.status=="paid"
        # The existing handover path remains available for a valid deposit.
        h={}
        assert "erstattet" in resources._refund_deposit(db,b,h,0,"Fiktiv")
        assert h["deposit_done"] and p.refunded_cents==1500
        db.commit()


def test_provider_order_and_cancellation_share_writer_lock(matrix,cleanup_actual_payments,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    import re
    staff,c,bid,token,detail=setup_booking(matrix,monkeypatch,with_cancel=True)
    issue(staff,detail,"deposit",{})
    cancel=staff.get(detail+"/absage-pruefen");assert cancel.status_code==200
    revision=re.search(r'name="cancel_revision" value="([a-f0-9]{64})"',cancel.text)[1]
    with SessionLocal() as db:
        pid=db.get(ResourceBooking,bid).deposit_payment_id
    started=Event();resume=Event()
    def provider(*args,**kw):
        started.set()
        assert resume.wait(8)
        return {"id":"FIKTIVER-ORDER","links":[{"rel":"approve","href":"https://example.org/approve"}]}
    monkeypatch.setattr(pay,"_api",provider)
    def order():
        with SessionLocal() as db:
            result=pay.start_paypal(db,db.get(Payment,pid))
            db.commit()
            return result
    def cancel_request():
        return staff.post(detail+"/cancel",data={"csrf":csrf_of(cancel.text),"cancel_revision":revision,
                           "confirm_cancel":"1","reason":"Fiktiver Absagegrund"},follow_redirects=False)
    with ThreadPoolExecutor(2) as pool:
        first=pool.submit(order)
        assert started.wait(5)
        second=pool.submit(cancel_request)
        resume.set()
        assert first.result(timeout=12)=="https://example.org/approve"
        response=second.result(timeout=12)
        assert response.status_code in (303,409),response.text
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid)
        assert b.status=="confirmed" and p.status=="pending" and p.paypal_order_id=="FIKTIVER-ORDER"
        paytoken=p.token
    calls=[]
    def existing(db,method,path,*args,**kwargs):
        calls.append((method,path))
        assert method=="GET" and path.endswith("/FIKTIVER-ORDER")
        with SessionLocal() as lookup:
            p=lookup.get(Payment,pid)
            return {"id":p.paypal_order_id,"status":"CREATED","purchase_units":[{"reference_id":p.ref,
                "custom_id":str(p.id),"amount":{"currency_code":"EUR","value":"15.00"}}],
                "links":[{"rel":"approve","href":"https://example.org/approve"}]}
    monkeypatch.setattr(pay,"_api",existing)
    with SessionLocal.begin() as db:
        p=db.get(Payment,pid)
        assert pay.start_paypal(db,p)=="https://example.org/approve"
        assert calls==[("GET","/v2/checkout/orders/FIKTIVER-ORDER")]
        assert not pay.mark_paid(db,p,"transfer","Fiktiv") and p.status=="pending"
        assert not pay.send_mail(db,p,"pay_request")
    assert c.get(f"/pay/{paytoken}/cancel").status_code==303
    with SessionLocal() as db:
        assert db.get(Payment,pid).status=="pending"


def test_sourced_capture_exact_order_reference_currency_and_amount(matrix,cleanup_actual_payments,monkeypatch):
    import copy,json
    staff,c,bid,token,detail=setup_booking(matrix,monkeypatch)
    issue(staff,detail,"deposit",{})
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=b.deposit_payment
        pid=p.id;p.paypal_order_id="FIKTIV-ORDER";p.status="pending"
        order={"id":p.paypal_order_id,"purchase_units":[{"reference_id":p.ref,"payments":{"captures":[
            {"id":"FIKTIV-CAP","status":"COMPLETED","amount":{"currency_code":"EUR","value":"15.00"},"final_capture":True}]}}]}
    mutations=[
        lambda o:o.update(id="FREMDE-ORDER"),
        lambda o:o["purchase_units"][0].update(reference_id="FREMDE-REFERENZ"),
        lambda o:o["purchase_units"][0]["payments"]["captures"][0]["amount"].update(currency_code="USD"),
        lambda o:o["purchase_units"][0]["payments"]["captures"][0]["amount"].update(value="15.001"),
        lambda o:o["purchase_units"][0]["payments"]["captures"].append(copy.deepcopy(o["purchase_units"][0]["payments"]["captures"][0])),
    ]
    with SessionLocal.begin() as db:
        p=db.get(Payment,pid)
        for mutate in mutations:
            wrong=copy.deepcopy(order);mutate(wrong)
            monkeypatch.setattr(pay,"_api",lambda *a,**kw:wrong)
            assert "nicht eindeutig" in pay.finish_paypal(db,p,"FIKTIV-ORDER")
            assert p.status=="pending" and not p.paypal_capture_id
        monkeypatch.setattr(pay,"_api",lambda *a,**kw:order)
        assert pay.finish_paypal(db,p,"FIKTIV-ORDER")==""
        assert p.status=="paid" and p.paypal_capture_id=="FIKTIV-CAP"
    with SessionLocal() as db:
        assert len(list(db.scalars(select(PaymentReceipt).where(PaymentReceipt.payment_id==pid))))==1


def test_sourced_webhook_with_exact_order_even_without_optional_custom_id(matrix,cleanup_actual_payments,monkeypatch):
    import json
    staff,c,bid,token,detail=setup_booking(matrix,monkeypatch)
    issue(staff,detail,"deposit",{})
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=b.deposit_payment
        pid=p.id;p.paypal_order_id="FIKTIV-WEBHOOK";p.status="pending"
    monkeypatch.setattr(pay,"get_settings",lambda db:{"paypal_webhook_id":"FIKTIV"})
    monkeypatch.setattr(pay,"paypal_ready",lambda cfg:True)
    monkeypatch.setattr(pay,"_api",lambda *a,**kw:{"verification_status":"SUCCESS"})
    cap={"id":"FIKTIV-CAP-WEBHOOK","status":"COMPLETED","amount":{"currency_code":"EUR","value":"15.00"},
         "supplementary_data":{"related_ids":{"order_id":"FIKTIV-WEBHOOK"}}}
    def event(raw):return json.dumps({"event_type":"PAYMENT.CAPTURE.COMPLETED","resource":raw}).encode()
    with SessionLocal.begin() as db:
        p=db.get(Payment,pid)
        legacy=pay.create(db,kind="other",purpose="Fiktiv fremd",lines=[{"label":"Fiktiv","unit_cents":1500}],methods="transfer")
        for bad in (cap|{"amount":{"currency_code":"USD","value":"15.00"}},cap|{"custom_id":str(pid),"supplementary_data":{"related_ids":{"order_id":"FREMD"}}},
                    cap|{"custom_id":str(legacy.id)},cap|{"supplementary_data":"ungültig","custom_id":str(pid)}):
            pay.handle_webhook(db,{},event(bad));assert p.status=="pending" and legacy.status=="open"
        pay.handle_webhook(db,{},event(cap));assert p.status=="paid" and p.paypal_capture_id==cap["id"]
        pay.handle_webhook(db,{},event(cap))
        assert len(list(db.scalars(select(PaymentReceipt).where(PaymentReceipt.payment_id==pid))))==1
        db.delete(legacy)
