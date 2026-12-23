"""Source-priced deposits are accounted for after handover, not auto-refunded."""
from datetime import timedelta
import re
import pytest
from sqlalchemy import select
from app import resource_deposit_settlement as settlement,payments as pay,resources
from app.db import ResourceBooking,Payment,PaymentRefund,PaymentReceipt,DmsRecord,SessionLocal,to_local,utcnow
from conftest import csrf_of,client,settings
from test_resource_price_rules import matrix
from test_resource_payment_terms import setup_booking,issue
from test_resource_cancellation_policy import make_booking
from test_resource_deferred_actual import cleanup_actual_payments


def prepare(matrix,monkeypatch,*,method="transfer",keep="5,00",with_terms=True):
    settings(module_dms="1")
    if with_terms:
        staff,c,bid,token,detail=setup_booking(matrix,monkeypatch)
        issue(staff,detail,"deposit",{})
    else:
        staff,detail,bid,token=make_booking(client(),matrix,monkeypatch)
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=b.deposit_payment
        pid=p.id
        if method=="paypal":p.paypal_order_id="FIKTIV-ORDER"
        assert pay.mark_paid(db,p,method,"Fiktiv",capture_id="FIKTIV-CAPTURE" if method=="paypal" else "",occurred_at=utcnow()-timedelta(minutes=10))
    page=staff.get(detail)
    assert staff.post(detail+"/handover",data={"csrf":csrf_of(page.text),"part":"back","damages":"Fiktiver Prüfbefund","keep":keep}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid)
        h=resources.handover(b)
        assert h["deposit_pending"] and not h.get("deposit_done") and not h.get("deposit_settlement")
        assert p.refunded_cents==0 and not db.scalars(select(PaymentRefund).where(PaymentRefund.payment_id==pid)).all()
        record=db.scalar(select(DmsRecord).where(DmsRecord.booking_id==bid))
        assert record and record.closed_at is None and record.retention_until is None
    return staff,bid,pid,detail


def form(staff,detail,*,manual=True):
    page=staff.get(detail);assert page.status_code==200 and "Kautionsabrechnung prüfen" in page.text
    rev=re.search(r'name="revision" value="([a-f0-9]{64})"',page.text)[1]
    data={"csrf":csrf_of(page.text),"revision":rev,"confirm_review":"1","reference":"Fiktive Akte","reason":"Fiktive begründete Abrechnung"}
    if manual:data["actual_datetime"]=(to_local(utcnow())-timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M")
    return data


def test_source_handover_requires_explicit_actual_payout_and_is_idempotent(matrix,cleanup_actual_payments,monkeypatch):
    staff,bid,pid,detail=prepare(matrix,monkeypatch)
    path=detail+"/deposit-release";data=form(staff,detail)
    assert staff.post(path,data=data|{"actual_datetime":""}).status_code==303
    assert staff.post(path,data=data|{"confirm_review":"0"}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid)
        assert not resources.handover(b).get("deposit_settlement") and p.refunded_cents==0
    assert staff.post(path,data=data).status_code==303
    assert staff.post(path,data=data).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid);h=resources.handover(b)
        assert h["deposit_done"] and not h.get("deposit_pending")
        assert h["deposit_settlement"]["draft"]["refund_cents"]==1000 and h["deposit_settlement"]["draft"]["keep_cents"]==500
        refund=list(db.scalars(select(PaymentRefund).where(PaymentRefund.payment_id==pid)))
        assert len(refund)==1 and refund[0].occurred_at is not None and refund[0].cents==1000
        assert p.refunded_cents==1000
        receipt=db.scalar(select(PaymentReceipt).where(PaymentReceipt.payment_id==pid,PaymentReceipt.kind=="retained"))
        assert receipt.cents==500 and "Fiktive Akte" not in receipt.snapshot_json
        token=b.token;paytoken=p.token
    assert "Fiktive Akte" in staff.get(detail).text
    public=client()
    assert "Fiktive Akte" not in public.get(f"/r/b/{token}").text
    assert "Fiktive Akte" not in public.get(f"/pay/{paytoken}").text


def test_source_without_extra_due_rule_full_retention_no_fictional_refund(matrix,cleanup_actual_payments,monkeypatch):
    staff,bid,pid,detail=prepare(matrix,monkeypatch,with_terms=False,keep="15,00")
    data=form(staff,detail,manual=False)
    assert staff.post(detail+"/deposit-release",data=data).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid)
        assert resources.handover(b)["deposit_done"] and p.refunded_cents==0
        assert not db.scalars(select(PaymentRefund).where(PaymentRefund.payment_id==pid)).all()
        assert db.scalar(select(PaymentReceipt).where(PaymentReceipt.payment_id==pid,PaymentReceipt.kind=="retained")).cents==1500
        record=db.scalar(select(DmsRecord).where(DmsRecord.booking_id==bid))
        assert record.closed_at is not None


