"""Public URL must never silently select another participant in a shared browser."""
import re
from sqlalchemy import select
from app.db import Poll,PollParticipant,SessionLocal
from conftest import client,csrf_of,login
from test_poll_receipt import appointment,TOKEN

def ballot_action(response):
    return re.search(r'<form method="post" action="([^"]+)" class="card mb-5">',response.text).group(1)

def vote(c, url, opt, name, answer, email):
    response=c.get(url)
    assert response.status_code==200
    action=ballot_action(response)
    return c.post(action,data={"csrf":csrf_of(response.text),"name":name,"email":email,"o_"+str(opt):answer})

def test_shared_guest_browser_does_not_transfer_public_form_ownership(appointment):
    pid,opt=appointment;public="/t/"+TOKEN
    c=client()
    first=vote(c,public,opt,"First guest","yes","first@example.org")
    second=vote(c,public,opt,"Second guest","no","second@example.org")
    assert first.status_code==303 and second.status_code==303
    with SessionLocal() as db:
        people=list(db.scalars(select(PollParticipant).where(PollParticipant.poll_id==pid)))
        assert len(people)==2,[(p.name,p.answers) for p in people]
        assert {p.name:p.answers[str(opt)] for p in people}=={"First guest":"yes","Second guest":"no"}
    assert first.headers["location"]!=second.headers["location"]

def test_independent_browsers_do_not_overwrite(appointment):
    pid,opt=appointment;public="/t/"+TOKEN
    a,b=client(),client()
    assert vote(a,public,opt,"First guest","yes","first@example.org").status_code==303
    assert vote(b,public,opt,"Second guest","no","second@example.org").status_code==303
    with SessionLocal() as db:
        rows=list(db.scalars(select(PollParticipant).where(PollParticipant.poll_id==pid)))
        assert len(rows)==2 and len({p.edit_token for p in rows})==2

def test_guest_receipt_is_explicit_and_personal_link_still_edits(appointment):
    pid,opt=appointment;public="/t/"+TOKEN
    c=client()
    first=vote(c,public,opt,"First guest","yes","first@example.org")
    private=first.headers["location"]
    page=c.get(public)
    assert page.status_code==200 and ballot_action(page)==public
    assert 'href="'+private+'"' in page.text and "Eigene Teilnahme öffnen" in page.text
    assert "Deine Teilnahme wurde gespeichert" not in page.text
    assert 'value="First guest"' not in page.text
    assert page.headers["cache-control"]=="private, no-store"
    personal=c.get(private)
    assert personal.status_code==200 and "Neue Teilnahme beginnen" in personal.text
    assert ballot_action(personal)==private
    bad=c.post(private,data={"csrf":csrf_of(personal.text),"name":"Second guest","email":"second@example.org","o_"+str(opt):"no"})
    assert bad.status_code==409
    with SessionLocal() as db:
        row=db.scalar(select(PollParticipant).where(PollParticipant.poll_id==pid))
        assert row.name=="First guest" and row.answers[str(opt)]=="yes"
    form={"csrf":csrf_of(personal.text),"name":"First guest","email":"first@example.org","o_"+str(opt):"no"}
    assert c.post(private,data=form).status_code==303
    assert c.post(private,data=form|{"name":"Corrected guest","correct_identity":"1"}).status_code==303
    with SessionLocal() as db:
        rows=db.scalars(select(PollParticipant).where(PollParticipant.poll_id==pid)).all()
        assert len(rows)==1 and rows[0].name=="Corrected guest" and rows[0].answers[str(opt)]=="no"

def test_signed_in_member_does_not_inherit_guest_receipt(appointment):
    pid,opt=appointment;public="/t/"+TOKEN
    c=client()
    old=vote(c,public,opt,"Guest","yes","guest@example.org")
    page=c.get("/login")
    assert c.post("/login",data={"csrf":csrf_of(page.text),"email":"admin@example.org","password":"admin-passwort-123","next":"/"}).status_code==303
    page=c.get(public)
    assert page.status_code==200 and ballot_action(page)==public
    assert old.headers["location"] not in page.text
    assert c.post(public,data={"csrf":csrf_of(page.text),"name":"Member","email":"admin@example.org","o_"+str(opt):"no"}).status_code==303
    with SessionLocal() as db:
        rows=db.scalars(select(PollParticipant).where(PollParticipant.poll_id==pid)).all()
        assert len(rows)==2
        assert [(p.name,p.user_id is None,p.answers[str(opt)]) for p in rows]==[("Guest",True,"yes"),("Member",False,"no")]

