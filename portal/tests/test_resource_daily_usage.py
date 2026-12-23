"""Exact setup/use/teardown choices on contiguous days, no price fallback."""
import re
import pytest
from sqlalchemy import select
from app import resource_price_rules as rules,resources as rs,res_wait,notify
from app.db import Resource,ResourceBooking,ResourceWait,SessionLocal
from app.resource_price_rules import ResourceBookingRentReview,ResourcePriceRule
from conftest import client,csrf_of,settings
from test_resource_price_rules import matrix,session,_native_confirm_form
from test_resource_rule_public import setup_public,revisions
from test_resources import confirm_link


def configured(matrix):
    staff,url,data=session(matrix);setup_public(matrix)
    for use,amount,source in (("Fiktiver Aufbau","35,17","§ 1 Aufbau"),("Fiktive Veranstaltung","90,23","§ 2 Nutzung"),("Fiktiver Abbau","24,11","§ 3 Abbau")):
        assert staff.post(url,data=data|{"usage":use,"amount":amount,"source_locator":source}).status_code==303
    selection={"am":"2035-09-11","bis":"2035-09-13","usage":"Fiktiver Aufbau","room_key":"all",
               "tariff_id":data["tariff_id"],"persons":"2","daily_usages":"Fiktive Veranstaltung\nFiktiver Abbau"}
    return staff,selection


def test_profile_exact_dates_no_implicit_defaults(matrix):
    staff,selection=configured(matrix)
    with SessionLocal() as db:
        res=db.get(Resource,matrix[0]);q=rules.quote_rule_booking(db,res,selection)
        assert [x["rent_cents"] for x in q["day_proof"]]==[3517,9023,2411]
        assert [x["usage"] for x in q["day_proof"]]==["Fiktiver Aufbau","Fiktive Veranstaltung","Fiktiver Abbau"]
        reordered=rules.quote_rule_booking(db,res,selection|{"daily_usages":"Fiktiver Abbau\nFiktive Veranstaltung"})
        assert reordered["total"]==q["total"] and reordered["revision"]!=q["revision"]
        for bad in ({"daily_usages":"Fiktive Veranstaltung"},{"daily_usages":"Fiktiver Abbau\n\nFiktive Veranstaltung"},
                    {"daily_usages":"Fiktiver Abbau\nNicht belegt"},{"folge_nutzung":"Fiktive Veranstaltung"},
                    {"bis":"2035-09-11"},{"mode":"hour","time_from":"09:00","time_to":"10:00"}):
            with pytest.raises(ValueError):rules.quote_rule_booking(db,res,selection|bad)


def test_profile_public_submit_never_swaps_equal_total_and_native_promotion(matrix,monkeypatch):
    staff,selection=configured(matrix);rid,slug=matrix[:2]
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    monkeypatch.setattr(notify,"process_queue",lambda *a,**kw:0)
    c=client();page=c.get(f"/r/{slug}")
    raw=selection|{"csrf":csrf_of(page.text),"action":"preview"}
    checked=c.post(f"/r/{slug}/book",data=raw)
    assert checked.status_code==200 and all(x in checked.text for x in ("§ 1 Aufbau","§ 2 Nutzung","§ 3 Abbau"))
    data=raw|revisions(checked.text)|{"action":"book","accept_price":"1","terms":"1","name":"Fiktiv","title":"Fiktiv","email":"profile-test@example.org"}
    assert c.post(f"/r/{slug}/book",data=data|{"daily_usages":"Fiktiver Abbau\nFiktive Veranstaltung"}).status_code==409
    assert c.post(f"/r/{slug}/book",data=data).status_code==303
    assert c.get(confirm_link(data["email"])).status_code==303
    with SessionLocal.begin() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid));bid=b.id
        assert b.status=="requested" and rules.public_rule_evidence_current(db,b)
        checks=rules.native_request_saved_checks(db,b)
        assert [x.usage for x in checks]==["Fiktiver Aufbau","Fiktive Veranstaltung","Fiktiver Abbau"]
        old=checks[1].usage;checks[1].usage="Fiktiver Abbau";db.flush()
        assert not rules.public_rule_evidence_current(db,b)
        checks[1].usage=old;db.flush()
        assert rules.public_rule_evidence_current(db,b)
        b.resource.terms_text=""
    path=f"/resources/{rid}/buchungsanfrage-mit-preis";native=selection|{"am":"2035-09-18","bis":"2035-09-20"}
    _,form=_native_confirm_form(staff,path,native)
    response=staff.post(path,data=form);assert response.status_code==303
    detail=response.headers["location"]
    page=staff.get(detail+"/uebernehmen");assert page.status_code==200 and "§ 3 Abbau" in page.text
    rev=re.search(r'name="revision" value="([a-f0-9]{64})"',page.text)[1]
    assert staff.post(detail+"/uebernehmen",data={"csrf":csrf_of(page.text),"revision":rev,"confirm_promotion":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid,ResourceBooking.id!=bid))
        assert b.status=="requested" and rules.native_rule_evidence_current(db,b)
        assert [x.usage for x in rules.native_request_saved_checks(db,b)]==["Fiktiver Aufbau","Fiktive Veranstaltung","Fiktiver Abbau"]


