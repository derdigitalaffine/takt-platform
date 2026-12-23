"""A sourced request for priority is not a booking and never displaces existing use."""
import json,re
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pytest
from sqlalchemy import select
from app import resource_price_rules as rules,resources as rs,res_wait,notify,resource_priority as priority
from app.db import Resource,ResourceBooking,ResourceWait,SessionLocal,Payment,LawText
from conftest import client,csrf_of,settings,login
from test_resource_price_rules import matrix,session,ADMIN
from test_resource_rule_public import setup_public,revisions


def configure(matrix,monkeypatch):
    staff,url,data=session(matrix);setup_public(matrix)
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    monkeypatch.setattr(notify,"process_queue",lambda *a,**kw:0)
    payload=data|{"usage":"Fiktive bevorrechtigte Veranstaltung","amount":"112,00",
                  "priority_authority":"Fiktive zuständige Stelle","priority_terms":"Dokumentierter Vorrang gegenüber wiederkehrender Nutzung.",
                  "priority_locator":"§ 2 Vorrang"}
    assert staff.post(url,data=payload).status_code==303
    plain=data|{"usage":"Normale Nutzung","amount":"110,00"}
    assert staff.post(url,data=plain).status_code==303
    selection={"room_key":"all","tariff_id":data["tariff_id"],"usage":payload["usage"],"am":"2035-09-11","persons":"2"}
    with SessionLocal.begin() as db:
        r=db.get(Resource,matrix[0]);r.waitlist=False
        q=rules.quote_rule_booking(db,r,selection)
        b=ResourceBooking(resource_id=r.id,ref="RB-FIKTIV-VORRANG",token="existing-vorrang",status="confirmed",
                          starts_at=q["start"],ends_at=q["end"],mode=q["mode"],name="Fiktiver Bestand",unit_ids="")
        db.add(b);db.flush();bid=b.id
    return staff,url,selection,bid


def request_review(c,slug,selection,email):
    home=c.get(f"/r/{slug}");raw=selection|{"csrf":csrf_of(home.text),"action":"preview"}
    page=c.post(f"/r/{slug}/book",data=raw)
    assert page.status_code==200 and "Vorrang prüfen lassen" in page.text and "§ 2 Vorrang" in page.text
    assert 'value="wait" type="submit"' not in page.text
    form=raw|revisions(page.text)|{"action":"priority","accept_wait":"1","name":"Fiktiv","title":"Fiktive Veranstaltung","email":email}
    assert c.post(f"/r/{slug}/book",data=form|{"accept_wait":"0"}).status_code==409
    result=c.post(f"/r/{slug}/book",data=form);assert result.status_code==303
    with SessionLocal() as db:
        w=db.scalar(select(ResourceWait).where(ResourceWait.email==email))
        assert w.status=="unconfirmed" and res_wait.is_priority(w)
        token,code,wid=w.token,w.confirm_code,w.id
    assert c.get(f"/r/w/{token}/confirm/{code}").status_code==303
    with SessionLocal() as db:
        w=db.get(ResourceWait,wid);assert w.status=="priority" and w.offer_until is None and w.booking_id is None
    return wid,token


def staff_preview(staff,path):
    p=staff.get(path);assert p.status_code==200
    raw={"csrf":csrf_of(p.text),"authority":"Fiktive zuständige Stelle","reference":"Fiktive Entscheidung","reason":"Belegter Fall"}
    checked=staff.post(path+"/pruefen",data=raw)
    return raw,checked


