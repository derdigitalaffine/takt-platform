"""Calendar-day lead times and explicit exceptions bind actual request timing."""
from datetime import datetime,timedelta
import json,re
import pytest
from app import resource_price_rules as rules,resource_rule_policies as policies,resources
from app.db import Resource,ResourceBooking,SessionLocal,LOCAL_TZ
from sqlalchemy import select
from conftest import client,csrf_of,settings
from test_resource_price_rules import matrix,session
from test_resource_rule_public import setup_public,revisions
from test_resource_deferred_actual import cleanup_actual_payments
from test_resources import confirm_link


def configure(matrix):
    staff,url,data=session(matrix);setup_public(matrix)
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.min_notice_hours=336;res.max_days=3
    normal=data|{"usage":"Regulär","amount":"100,00","notice_days":"14","notice_locator":"§ 5 Vierzehn Tage"}
    special=data|{"usage":"Bestattung","amount":"50,00","notice_days":"0","notice_locator":"§ 5 Ausnahme"}
    plain=data|{"usage":"Allgemeiner Vorlauf","amount":"50,00"}
    for form in (normal,special,plain):assert staff.post(url,data=form).status_code==303
    selection={"room_key":"all","tariff_id":data["tariff_id"],"usage":"Regulär","am":"2035-09-11","persons":"2"}
    return staff,url,selection,normal


def at(day,hour=12):
    from datetime import timezone
    return datetime.fromisoformat(day).replace(hour=hour,tzinfo=LOCAL_TZ).astimezone(timezone.utc).replace(tzinfo=None)


def move_clock(monkeypatch,now):
    monkeypatch.setattr(rules,"utcnow",lambda:now)
    monkeypatch.setattr(resources,"utcnow",lambda:now)
    from app import routes_resources_public,routes_resources
    monkeypatch.setattr(routes_resources_public,"utcnow",lambda:now)
    monkeypatch.setattr(routes_resources,"utcnow",lambda:now)


def test_calendar_days_exact_and_explicit_same_day_exception(matrix,monkeypatch):
    staff,url,selection,normal=configure(matrix)
    with SessionLocal() as db:
        res=db.get(Resource,matrix[0])
        move_clock(monkeypatch,at("2035-08-28",16))
        q=rules.quote_rule_booking(db,res,selection)
        assert q["notice_proof"]["rows"][0]["policy"]["calendar_days"]==14
        assert q["notice_proof"]["fallback_hours"] is None
        move_clock(monkeypatch,at("2035-08-29"))
        with pytest.raises(ValueError,match="14 Kalendertage"):
            rules.quote_rule_booking(db,res,selection)
        move_clock(monkeypatch,at("2035-09-11"))
        q=rules.quote_rule_booking(db,res,selection|{"usage":"Bestattung"})
        assert q["notice_proof"]["rows"][0]["policy"]["calendar_days"]==0 and q["start"]<at("2035-09-11")
        with pytest.raises(ValueError,match="Vorlauf"):
            rules.quote_rule_booking(db,res,selection|{"usage":"Bestattung","bis":"2035-09-12","folge_nutzung":"Allgemeiner Vorlauf"})


def test_notice_validation_requires_explicit_source():
    assert policies.notice_from_form({"notice_days":"0","notice_locator":"Ausnahme"})["calendar_days"]==0
    assert policies.notice_from_form({}) is None
    with pytest.raises(ValueError):policies.notice_from_form({"notice_days":"0"})
    with pytest.raises(ValueError):policies.notice_from_form({"notice_locator":"Quelle"})


