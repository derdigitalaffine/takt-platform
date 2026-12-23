"""Rule-aware waiting never purchases, freezes a price, or bypasses occupancy/proof."""
import re
import pytest
from concurrent.futures import ThreadPoolExecutor
from sqlalchemy import select
from app import resources as rs, resource_price_rules as rules,res_wait,notify
from app.db import Resource,ResourceBooking,ResourceWait,Payment,Notification,LawText,SessionLocal
from app.resource_price_rules import ResourceBundlePriceRule
from conftest import client,csrf_of
from test_resource_rule_public import setup_public,revisions,synthetic_mail
from test_resource_price_rules import matrix
from test_resources import mails
from test_resource_annual_quota import quota_setup,grant,club_client
from test_resource_deferred_actual import cleanup_actual_payments


def blocked(matrix):
    staff,selection=setup_public(matrix);rid,slug=matrix[:2]
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid);res.waitlist=True
        q=rules.quote_rule_booking(db,res,selection)
        b=ResourceBooking(resource_id=rid,ref=f"RB-WAIT-BLOCK-{rid}",token=f"wait-block-{rid}",mode=q["mode"],
            starts_at=q["start"],ends_at=q["end"],unit_ids=",".join(str(x) for x in sorted(q["unit_ids"] or [])),
            status="confirmed",name="Fiktive Sperrbuchung")
        db.add(b);db.flush();bid=b.id
    return staff,selection,rid,slug,bid


def join(c,slug,selection,email):
    page=c.get(f"/r/{slug}")
    raw=selection|{"csrf":csrf_of(page.text),"action":"preview"}
    response=c.post(f"/r/{slug}/quote",data=raw)
    assert response.status_code==200 and response.json()["busy"] and response.json()["waitlist"]
    checked=c.post(f"/r/{slug}/book",data=raw)
    assert checked.status_code==200 and "Unverbindliche Rechenprobe" in checked.text
    assert 'value="book"' not in checked.text and 'value="wait"' in checked.text
    form=raw|revisions(checked.text)|{"action":"wait","accept_wait":"1","name":"Fiktiv Wartend","email":email,"title":"Fiktives Fest"}
    result=c.post(f"/r/{slug}/book",data=form)
    assert result.status_code==303 and "/r/w/" in result.headers["location"],result.text[-3000:]
    assert c.post(f"/r/{slug}/book",data=form).status_code==409
    mail=mails(email,"res_wait_confirm")[-1]
    assert c.get(re.search(r"/r/w/\S+/confirm/\S+",mail.body)[0]).status_code==303
    return form


def test_rule_waitlist_reprices_reserved_scope_and_never_creates_payment(matrix):
    staff,selection,rid,slug,bid=blocked(matrix)
    c=client();email="rule-wait-test@example.org"
    old_form=join(c,slug,selection,email)
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);w=db.scalar(select(ResourceWait).where(ResourceWait.resource_id==rid))
        assert w.status=="waiting" and res_wait.is_rule(w) and w.booking_id is None
        assert len(list(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid))))==1
        b.status="cancelled"
        row=db.scalar(select(ResourceBundlePriceRule).where(ResourceBundlePriceRule.resource_id==rid,ResourceBundlePriceRule.valid_from=="2036-01-01"))
        row.amount_cents+=100;db.flush()
        expected=rules.quote_rule_booking(db,b.resource,selection)["total"]
        assert expected!=37695
        assert res_wait.offer_next(db,b.resource,b.starts_at,b.ends_at)==1
        token=w.token
        n=db.scalar(select(Notification).where(Notification.to_addr==email,Notification.kind=="res_wait_offer"))
        assert notify._booking_delivery_allowed(db,n)
    other=client();page=other.get(f"/r/{slug}")
    other_quote=other.post(f"/r/{slug}/quote",data=selection|{"csrf":csrf_of(page.text),"action":"preview"}).json()
    assert other_quote["busy"] and other_quote["waitlist"]
    page=c.get(f"/r/w/{token}")
    assert "reservierter Zeitraum" in page.text and token in page.text
    raw=selection|{"csrf":csrf_of(page.text),"action":"preview","wait_token":token}
    checked=c.post(f"/r/{slug}/book",data=raw)
    assert checked.status_code==200 and old_form["revision"]!=revisions(checked.text)["revision"]
    data=raw|revisions(checked.text)|{"action":"book","accept_price":"1","terms":"1","name":"Fiktiv Wartend","email":email,"title":"Fiktives Fest"}
    assert c.post(f"/r/{slug}/book",data=data|{"revision":old_form["revision"]}).status_code==409
    assert c.post(f"/r/{slug}/book",data=data|{"email":"other@example.org"}).status_code==422
    assert c.post(f"/r/{slug}/book",data=data|{"am":"2036-01-03","bis":"2036-01-03"}).status_code==422
    assert c.post(f"/r/{slug}/book",data=data).status_code==303
    assert c.post(f"/r/{slug}/book",data=data).status_code==422
    with SessionLocal() as db:
        w=db.scalar(select(ResourceWait).where(ResourceWait.resource_id==rid));b=db.get(ResourceBooking,w.booking_id)
        assert w.status=="booked" and b.status=="requested" and b.pricing_basis=="rules"
        assert b.payment_id is None and b.deposit_payment_id is None and b.total_cents==expected
        assert rules.public_rule_evidence_current(db,b)
        n=db.scalar(select(Notification).where(Notification.to_addr==email,Notification.kind=="res_wait_offer"))
        assert not notify._booking_delivery_allowed(db,n)