def test_priority_request_does_not_displace_and_explicit_offer_then_normal_request(matrix,monkeypatch):
    staff,url,selection,bid=configure(matrix,monkeypatch);rid,slug=matrix[:2]
    c=client();wid,token=request_review(c,slug,selection,"priority@example.org")
    page=c.get(f"/r/w/{token}");assert "keine Buchung" in page.text
    path=f"/resources/{rid}/waits/{wid}/vorrang";raw,checked=staff_preview(staff,path)
    assert checked.status_code==422 and "noch nicht angeboten" in checked.text
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);w=db.get(ResourceWait,wid)
        assert b.status=="confirmed" and len(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).all())==1
        assert not res_wait.holds(db,b.resource,None,b.starts_at,b.ends_at)
        b.status="cancelled";db.flush()
        assert res_wait.offer_next(db,b.resource,b.starts_at,b.ends_at)==0 and w.status=="priority"
    raw,checked=staff_preview(staff,path);assert checked.status_code==200 and "Geprüftes Angebot" in checked.text
    rev=re.search(r'name="revision" value="([a-f0-9]{64})"',checked.text)[1]
    form=raw|{"csrf":csrf_of(checked.text),"revision":rev,"confirm":"1"}
    assert staff.post(path+"/anbieten",data=form|{"confirm":"0"}).status_code==422
    assert staff.post(path+"/anbieten",data=form|{"reason":"Geändert"}).status_code==409
    assert staff.post(path+"/anbieten",data=form).status_code==303
    assert staff.post(path+"/anbieten",data=form).status_code==303
    with SessionLocal() as db:
        w=db.get(ResourceWait,wid)
        assert w.status=="offered" and w.offer_until and res_wait.rule_offer_quote(db,w,held=True)
        assert len(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).all())==1
        assert not res_wait.holds(db,w.resource,None,w.starts_at,w.ends_at,w.token)
    page=c.get(f"/r/w/{token}")
    raw=selection|{"csrf":csrf_of(page.text),"action":"preview","wait_token":token}
    checked=c.post(f"/r/{slug}/book",data=raw);assert checked.status_code==200
    form=raw|revisions(checked.text)|{"action":"book","accept_price":"1","terms":"1","name":"Fiktiv","title":"Fiktiv","email":"priority@example.org"}
    assert c.post(f"/r/{slug}/book",data=form).status_code==303
    with SessionLocal.begin() as db:
        w=db.get(ResourceWait,wid);b=db.get(ResourceBooking,w.booking_id)
        assert w.status=="booked" and b.status=="requested" and not b.payment_id and rules.public_rule_evidence_current(db,b)
        approved=priority.reviewed_for_view(db,b);assert approved["reference"]=="Fiktive Entscheidung" and approved["source_locator"]=="§ 2 Vorrang"
        assert "Fiktive Entscheidung" in staff.get(f"/resources/bookings/{b.id}").text
        assert "Fiktive Entscheidung" not in c.get(f"/r/b/{b.token}").text
        stored=json.loads(b.rule_inputs_json)
        stored.pop("priority_wait");b.rule_inputs_json=json.dumps(stored);db.flush()
        assert not rules.public_rule_evidence_current(db,b)


def test_priority_no_fake_source_and_source_change_blocks_offer(matrix,monkeypatch):
    staff,url,selection,bid=configure(matrix,monkeypatch);rid,slug=matrix[:2]
    c=client();home=c.get(f"/r/{slug}")
    raw=selection|{"csrf":csrf_of(home.text),"action":"priority","usage":"Normale Nutzung","accept_wait":"1","name":"Fiktiv","title":"Fiktiv","email":"fake@example.org"}
    assert c.post(f"/r/{slug}/book",data=raw).status_code!=303
    wid,token=request_review(c,slug,selection,"actual@example.org")
    path=f"/resources/{rid}/waits/{wid}/vorrang"
    raw,checked=staff_preview(staff,path);assert checked.status_code==422
    with SessionLocal.begin() as db:
        db.get(ResourceBooking,bid).status="cancelled"
    raw,checked=staff_preview(staff,path);assert checked.status_code==200
    rev=re.search(r'name="revision" value="([a-f0-9]{64})"',checked.text)[1]
    with SessionLocal.begin() as db:
        db.get(LawText,matrix[2]).body_md+="\nFiktive Änderung"
    assert staff.post(path+"/anbieten",data=raw|{"revision":rev,"confirm":"1"}).status_code==409
    with SessionLocal() as db:
        assert db.get(ResourceWait,wid).status=="priority"