def test_timely_request_can_be_approved_later_using_original_application_time(matrix,cleanup_actual_payments,monkeypatch):
    from app import notify
    monkeypatch.setattr(notify,"process_queue",lambda *a,**k:0)
    staff,url,selection,normal=configure(matrix)
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    move_clock(monkeypatch,at("2035-08-28",16))
    monkeypatch.setattr(resources,"expire_unconfirmed",lambda:0)
    rid,slug=matrix[:2]
    endpoint=f"/r/{slug}/book"
    with client() as c:
        home=c.get(f"/r/{slug}")
        assert re.search(r'id="rule-am"[^>]+min="2035-08-28"',home.text)
        checked=c.post(endpoint,data=selection|{"csrf":csrf_of(home.text),"action":"preview"})
        assert checked.status_code==200 and "Belegte Antragsfrist" in checked.text and "14 Kalendertage" in checked.text
        form=selection|revisions(checked.text)|{"csrf":csrf_of(checked.text),"action":"book","accept_price":"1","terms":"1",
          "name":"Fiktiv","title":"Test","email":"notice-test@example.org"}
        assert c.post(endpoint,data=form).status_code==303
        with SessionLocal.begin() as db:
            b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).one()
            assert b.created_at==at("2035-08-28",16)
        assert c.get(confirm_link(form["email"])).status_code==303
    with SessionLocal.begin() as db:
        b=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).one()
        bid=b.id;assert b.created_at==at("2035-08-28",16)
        assert b.status=="requested"
        assert rules.public_rule_evidence_current(db,b)
    move_clock(monkeypatch,at("2035-09-10",12))
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid)
        assert rules.public_rule_evidence_current(db,b)
        saved=b.created_at;b.created_at=at("2035-08-29")
        assert not rules.public_rule_evidence_current(db,b)
        b.created_at=saved
    calls=[]
    monkeypatch.setattr(resources,"_finalize",lambda db,b:calls.append(b.id))
    detail=staff.get(f"/resources/bookings/{bid}")
    assert staff.post(f"/resources/bookings/{bid}/decide",data={"csrf":csrf_of(detail.text),"accept":"1"}).status_code==303
    assert calls==[bid]


def test_offer_acceptance_must_itself_meet_notice_and_later_approval_reuses_acceptance(matrix,monkeypatch):
    from app import resource_individual_requests as ind
    from test_resource_deposit_order import decision
    staff,url,selection,normal=configure(matrix)
    payload=normal|{"usage":"Regulär mit Anordnung","deposit_from_1":"2030-01-01","deposit_until_1":"2040-01-01",
          "deposit_kind_1":"fixed","deposit_value_1":"30,00","deposit_locator_1":"§ 6","deposit_authority_1":"Ortsbürgermeister"}
    assert staff.post(url,data=payload).status_code==303
    rid=matrix[0]
    timely=at("2035-08-28",10)
    move_clock(monkeypatch,timely);monkeypatch.setattr(ind,"utcnow",lambda:timely)
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid);vals=selection|{"usage":"Regulär mit Anordnung"}
        b=ind.create_inquiry(db,res,vals,{"name":"Fiktiv","email":"notice-offer@example.org","title":"Test","persons":2},{})
        b.created_at=timely
        assert ind.verify_email(b,b.confirm_code)
        depo=policies.deposit_decision_from_form(decision(),1)
        draft,q=ind.prepare_offer(db,b,None,1,deposit_decision=depo)
        offer,_=ind.record_offer(db,b,None,1,ind.draft_revision(draft),deposit_decision=depo)
        late=at("2035-08-29")
        move_clock(monkeypatch,late);monkeypatch.setattr(ind,"utcnow",lambda:late)
        with pytest.raises(ValueError):
            ind.accept_offer(db,b,offer["digest"])
        assert b.status=="price_offered"
        move_clock(monkeypatch,timely);monkeypatch.setattr(ind,"utcnow",lambda:timely)
        ind.accept_offer(db,b,offer["digest"])
        assert b.status=="requested"
        move_clock(monkeypatch,at("2035-09-10"));monkeypatch.setattr(ind,"utcnow",lambda:at("2035-09-10"))
        assert rules.public_rule_evidence_current(db,b)