def test_reopening_as_explicit_guest_while_member_is_signed_in(appointment):
    pid,opt=appointment;public="/t/"+TOKEN
    c=login("admin@example.org","admin-passwort-123")
    first=vote(c,public,opt,"Account holder","yes","admin@example.org")
    page=c.get(public)
    assert page.status_code==200 and 'href="'+first.headers["location"]+'"' in page.text
    assert 'href="'+public+'?gast=1"' in page.text
    assert not re.search(r'<form method="post" action="[^"]+" class="card mb-5">',page.text)
    guest=c.get(public+"?gast=1")
    assert ballot_action(guest)==public and 'name="as_guest" value="1"' in guest.text
    res=c.post(public,data={"csrf":csrf_of(guest.text),"as_guest":"1","name":"Other person","email":"guest@example.org","o_"+str(opt):"no"})
    assert res.status_code==303 and res.headers["location"]!=first.headers["location"]
    with SessionLocal() as db:
        rows=db.scalars(select(PollParticipant).where(PollParticipant.poll_id==pid)).all()
        assert len(rows)==2 and [(p.name,p.user_id is None,p.answers[str(opt)]) for p in rows]==[("Account holder",False,"yes"),("Other person",True,"no")]
    # The guest cookie cannot replace the logged-in account's explicit receipt.
    page=c.get(public)
    assert first.headers["location"] in page.text and res.headers["location"] not in page.text
    # A signed-out visitor cannot recover the former account's receipt; their guest receipt is independent.
    assert c.post("/logout",data={"csrf":csrf_of(page.text)}).status_code==303
    page=c.get(public)
    assert ballot_action(page)==public and res.headers["location"] in page.text
    assert first.headers["location"] not in page.text

def test_registered_receipt_is_not_exposed_after_account_change(appointment):
    from app.db import User
    from app.security import hash_password
    pid,opt=appointment;public="/t/"+TOKEN
    email="new-account-poll@example.org"
    with SessionLocal.begin() as db:
        db.add(User(email=email,name="Account B",password_hash=hash_password("test-password-b"),must_change_password=False,permissions="polls"))
    try:
        c=login("admin@example.org","admin-passwort-123")
        first=vote(c,public,opt,"Account A","yes","admin@example.org")
        page=c.get(first.headers["location"])
        assert c.post("/logout",data={"csrf":csrf_of(page.text)}).status_code==303
        page=c.get(public)
        assert ballot_action(page)==public and first.headers["location"] not in page.text
        page=c.get("/login")
        assert c.post("/login",data={"csrf":csrf_of(page.text),"email":email,"password":"test-password-b","next":"/"}).status_code==303
        page=c.get(public)
        assert ballot_action(page)==public and first.headers["location"] not in page.text
        second=c.post(public,data={"csrf":csrf_of(page.text),"name":"Account B","email":email,"o_"+str(opt):"no"})
        assert second.status_code==303 and second.headers["location"]!=first.headers["location"]
        with SessionLocal() as db:
            rows=db.scalars(select(PollParticipant).where(PollParticipant.poll_id==pid)).all()
            assert len(rows)==2 and rows[0].user_id!=rows[1].user_id
            assert {p.name:p.answers[str(opt)] for p in rows}=={"Account A":"yes","Account B":"no"}
    finally:
        with SessionLocal.begin() as db:
            poll=db.get(Poll,pid);db.delete(poll);db.flush()
            db.delete(db.scalar(select(User).where(User.email==email)))

def test_suggestions_do_not_inherit_previous_guest_vote(appointment):
    from datetime import timedelta
    from app.db import PollSuggestion,utcnow
    pid,opt=appointment;public="/t/"+TOKEN
    with SessionLocal.begin() as db:
        poll=db.get(Poll,pid);poll.allow_suggestions=True;poll.approve_suggestions=True
    c=client()
    first=vote(c,public,opt,"Guest A","yes","a@example.org")
    page=c.get(public)
    assert 'action="'+public+'/suggest"' in page.text
    result=c.post(public+"/suggest",data={"csrf":csrf_of(page.text),"date":(utcnow()+timedelta(days=10)).date().isoformat(),
        "start":"11:00","end":"12:00","note":"New guest proposal","name":"Guest B","email":"b@example.org"})
    assert result.status_code==303 and result.headers["location"].split("#")[0]!=first.headers["location"]
    with SessionLocal() as db:
        rows=db.scalars(select(PollParticipant).where(PollParticipant.poll_id==pid)).all()
        assert len(rows)==2 and rows[0].answers[str(opt)]=="yes" and not rows[1].answered_at
        proposal=db.scalar(select(PollSuggestion).where(PollSuggestion.poll_id==pid))
        assert proposal.participant_id==rows[1].id
