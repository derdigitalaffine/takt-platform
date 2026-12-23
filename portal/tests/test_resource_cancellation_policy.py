"""Cancellation terms are source-bound, explicit, and never silently waived."""
import json,re
from datetime import timedelta
import pytest
from app import resource_cancellation as cancellation, resource_rule_policies as policies, resource_price_rules as rules, resources
from app.db import Payment, Resource, ResourceBooking, LawText, SessionLocal, to_local
from conftest import client,csrf_of,settings
from test_resource_price_rules import matrix,session
from test_resource_rule_public import setup_public,revisions
from test_resource_deferred_actual import cleanup_actual_payments
from test_resources import confirm_link
from sqlalchemy import select


def terms():
    return {"cancel_self":"yes","cancel_extras":"exclude","cancel_due_days":"7","cancel_due_locator":"§ 8 Fälligkeit",
            "cancel_until_1":"7","cancel_method_1":"percent","cancel_value_1":"50","cancel_basis_1":"rent","cancel_locator_1":"§ 6 Abs. 1",
            "cancel_until_2":"14","cancel_method_2":"percent","cancel_value_2":"25","cancel_basis_2":"rent","cancel_locator_2":"§ 6 Abs. 2",
            "cancel_method_3":"free","cancel_locator_3":"§ 6 Abs. 3"}


def configure(matrix,free=False):
    staff,url,data=session(matrix);setup_public(matrix)
    if free:
        with SessionLocal.begin() as db:
            res=db.get(Resource,matrix[0]);res.deposit_cents=0
            for extra in res.extras:extra.active=False
    payload=data|{"usage":"Absagetarif","state":"free" if free else "fixed","amount":"" if free else "100,00"}|terms()
    if free:payload|={"cancel_method_1":"fixed","cancel_value_1":"15,00","cancel_basis_1":""}
    assert staff.post(url,data=payload).status_code==303
    selection={"room_key":"all","tariff_id":data["tariff_id"],"usage":"Absagetarif","am":"2035-09-11","persons":"2"}
    return staff,url,selection