def test_daily_profile_waiting_keeps_exact_selection_and_reprices(matrix,monkeypatch):
    from test_resource_rule_waitlist import join
    staff,selection=configured(matrix);rid,slug=matrix[:2]
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    monkeypatch.setattr(notify,"process_queue",lambda *a,**kw:0)
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid);res.waitlist=True
        q=rules.quote_rule_booking(db,res,selection)
        b=ResourceBooking(resource_id=rid,ref="RB-PROFILE-WAIT",token="profile-wait-block",mode="day",status="confirmed",
              starts_at=q["start"],ends_at=q["end"],unit_ids="",name="Fiktive Sperre")
        db.add(b);db.flush();bid=b.id
    c=client();email="profile-wait@example.org";join(c,slug,selection,email)
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);b.status="cancelled";db.flush()
        assert res_wait.offer_next(db,b.resource,b.starts_at,b.ends_at)==1
        w=db.scalar(select(ResourceWait).where(ResourceWait.resource_id==rid))
        assert res_wait.data_of(w)["daily_usages"]==selection["daily_usages"];token=w.token
    page=c.get(f"/r/w/{token}")
    raw=selection|{"csrf":csrf_of(page.text),"action":"preview","wait_token":token}
    checked=c.post(f"/r/{slug}/book",data=raw)
    assert checked.status_code==200 and "§ 3 Abbau" in checked.text
    form=raw|revisions(checked.text)|{"action":"book","accept_price":"1","terms":"1","name":"Fiktiv","title":"Fiktiv","email":email}
    assert c.post(f"/r/{slug}/book",data=form).status_code==303
    with SessionLocal() as db:
        w=db.scalar(select(ResourceWait).where(ResourceWait.resource_id==rid));b=db.get(ResourceBooking,w.booking_id)
        assert b.status=="requested" and rules.public_rule_evidence_current(db,b)
        assert [x.usage for x in rules.native_request_saved_checks(db,b)]==["Fiktiver Aufbau","Fiktive Veranstaltung","Fiktiver Abbau"]


def test_uniform_and_explicit_identical_profile_keep_same_quote_revision(matrix):
    staff,selection=configured(matrix)
    with SessionLocal() as db:
        res=db.get(Resource,matrix[0])
        vals=selection|{"daily_usages":"Fiktive Veranstaltung\nFiktive Veranstaltung"}
        a=rules.quote_rule_booking(db,res,vals)
        b=rules.quote_rule_booking(db,res,vals|{"daily_usages":"","folge_nutzung":"Fiktive Veranstaltung"})
        assert a["revision"]==b["revision"] and a["lines"]==b["lines"]
