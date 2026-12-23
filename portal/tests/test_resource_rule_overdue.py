"""A legal rate does not imply automatic contract termination on nonpayment."""
from datetime import timedelta
from sqlalchemy import select
from app import resources, resource_price_rules as rules, notify
from app.db import ResourceBooking, Resource, Payment, SessionLocal, utcnow
from conftest import client, csrf_of,settings
from test_resource_price_rules import matrix
from test_resource_rule_public import setup_public,preview
from test_resources import confirm_link
from test_resource_deferred_actual import cleanup_actual_payments


def test_rule_payment_late_does_not_cancel_or_release_booking(matrix,cleanup_actual_payments,monkeypatch):
    staff,selection=setup_public(matrix);rid,slug=matrix[:2]
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    monkeypatch.setattr(notify,"process_queue",lambda *args,**kw:0)
    c=client()
    form=preview(c,slug,selection);form["email"]="late-rule@example.org"
    assert c.post(f"/r/{slug}/book",data=form).status_code==303
    assert c.get(confirm_link(form["email"])).status_code==303
    with SessionLocal() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
        assert rules.public_rule_evidence_current(db,b);bid=b.id
    detail=f"/resources/bookings/{bid}"
    page=staff.get(detail);assert staff.post(detail+"/decide",data={"csrf":csrf_of(page.text),"accept":"1"}).status_code==303
    notices=[]
    monkeypatch.setattr(resources,"_staff_mail",lambda db,b,msg:notices.append((b.id,msg)))
    monkeypatch.setattr(resources,"release",lambda *args:(_ for _ in ()).throw(AssertionError("must not release")))
    monkeypatch.setattr(resources.pay,"cancel",lambda *args,**kw:(_ for _ in ()).throw(AssertionError("must not cancel")))
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);p=b.payment
        assert b.status=="confirmed" and p.status=="open"
        p.due_at=utcnow()-timedelta(minutes=1)
        saved=p.amount_cents
        resources.on_payment(db,p,"overdue")
        assert b.status=="confirmed" and p.status=="open" and p.amount_cents==saved
        assert resources.conflicts(db,b.resource,resources.unit_ids(b),b.starts_at,b.ends_at)
        assert notices==[(bid,"Zahlfrist abgelaufen – Entscheidung erforderlich")]


def test_legacy_noninvoice_expiry_unchanged_and_rule_mixed_group_protected(matrix,cleanup_actual_payments,monkeypatch):
    seen=[]
    monkeypatch.setattr(resources,"_staff_mail",lambda *args:None)
    monkeypatch.setattr(resources,"_mail_many",lambda *args:None)
    monkeypatch.setattr(resources,"sync_dms",lambda *args,**kw:None)
    monkeypatch.setattr(resources,"release",lambda db,b:seen.append(b.id))
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);start=utcnow()+timedelta(days=10);end=start+timedelta(hours=1)
        p=resources.pay.create(db,kind="resource",purpose="Fiktiv",lines=[{"label":"Fiktiv","unit_cents":1000}],methods="transfer")
        first=ResourceBooking(resource_id=res.id,ref="RB-OLD-LATE",token="old-late",mode="hour",status="confirmed",pricing_basis="legacy",
                              starts_at=start,ends_at=end,name="Fiktiv",payment_id=p.id)
        db.add(first);db.flush()
        resources.on_payment(db,p,"overdue")
        assert first.status=="expired" and p.status=="cancelled" and seen==[first.id]
        p2=resources.pay.create(db,kind="resource",purpose="Fiktiv",lines=[{"label":"Fiktiv","unit_cents":1000}],methods="transfer")
        second=ResourceBooking(resource_id=res.id,ref="RB-MIX-OLD",token="mix-old",mode="hour",status="confirmed",pricing_basis="legacy",
                              starts_at=start,ends_at=end,name="Fiktiv",payment_id=p2.id)
        third=ResourceBooking(resource_id=res.id,ref="RB-MIX-RULE",token="mix-rule",mode="hour",status="confirmed",pricing_basis="native_rules",
                              starts_at=start,ends_at=end,name="Fiktiv",payment_id=p2.id)
        db.add_all([second,third]);db.flush();resources.on_payment(db,p2,"overdue")
        assert second.status==third.status=="confirmed" and p2.status=="open" and seen==[first.id]