def make_booking(c,matrix,monkeypatch,*,free=False,email="cancel-test@example.org"):
    from app import notify
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    staff,url,selection=configure(matrix,free)
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org",module_dms="1")
    rid,slug=matrix[:2];home=c.get(f"/r/{slug}")
    endpoint=f"/r/{slug}/book"
    checked=c.post(endpoint,data=selection|{"csrf":csrf_of(home.text),"action":"preview"})
    assert checked.status_code==200 and "Belegte Absagebedingungen" in checked.text and "§ 6 Abs. 1" in checked.text
    form=selection|revisions(checked.text)|{"csrf":csrf_of(checked.text),"action":"book","accept_price":"1","terms":"1",
                                         "name":"Fiktiv","title":"Test","email":email}
    result=c.post(endpoint,data=form);assert result.status_code==303
    assert c.get(confirm_link(email)).status_code==303
    with SessionLocal() as db:
        b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).one()
        bid,token=b.id,b.token
        assert rules.public_rule_evidence_current(db,b)
    detail=f"/resources/bookings/{bid}"
    page=staff.get(detail)
    assert staff.post(detail+"/decide",data={"csrf":csrf_of(page.text),"accept":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert b.status=="confirmed" and cancellation.source_policy(b)
    return staff,detail,bid,token


def test_cancellation_rows_need_explicit_terminal_and_valid_basis():
    assert policies.cancellation_from_form(terms())["rows"][-1]["until"] is None
    with pytest.raises(ValueError):
        policies.cancellation_from_form(terms()|{"cancel_method_3":"","cancel_locator_3":""})
    with pytest.raises(ValueError):
        policies.cancellation_from_form(terms()|{"cancel_basis_1":""})
    with pytest.raises(ValueError):
        policies.cancellation_from_form(terms()|{"cancel_until_2":"7"})


def test_source_bound_cancellation_boundary_freeze_and_actual_unpaid_fee(matrix,cleanup_actual_payments,monkeypatch):
    with client() as c:
        staff,detail,bid,token=make_booking(c,matrix,monkeypatch)
        with SessionLocal.begin() as db:
            b=db.get(ResourceBooking,bid)
            start=b.starts_at;base_id=b.payment_id;known=b.total_cents
            b.resource.cancel_fee_percent=99;b.resource.cancel_free_days=365
            # Source-rule cancellation must not inherit mutable resource defaults.
            assert cancellation.fee_lines(b,start-timedelta(days=14))[0]==[]
            assert cancellation.fee_lines(b,start-timedelta(days=7))[0][0]["cents"]==2500
            assert cancellation.fee_lines(b,start-timedelta(days=6))[0][0]["cents"]==5000
        monkeypatch.setattr(cancellation,"utcnow",lambda:start-timedelta(days=7))
        page=c.get(f"/r/b/{token}")
        assert "Bei Absage jetzt: 25,00" in page.text
        rev=re.search(r'name="cancel_revision" value="([a-f0-9]{64})"',page.text)[1]
        data={"csrf":csrf_of(page.text),"cancel_revision":rev,"confirm_cancel":"1"}
        monkeypatch.setattr(cancellation,"utcnow",lambda:start-timedelta(days=6))
        assert c.post(f"/r/b/{token}/cancel",data=data).status_code==303
        with SessionLocal() as db:
            assert db.get(ResourceBooking,bid).status=="confirmed"
        page=staff.get(detail+"/absage-pruefen")
        assert page.status_code==200 and "50,00" in page.text
        rev=re.search(r'name="cancel_revision" value="([a-f0-9]{64})"',page.text)[1]
        data={"csrf":csrf_of(page.text),"cancel_revision":rev,"confirm_cancel":"1","reason":"Fiktive Absage"}
        from app import dms
        original_store=dms._store
        paths=[]
        def fail_after_store(*args,**kwargs):
            result=original_store(*args,**kwargs)
            paths.extend(kwargs.get("written_paths") or [])
            raise OSError("Fiktiver Fehler nach Ablage")
        monkeypatch.setattr(dms,"_store",fail_after_store)
        assert staff.post(detail+"/cancel",data=data).status_code==303
        assert paths and all(not path.exists() for path in paths)
        with SessionLocal() as db:
            b=db.get(ResourceBooking,bid)
            assert b.status=="confirmed" and b.payment.status=="open" and cancellation.payment_for(db,b) is None
        monkeypatch.setattr(dms,"_store",original_store)
        assert staff.post(detail+"/cancel",data=data).status_code==303
        with SessionLocal() as db:
            b=db.get(ResourceBooking,bid)
            assert b.status=="cancelled" and b.total_cents==known and b.payment_id==base_id
            assert b.payment.status=="cancelled"
            p=cancellation.payment_for(db,b)
            assert p and p.kind=="resource_cancellation" and p.amount_cents==5000
            assert to_local(p.due_at).date()==to_local(start-timedelta(days=6)).date()+timedelta(days=7)
            assert len(db.scalars(select(Payment).where(Payment.kind=="resource_cancellation",Payment.subject_id==bid)).all())==1
            from app.db import DmsRecord
            record=db.scalar(select(DmsRecord).where(DmsRecord.booking_id==b.id))
            assert record is not None and record.closed_at is None and any("Absagefestsetzung" in f.name and f.sha256 for f in record.files)
        view=c.get(f"/r/b/{token}")
        assert p.token in view.text and "50,00" in view.text
        assert staff.post(detail+"/cancel",data=data).status_code==303
        with SessionLocal() as db:
            assert len(db.scalars(select(Payment).where(Payment.kind=="resource_cancellation",Payment.subject_id==bid)).all())==1


def test_fixed_fee_without_original_payment_is_not_waived(matrix,cleanup_actual_payments,monkeypatch):
    with client() as c:
        staff,detail,bid,token=make_booking(c,matrix,monkeypatch,free=True,email="cancel-free-base@example.org")
        with SessionLocal() as db:
            b=db.get(ResourceBooking,bid);assert b.total_cents==0 and b.payment_id is None;start=b.starts_at
        monkeypatch.setattr(cancellation,"utcnow",lambda:start-timedelta(days=1))
        page=c.get(f"/r/b/{token}")
        assert "15,00" in page.text
        rev=re.search(r'name="cancel_revision" value="([a-f0-9]{64})"',page.text)[1]
        assert c.post(f"/r/b/{token}/cancel",data={"csrf":csrf_of(page.text),"cancel_revision":rev,"confirm_cancel":"1"}).status_code==303
        with SessionLocal() as db:
            b=db.get(ResourceBooking,bid)
            assert b.status=="cancelled" and b.total_cents==0 and b.payment_id is None
            assert cancellation.payment_for(db,b).amount_cents==1500


def test_paid_or_changed_source_requires_separate_review(matrix,cleanup_actual_payments,monkeypatch):
    with client() as c:
        staff,detail,bid,token=make_booking(c,matrix,monkeypatch,email="cancel-paid@example.org")
        with SessionLocal.begin() as db:
            b=db.get(ResourceBooking,bid);start=b.starts_at
            b.payment.status="pending";b.payment.paypal_order_id="SYNTHETIC"
        monkeypatch.setattr(cancellation,"utcnow",lambda:start-timedelta(days=5))
        assert staff.get(detail+"/absage-pruefen").status_code==409
        with SessionLocal.begin() as db:
            b=db.get(ResourceBooking,bid);b.payment.status="open";b.payment.paypal_order_id=""
            db.get(LawText,matrix[2]).body_md+="\nNeue Testfundstelle"
        page=staff.get(detail+"/absage-pruefen")
        assert page.status_code==409 and "Absagerechtsgrundlage wurde geändert" in page.text


def test_paid_base_and_deposit_cancel_then_refund_only_after_actual_payout(matrix,cleanup_actual_payments,monkeypatch):
    from app import routes_resources
    from app.db import PaymentRefund,DmsRecord
    with client() as c:
        staff,detail,bid,token=make_booking(c,matrix,monkeypatch,email="cancel-refund@example.org")
        with SessionLocal.begin() as db:
            b=db.get(ResourceBooking,bid);start=b.starts_at;known=b.total_cents
            base=b.payment;deposit=b.deposit_payment;assert base and deposit
            base.status="paid";base.method="transfer"
            deposit.status="paid";deposit.method="cash"
            expected={base.id:base.amount_cents-5000,deposit.id:deposit.amount_cents}
        cancel_time=start-timedelta(days=5)
        monkeypatch.setattr(cancellation,"utcnow",lambda:cancel_time)
        page=staff.get(detail+"/absage-pruefen")
        assert page.status_code==200 and "Noch abzuwickelnde Erstattungen" in page.text and "50,00" in page.text
        rev=re.search(r'name="cancel_revision" value="([a-f0-9]{64})"',page.text)[1]
        assert staff.post(detail+"/cancel",data={"csrf":csrf_of(page.text),"cancel_revision":rev,"confirm_cancel":"1","reason":"Fiktiv"}).status_code==303
        with SessionLocal() as db:
            b=db.get(ResourceBooking,bid)
            assert b.status=="cancelled" and b.total_cents==known and b.payment.status==b.deposit_payment.status=="paid"
            d=cancellation.decision_of(b)["draft"]
            assert d["retained_cents"]==5000 and d["new_due_cents"]==0 and cancellation.payment_for(db,b) is None
            assert {r["payment_id"]:r["remaining"] for r in cancellation.refunds_for_view(db,b)}==expected
            assert not db.scalars(select(PaymentRefund).where(PaymentRefund.payment_id.in_(expected))).all()
            record=db.scalar(select(DmsRecord).where(DmsRecord.booking_id==b.id))
            assert record is not None and record.closed_at is None
        view=c.get(f"/r/b/{token}")
        assert "Erstattung noch offen" in view.text and "Aus Zahlung einbehalten" in view.text
        now=cancel_time+timedelta(hours=2)
        monkeypatch.setattr(routes_resources,"utcnow",lambda:now)
        occurred=to_local(now-timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M")
        for pid,amount in expected.items():
            endpoint=detail+f"/absage-erstattung/{pid}"
            page=staff.get(endpoint)
            assert page.status_code==200 and "tatsächlich durchgeführten Auszahlung" in page.text
            rev=re.search(r'name="revision" value="([a-f0-9]{64})"',page.text)[1]
            form={"csrf":csrf_of(page.text),"revision":rev,"confirm_refund":"1","actual_datetime":occurred,"reference":"Fiktiver Auszahlungsnachweis"}
            assert staff.post(endpoint,data=form|{"confirm_refund":""}).status_code==422
            assert staff.post(endpoint,data=form).status_code==303
            assert staff.post(endpoint,data=form).status_code==303
            with SessionLocal() as db:
                p=db.get(Payment,pid)
                assert p.refunded_cents==amount
                refund=db.scalars(select(PaymentRefund).where(PaymentRefund.payment_id==pid)).one()
                b=db.get(ResourceBooking,bid)
                assert "Fiktiver Auszahlungsnachweis" not in refund.note
                evidence=next(row for row in json.loads(b.cancellation_record_json)["refund_evidence"] if row["payment_id"]==pid)
                assert evidence["payment_refund_id"]==refund.id and evidence["reference"]=="Fiktiver Auszahlungsnachweis"
        with SessionLocal() as db:
            b=db.get(ResourceBooking,bid)
            assert b.status=="cancelled" and b.payment.status=="partially_refunded" and b.deposit_payment.status=="refunded"
            assert all(row["remaining"]==0 for row in cancellation.refunds_for_view(db,b))
            record=db.scalar(select(DmsRecord).where(DmsRecord.booking_id==b.id))
            assert record.closed_at is not None


def test_accounting_keeps_deposit_distinct_even_if_original_payment_embedded():
    from types import SimpleNamespace
    b=SimpleNamespace(deposit_payment_id=None,deposit_cents=3000)
    payment={"id":1,"ref":"SYN","received_cents":13000,"refunded_cents":0,"method":"transfer"}
    result=cancellation._accounting(b,15000,payment,None)
    assert result["retained_cents"]==10000 and result["new_due_cents"]==5000
    assert result["refund_plan"][0]["amount_cents"]==3000
    with pytest.raises(ValueError,match="Kaution"):
        cancellation._accounting(b,15000,payment|{"received_cents":12000,"refunded_cents":1000},None)
