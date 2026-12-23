"""Source-defined rental days use real time windows without changing day counts."""
import json
from datetime import date,timedelta
import pytest
from sqlalchemy import select
from app import resource_price_rules as rules,resource_rule_policies as policy,resources as rs,notify
from app.db import Resource,ResourceBooking,ResourceClosure,SessionLocal,to_local
from app.resource_price_rules import ResourcePriceRule
from conftest import client,csrf_of,settings
from test_resource_price_rules import matrix,session
from test_resource_rule_public import setup_public,revisions
from test_resources import confirm_link


def configure(matrix):
    staff,url,data=session(matrix);setup_public(matrix)
    payload=data|{"usage":"Fiktiver Nutzungstag","amount":"112,30","day_window_start":"10:00","day_window_end":"10:00",
        "day_window_end_mode":"next","day_window_locator":"§ 8 Übergabe und Rückgabe"}
    assert staff.post(url,data=payload).status_code==303
    selection={"am":"2035-09-11","room_key":"all","usage":payload["usage"],"tariff_id":payload["tariff_id"],"persons":"2"}
    return staff,url,payload,selection


def test_day_window_counts_one_day_actual_span_and_adjacent_dates(matrix):
    staff,url,payload,selection=configure(matrix);rid=matrix[0]
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid);q=rules.quote_rule_booking(db,res,selection)
        assert len(q["day_proof"])==1 and q["rent_cents"]==11230
        assert to_local(q["start"]).hour==10 and to_local(q["end"]).hour==10
        assert to_local(q["end"]).date()==date(2035,9,12)
        assert "10:00" in q["when"] and "12.09.2035" in q["when"]
        b=ResourceBooking(resource_id=rid,ref="RB-FIKTIV-DAY-WINDOW",token="day-window-block",mode="day",status="confirmed",
            starts_at=q["start"],ends_at=q["end"],unit_ids="",name="Fiktiv")
        db.add(b);db.flush()
        assert rules.quote_rule_booking(db,res,selection|{"am":"2035-09-12"})["ok"]
        with pytest.raises(ValueError,match="Belegt"):rules.quote_rule_booking(db,res,selection)
        res.buffer_after=15;db.flush()
        with pytest.raises(ValueError,match="Belegt"):rules.quote_rule_booking(db,res,selection|{"am":"2035-09-12"})
        res.buffer_after=0;db.flush()
        e=rs.calendar_events(db,[res],q["start"]-timedelta(days=1),q["end"]+timedelta(days=1),"public")
        assert len(e)==1 and e[0]["allDay"] is False
        # A technical calendar closure after midnight but before the return really overlaps.
        db.add(ResourceClosure(resource_id=rid,starts_at=q["end"]-timedelta(hours=1),ends_at=q["end"]+timedelta(hours=1)))
        db.flush()
        with pytest.raises(ValueError):rules.quote_rule_booking(db,res,selection)


def test_dst_window_safe_actual_elapsed_time_and_ambiguous_boundary(matrix):
    staff,url,payload,selection=configure(matrix)
    with SessionLocal() as db:
        res=db.get(Resource,matrix[0]);q=rules.quote_rule_booking(db,res,selection|{"am":"2036-03-29"})
        assert q["end"]-q["start"]==timedelta(hours=23) and len(q["day_proof"])==1 and q["rent_cents"]==11230
    assert staff.post(url,data=payload|{"usage":"Fiktiv unklar","day_window_start":"02:30","day_window_end":"02:30"}).status_code==303
    with SessionLocal() as db:
        res=db.get(Resource,matrix[0])
        with pytest.raises(ValueError,match="Zeitumstellung"):
            rules.quote_rule_booking(db,res,selection|{"am":"2036-03-30","usage":"Fiktiv unklar"})


