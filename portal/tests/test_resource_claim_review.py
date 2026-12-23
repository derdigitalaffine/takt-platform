"""Review booking-owned claims without changing historical payer details."""
from sqlalchemy import select
from app import notify,payments as pay,resource_payment_terms as terms,resource_cancellation as cancellation,resources
from app.db import ResourceBooking,Payment,Notification,SessionLocal
from conftest import client,csrf_of
from test_resource_price_rules import matrix
from test_resource_payment_terms import setup_booking,issue
from test_resource_cancellation_policy import make_booking
from test_resource_deferred_actual import cleanup_actual_payments


def test_contact_correction_retains_issued_payer_but_suppresses_old_reminder(matrix,cleanup_actual_payments,monkeypatch):
    staff,c,bid,token,detail=setup_booking(matrix,monkeypatch)
    issue(staff,detail,"deposit",{})
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=b.deposit_payment;pid=p.id
        assert pay.send_mail(db,p,"pay_request")
        db.flush()
        n=db.scalars(select(Notification).where(Notification.kind=="pay_request",Notification.to_addr==p.payer_email).order_by(Notification.id.desc())).first()
        nid=n.id;assert notify._booking_delivery_allowed(db,n)
        original=p.payer_email
        contact={key:getattr(b,key) for key in resources.CONTACT_FIELDS}
    path=detail+"/kontakt"
    page=staff.get(path);assert page.status_code==200
    assert staff.post(path,data=contact|{"csrf":csrf_of(page.text),"email":"new-contact@example.org"}).status_code==303
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=db.get(Payment,pid);n=db.get(Notification,nid)
        assert b.email=="new-contact@example.org" and p.payer_email==original
        assert terms.claim_valid(db,p)  # frozen historical payer has not been changed
        assert not terms.notification_contact_current(db,p)
        assert not notify._booking_delivery_allowed(db,n)
        assert not pay.send_mail(db,p,"pay_request")
        old_mails=set(db.scalars(select(Notification.id).where(Notification.kind=="pay_receipt",Notification.to_addr==p.payer_email)))
        assert pay.mark_paid(db,p,"transfer","Fiktiver Kassenabgleich")
        assert p.status=="paid"
        assert set(db.scalars(select(Notification.id).where(Notification.kind=="pay_receipt",Notification.to_addr==p.payer_email)))==old_mails


def test_all_rule_booking_claims_use_reviewed_cancellation_or_handover(matrix,cleanup_actual_payments,monkeypatch):
    c=client();staff,detail,bid,token=make_booking(c,matrix,monkeypatch)
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=b.payment;pid=p.id
        assert not terms.has_terms(b) and cancellation.protected_booking_claim(db,p)
        assert not pay.cancel(db,p,"Fiktiv","Nicht geprüft")
        assert p.status=="open" and b.status=="confirmed"
    path=f"/payments/{pid}";page=staff.get(path)
    assert page.status_code==200 and f'action="{path}/cancel"' not in page.text
    assert staff.post(path+"/cancel",data={"csrf":csrf_of(page.text),"note":"Fiktiv"}).status_code==303
    with SessionLocal.begin() as db:
        p=db.get(Payment,pid);assert p.status=="open"
        assert pay.mark_paid(db,p,"cash","Fiktiv")
    page=staff.get(path)
    assert "Erstattung am Buchungsvorgang prüfen" in page.text and f'action="{path}/refund"' not in page.text
    assert staff.post(path+"/refund",data={"csrf":csrf_of(page.text),"amount":"1,00","refund_method":"cash"}).status_code==303
    with SessionLocal() as db:
        p=db.get(Payment,pid);b=db.get(ResourceBooking,bid)
        assert p.refunded_cents==0 and b.status=="confirmed"