def test_changed_source_and_price_pause_do_not_offer_rule_waitlist(matrix):
    staff,selection,rid,slug,bid=blocked(matrix)
    c=client();join(c,slug,selection,"rule-wait-source@example.org")
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);b.status="cancelled";db.get(LawText,matrix[2]).body_md+="\nAbweichende Testfassung"
        db.flush();assert res_wait.offer_next(db,b.resource,b.starts_at,b.ends_at)==0
        w=db.scalar(select(ResourceWait).where(ResourceWait.resource_id==rid));assert w.status=="waiting"
        assert not db.scalar(select(Notification).where(Notification.to_addr==w.email,Notification.kind=="res_wait_offer"))


def test_rule_offer_mail_guard_requires_current_price_and_exact_active_scope(matrix):
    staff,selection,rid,slug,bid=blocked(matrix)
    c=client();join(c,slug,selection,"rule-wait-mail@example.org")
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);b.status="cancelled";db.flush()
        assert res_wait.offer_next(db,b.resource,b.starts_at,b.ends_at)==1
        n=db.scalar(select(Notification).where(Notification.to_addr=="rule-wait-mail@example.org",Notification.kind=="res_wait_offer"))
        assert notify._booking_delivery_allowed(db,n)
        db.get(LawText,matrix[2]).body_md+="\nAbweichende Testfassung";db.flush()
        assert not notify._booking_delivery_allowed(db,n)


@pytest.mark.parametrize("mode",["hour","block"])
def test_rule_duration_waitlist_exact_scope_and_concurrent_consumption(matrix,mode):
    from test_resource_duration_rules import configure
    staff,url,selection,hour,block=configure(matrix)
    rid,slug=matrix[:2]
    if mode=="block":
        selection=selection|{"mode":"block","usage":"Blocknutzung","time_from":"","time_to":"","block_ids":'["a","b"]'}
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid);res.waitlist=True
        q=rules.quote_rule_booking(db,res,selection)
        b=ResourceBooking(resource_id=rid,ref=f"RB-DURATION-WAIT-{rid}",token=f"duration-wait-{rid}",mode=mode,
               starts_at=q["start"],ends_at=q["end"],unit_ids="",status="confirmed",name="Fiktive Sperrbuchung")
        db.add(b);db.flush();bid=b.id
    c=client();email=f"{mode}-wait@example.org";join(c,slug,selection,email)
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);b.status="cancelled";db.flush()
        assert res_wait.offer_next(db,b.resource,b.starts_at,b.ends_at)==1
        w=db.scalar(select(ResourceWait).where(ResourceWait.resource_id==rid));token=w.token
    def form_for(c):
        page=c.get(f"/r/w/{token}");assert page.status_code==200
        raw=selection|{"csrf":csrf_of(page.text),"action":"preview","wait_token":token}
        ready=c.post(f"/r/{slug}/book",data=raw);assert ready.status_code==200
        return raw|revisions(ready.text)|{"action":"book","accept_price":"1","terms":"1","name":"Fiktiv","email":email,"title":"Fiktiv"}
    c2=client();f1=form_for(c);f2=form_for(c2)
    with ThreadPoolExecutor(2) as pool:
        a=pool.submit(c.post,f"/r/{slug}/book",data=f1);b=pool.submit(c2.post,f"/r/{slug}/book",data=f2)
        result=sorted([a.result().status_code,b.result().status_code])
    assert result in ([303,409],[303,422])
    with SessionLocal() as db:
        w=db.scalar(select(ResourceWait).where(ResourceWait.resource_id==rid));b=db.get(ResourceBooking,w.booking_id)
        assert w.status=="booked" and b.status=="requested" and b.mode==mode and b.payment_id is None
        assert rules.public_rule_evidence_current(db,b)
        assert len(list(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid,ResourceBooking.status=="requested"))))==1