def test_priority_close_documents_and_never_claims_payment(matrix,monkeypatch):
    staff,url,selection,bid=configure(matrix,monkeypatch);rid,slug=matrix[:2]
    c=client();wid,token=request_review(c,slug,selection,"closed@example.org")
    path=f"/resources/{rid}/waits/{wid}/vorrang";raw,checked=staff_preview(staff,path)
    assert staff.post(path+"/schliessen",data=raw|{"authority":"Falsch"}).status_code==409
    assert staff.post(path+"/schliessen",data=raw).status_code==303
    page=c.get(f"/r/w/{token}")
    assert "Vorrangprüfung beendet" in page.text and "Belegter Fall" not in page.text
    with SessionLocal() as db:
        w=db.get(ResourceWait,wid);b=db.get(ResourceBooking,bid)
        assert w.status=="priority_closed" and b.status=="confirmed" and w.booking_id is None
        assert priority.closure_current(w,res_wait.data_of(w)["_priority_closure"]["digest"])


def test_concurrent_priority_offers_only_one_hold(matrix,monkeypatch):
    staff,url,selection,bid=configure(matrix,monkeypatch);rid,slug=matrix[:2]
    first,token1=request_review(client(),slug,selection,"priority-first@example.org")
    second,token2=request_review(client(),slug,selection,"priority-second@example.org")
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);b.status="cancelled";db.flush()
        assert res_wait.offer_next(db,b.resource,b.starts_at,b.ends_at)==0
    clients=[login(*ADMIN),login(*ADMIN)]
    paths=[f"/resources/{rid}/waits/{wid}/vorrang" for wid in (first,second)]
    forms=[]
    for c,path in zip(clients,paths):
        raw,checked=staff_preview(c,path);assert checked.status_code==200
        rev=re.search(r'name="revision" value="([a-f0-9]{64})"',checked.text)[1]
        forms.append(raw|{"csrf":csrf_of(checked.text),"revision":rev,"confirm":"1"})
    barrier=Barrier(2)
    def send(i):
        barrier.wait(timeout=5)
        return clients[i].post(paths[i]+"/anbieten",data=forms[i]).status_code
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(send,(0,1)))
    assert sorted(results)==[303,409],results
    with SessionLocal() as db:
        waits=[db.get(ResourceWait,wid) for wid in (first,second)]
        assert sorted(w.status for w in waits)==["offered","priority"]
        assert sum(w.offer_until is not None for w in waits)==1
        assert len(db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==rid)).all())==1


def test_priority_guard_and_access(matrix,monkeypatch):
    from app.db import Notification
    staff,url,selection,bid=configure(matrix,monkeypatch);rid,slug=matrix[:2]
    c=client();wid,token=request_review(c,slug,selection,"guard-priority@example.org")
    path=f"/resources/{rid}/waits/{wid}/vorrang"
    assert c.get(path).status_code!=200
    with SessionLocal.begin() as db:
        b=db.get(ResourceBooking,bid);b.status="cancelled"
    raw,checked=staff_preview(staff,path);assert checked.status_code==200
    rev=re.search(r'name="revision" value="([a-f0-9]{64})"',checked.text)[1]
    assert staff.post(path+"/anbieten",data=raw|{"revision":rev,"confirm":"1"}).status_code==303
    with SessionLocal.begin() as db:
        w=db.get(ResourceWait,wid)
        mails=list(db.scalars(select(Notification).where(Notification.kind=="res_priority_offer",Notification.to_addr==w.email)))
        assert len(mails)==1 and notify._booking_delivery_allowed(db,mails[0])
        old=w.data_json;data=json.loads(old);data["_priority_decision"]["digest"]="bad";w.data_json=json.dumps(data);db.flush()
        assert not notify._booking_delivery_allowed(db,mails[0])
        assert res_wait.rule_offer_quote(db,w,held=True) is None