def test_day_window_public_evidence_and_calendar_advisory(matrix,monkeypatch):
    staff,url,payload,selection=configure(matrix);rid,slug=matrix[:2]
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    monkeypatch.setattr(notify,"process_queue",lambda *a,**kw:0)
    c=client();page=c.get(f"/r/{slug}")
    assert "Zeitfenster prüfen" in c.get("/r?date=2035-09-11").text
    raw=selection|{"csrf":csrf_of(page.text),"action":"preview"}
    checked=c.post(f"/r/{slug}/book",data=raw);assert checked.status_code==200 and "§ 8 Übergabe und Rückgabe" in checked.text
    form=raw|revisions(checked.text)|{"action":"book","accept_price":"1","terms":"1","name":"Fiktiv","title":"Fiktiv","email":"day-window@example.org"}
    assert c.post(f"/r/{slug}/book",data=form).status_code==303
    assert c.get(confirm_link(form["email"])).status_code==303
    with SessionLocal.begin() as db:
        b=db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id==rid))
        assert b.status=="requested" and rules.public_rule_evidence_current(db,b) and to_local(b.starts_at).hour==10
        saved=json.loads(b.rule_inputs_json);assert saved["day_window"]["next_day"]
        row=db.scalar(select(ResourcePriceRule).where(ResourcePriceRule.resource_id==rid,ResourcePriceRule.usage==payload["usage"]))
        p=policy.load(row.policy_json);p["day_window"]["start"]="11:00";row.policy_json=json.dumps(policy.canonical(p));db.flush()
        assert not rules.public_rule_evidence_current(db,b)


def test_native_window_and_period_promotion_preserve_actual_boundaries(matrix):
    import re
    from test_resource_price_rules import _native_confirm_form
    staff,url,payload,selection=configure(matrix);rid=matrix[0]
    path=f"/resources/{rid}/buchungsanfrage-mit-preis"
    with SessionLocal.begin() as db:db.get(Resource,rid).terms_text=""
    page,form=_native_confirm_form(staff,path,selection)
    assert "am Folgetag" in page.text
    response=staff.post(path,data=form)
    assert response.status_code==303
    detail=response.headers["location"]
    bid=int(detail.rsplit("/",1)[-1])
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid)
        assert rules.native_rule_evidence_current(db,b)
        assert "§ 8 Übergabe und Rückgabe" in rs._values(db,b)["positionen"]
        assert to_local(b.ends_at).date()==date(2035,9,12)
        b.resource.max_days=4
        b.resource.max_advance_days=5000
    assert "§ 8 Übergabe und Rückgabe" in staff.get(detail).text
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);b.status="confirmed";token=b.token
    ics=client().get(f"/r/b/{token}/termin.ics")
    assert ics.status_code==200 and "DTSTART:20350911T080000Z" in ics.text and "DTEND:20350912T080000Z" in ics.text
    assert staff.post(url,data=payload|{"usage":"Fiktiver Folgetag","amount":"85,00"}).status_code==303
    later=selection|{"am":"2035-09-14","bis":"2035-09-15","folge_nutzung":"Fiktiver Folgetag"}
    _,form=_native_confirm_form(staff,path,later)
    response=staff.post(path,data=form)
    assert response.status_code==303
    detail=response.headers["location"]
    bid=int(detail.rsplit("/",1)[-1])
    page=staff.get(detail+"/uebernehmen");assert page.status_code==200
    rev=re.search(r'name="revision" value="([a-f0-9]{64})"',page.text)[1]
    assert staff.post(detail+"/uebernehmen",data={"csrf":csrf_of(page.text),"revision":rev,"confirm_promotion":"1"}).status_code==303
    with SessionLocal() as db:
        b=db.get(ResourceBooking,bid)
        assert b.status=="requested" and rules.native_rule_evidence_current(db,b)
        assert to_local(b.starts_at).date()==date(2035,9,14) and to_local(b.ends_at).date()==date(2035,9,16)
        assert to_local(b.ends_at).hour==10


def test_conflicting_daily_windows_fail_closed(matrix):
    staff,url,payload,selection=configure(matrix)
    assert staff.post(url,data=payload|{"usage":"Fiktive anderen Zeiten","day_window_start":"12:00"}).status_code==303
    with SessionLocal.begin() as db:
        res=db.get(Resource,matrix[0]);res.max_days=4
        with pytest.raises(ValueError,match="dasselbe belegte Tageszeitfenster"):
            rules.quote_rule_booking(db,res,selection|{"bis":"2035-09-12","folge_nutzung":"Fiktive anderen Zeiten"})