@pytest.mark.parametrize("bad_currency",[False,True])
def test_source_deposit_provider_pending_no_second_request_and_exact_reconcile(matrix,cleanup_actual_payments,monkeypatch,bad_currency):
    staff,bid,pid,detail=prepare(matrix,monkeypatch,method="paypal")
    calls=[]
    def api(db,method,path,*args,**kw):
        calls.append((method,path))
        if method=="GET" and path.endswith("FIKTIV-CAPTURE"):
            return {"id":"FIKTIV-CAPTURE","status":"COMPLETED","custom_id":str(pid),"amount":{"currency_code":"EUR","value":"15.00"}}
        if method=="POST":
            return {"id":"FIKTIV-REFUND","status":"COMPLETED" if bad_currency else "PENDING","amount":{"currency_code":"USD" if bad_currency else "EUR","value":"10.00"}}
        return {"id":"FIKTIV-REFUND","status":"COMPLETED","amount":{"currency_code":"EUR","value":"10.00"}}
    monkeypatch.setattr(pay,"_api",api)
    path=detail+"/deposit-release"
    assert staff.post(path,data=form(staff,detail,manual=False)).status_code==303
    with SessionLocal() as db:
        p=db.get(Payment,pid);b=db.get(ResourceBooking,bid)
        assert p.active_refund and p.refunded_cents==0 and resources.handover(b)["deposit_settlement"]
        assert not resources.handover(b).get("deposit_done")
    assert staff.post(path,data=form(staff,detail,manual=False)).status_code==303
    assert len([x for x in calls if x[0]=="POST"])==1
    with SessionLocal() as db:
        p=db.get(Payment,pid)
        assert pay.reconcile_refund(db,p)==""
        db.commit()
    with SessionLocal() as db:
        p=db.get(Payment,pid);b=db.get(ResourceBooking,bid)
        assert p.refunded_cents==1000 and resources.handover(b)["deposit_done"]
        assert not resources.handover(b).get("deposit_pending")
        assert len(list(db.scalars(select(PaymentRefund).where(PaymentRefund.payment_id==pid))))==1


def test_manual_refund_intent_survives_abort_and_is_completed_without_second_payout(matrix,cleanup_actual_payments,monkeypatch):
    staff,bid,pid,detail=prepare(matrix,monkeypatch)
    path=detail+"/deposit-release";data=form(staff,detail)
    original=pay._complete_refund
    def interrupted(*a,**kw):raise RuntimeError("Fiktiver Abbruch nach Speicherung des Auftrags")
    monkeypatch.setattr(pay,"_complete_refund",interrupted)
    with pytest.raises(RuntimeError):staff.post(path,data=data)
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid)
        assert p.active_refund and p.refunded_cents==0 and resources.handover(b)["deposit_settlement"]
        assert len(list(db.scalars(select(PaymentRefund).where(PaymentRefund.payment_id==pid))))==1
    monkeypatch.setattr(pay,"_complete_refund",original)
    assert staff.post(path,data=form(staff,detail,manual=False)).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid)
        assert p.refunded_cents==1000 and resources.handover(b)["deposit_done"]
        assert len(list(db.scalars(select(PaymentRefund).where(PaymentRefund.payment_id==pid))))==1


def test_unpaid_source_deposit_never_treated_as_refundable(matrix,cleanup_actual_payments,monkeypatch):
    staff,c,bid,token,detail=setup_booking(matrix,monkeypatch)
    issue(staff,detail,"deposit",{})
    page=staff.get(detail)
    assert staff.post(detail+"/handover",data={"csrf":csrf_of(page.text),"part":"back","keep":"0,00"}).status_code==303
    page=staff.get(detail)
    assert "separat gezahlte Kaution ist noch nicht eindeutig" in page.text
    assert staff.post(detail+"/deposit-release",data={"csrf":csrf_of(page.text),"confirm_review":"1","revision":"a"*64}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid);p=b.deposit_payment
        assert p.status=="open" and resources.handover(b)["deposit_pending"]
        assert not db.scalars(select(PaymentRefund).where(PaymentRefund.payment_id==p.id)).all()