def test_waiting_club_does_not_reserve_annual_allowance_and_requires_same_signed_account(matrix,quota_setup):
    from app.db import ResourceClub
    staff,url,selection,rule,ids=quota_setup;rid,slug=matrix[:2]
    grant(staff,rid,ids[0]);c=club_client("quota-a@example.org")
    with SessionLocal.begin() as db:
        res=db.get(Resource,rid);res.waitlist=True
        club=db.get(ResourceClub,ids[0]);q=rules.quote_rule_booking(db,res,selection,club=club)
        b=ResourceBooking(resource_id=rid,ref=f"RB-QUOTA-WAIT-{rid}",token=f"quota-wait-{rid}",mode="day",
            starts_at=q["start"],ends_at=q["end"],unit_ids="",status="confirmed",name="Fiktive Sperrbuchung")
        db.add(b);db.flush();bid=b.id
    page=c.get(f"/r/{slug}")
    raw=selection|{"csrf":csrf_of(page.text),"action":"preview"}
    checked=c.post(f"/r/{slug}/book",data=raw);assert checked.status_code==200
    form=raw|revisions(checked.text)|{"action":"wait","accept_wait":"1","title":"Fiktiv"}
    assert c.post(f"/r/{slug}/book",data=form).status_code==303
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);w=db.scalar(select(ResourceWait).where(ResourceWait.resource_id==rid))
        assert w.club_id==ids[0] and w.status=="waiting" and not w.booking_id
        assert rules.quote_rule_booking(db,b.resource,selection|{"am":"2035-09-12"},club=db.get(ResourceClub,ids[0]))["quota_summary"]["available"]==1
        b.status="cancelled";db.flush();assert res_wait.offer_next(db,b.resource,b.starts_at,b.ends_at)==1
        token=w.token
    other=club_client("quota-b@example.org");page=other.get(f"/r/w/{token}")
    assert "derzeit nicht direkt anfragbar" in page.text
    assert other.post(f"/r/{slug}/book",data=selection|{"csrf":csrf_of(page.text),"action":"preview","wait_token":token}).status_code==422
    page=c.get(f"/r/w/{token}");assert "reservierter Zeitraum" in page.text
    ready=c.post(f"/r/{slug}/book",data=raw|{"csrf":csrf_of(page.text),"wait_token":token})
    assert ready.status_code==200
    data=selection|revisions(ready.text)|{"csrf":csrf_of(ready.text),"action":"book","accept_price":"1","title":"Fiktiv","wait_token":token}
    assert c.post(f"/r/{slug}/book",data=data).status_code==303
    with SessionLocal() as db:
        w=db.scalar(select(ResourceWait).where(ResourceWait.resource_id==rid));b=db.get(ResourceBooking,w.booking_id)
        assert b.status=="requested" and b.club_id==ids[0] and b.annual_quota_id and b.payment_id is None


def test_rule_wait_never_converts_deleted_club_to_anonymous():
    import json
    w=ResourceWait(club_id=None,data_json=json.dumps({"_rule_wait":"1","_rule_club_id":"17"}),email="test@example.org")
    assert res_wait.is_rule(w) and not res_wait.rule_owner_matches(w,None)


def test_cancellation_and_booking_of_offer_race_is_atomic(matrix):
    staff,selection,rid,slug,bid=blocked(matrix)
    c=client();email="rule-wait-withdraw@example.org";join(c,slug,selection,email)
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);b.status="cancelled";db.flush()
        assert res_wait.offer_next(db,b.resource,b.starts_at,b.ends_at)==1
        token=db.scalar(select(ResourceWait).where(ResourceWait.resource_id==rid)).token
    page=c.get(f"/r/w/{token}")
    raw=selection|{"csrf":csrf_of(page.text),"action":"preview","wait_token":token}
    ready=c.post(f"/r/{slug}/book",data=raw)
    data=raw|revisions(ready.text)|{"action":"book","accept_price":"1","terms":"1","name":"Fiktiv","email":email,"title":"Fiktiv"}
    c2=client();withdraw={"csrf":csrf_of(c2.get(f"/r/w/{token}").text)}
    with ThreadPoolExecutor(2) as pool:
        a=pool.submit(c.post,f"/r/{slug}/book",data=data);b=pool.submit(c2.post,f"/r/w/{token}/cancel",data=withdraw)
        accepted=a.result().status_code;assert b.result().status_code==303
    with SessionLocal() as db:
        w=db.scalar(select(ResourceWait).where(ResourceWait.resource_id==rid))
        rows=list(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid,ResourceBooking.status=="requested")))
        if accepted==303:assert w.status=="booked" and len(rows)==1 and w.booking_id==rows[0].id
        else:assert accepted in (409,422) and w.status=="cancelled" and not rows and not w.booking_id
