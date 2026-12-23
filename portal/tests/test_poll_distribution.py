"""Public mailing targets are never ballots; old shared invites can be retired safely."""
import json,re,sqlite3
from datetime import timedelta
from sqlalchemy import create_engine, select
from app import db as schema, notify, polls
from app.db import Poll, PollDistribution, PollParticipant, Notification, PollOption, PollSuggestion, User, SessionLocal, utcnow
from app.security import new_link_token, hash_password
from conftest import client, csrf_of, login, settings
from test_poll_receipt import appointment, TOKEN
from test_public_overwrite import vote

ADMIN=("admin@example.org","admin-passwort-123")
LIST="list@example.org"

def manager(pid):
    c=login(*ADMIN)
    url=f"/polls/{pid}?tab=share"
    return c,url

def add(c,pid,url,emails,mode):
    page=c.get(url)
    assert page.status_code==200
    return c.post(f"/polls/{pid}/invite",data={"csrf":csrf_of(page.text),"emails":emails,"invite_mode":mode})

def queue(pid,kind="poll_distribution_invite"):
    with SessionLocal() as db:
        return [(n.id,n.to_addr,n.body,n.status) for n in db.scalars(select(Notification).where(Notification.kind==kind))
                if n.to_addr==LIST or (n.guard_json and json.loads(n.guard_json).get("poll_id")==pid)]

def test_select_distribution_on_existing_poll_and_separate_answers(appointment):
    pid,opt=appointment;public="/t/"+TOKEN
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    c,url=manager(pid);page=c.get(url)
    assert 'name="invite_mode"' in page.text and "Verteiler / öffentlicher Teilnahmelink" in page.text
    assert add(c,pid,url,LIST,"distribution").status_code==303
    with SessionLocal() as db:
        poll=db.get(Poll,pid);assert len(poll.distributions)==1 and not poll.participants
        d=poll.distributions[0];assert d.email==LIST and d.invited_at
        n=db.scalar(select(Notification).where(Notification.kind=="poll_distribution_invite",Notification.to_addr==LIST).order_by(Notification.id.desc()))
        assert "/t/"+TOKEN in n.body and "/t/p/" not in n.body and notify._poll_distribution_delivery_allowed(db,n)
        did=d.id
    before=len(queue(pid))
    assert add(c,pid,url,LIST.upper(),"distribution").status_code==303
    assert len(queue(pid))==before
    # Personal mode cannot silently recreate a shared bearer for a known distribution target.
    assert add(c,pid,url,LIST,"personal").status_code==303
    with SessionLocal() as db:assert not db.get(Poll,pid).participants
    assert vote(client(),public,opt,"First","yes","first@example.org").status_code==303
    assert vote(client(),public,opt,"Second","no","second@example.org").status_code==303
    with SessionLocal() as db:
        poll=db.get(Poll,pid);assert len(poll.participants)==2 and len(poll.distributions)==1
        assert {p.name:p.answers[str(opt)] for p in poll.participants}=={"First":"yes","Second":"no"}
        assert polls.tally(poll)[opt]["yes"]==polls.tally(poll)[opt]["no"]==1
    # Entire-list reminders never happen as a side effect of the individual reminder.
    assert c.post(f"/polls/{pid}/remind",data={"csrf":csrf_of(c.get(url).text)}).status_code==303
    assert len(queue(pid))==before
    assert c.post(f"/polls/{pid}/distributions/{did}/resend",data={"csrf":csrf_of(c.get(url).text)}).status_code==303
    assert len(queue(pid))==before+1
    assert c.post(f"/polls/{pid}/distributions/{did}/delete",data={"csrf":csrf_of(c.get(url).text)}).status_code==303
    with SessionLocal() as db:
        assert not db.get(Poll,pid).distributions and len(db.get(Poll,pid).participants)==2
        n=db.scalar(select(Notification).where(Notification.kind=="poll_distribution_invite").order_by(Notification.id.desc()))
        assert not notify._poll_distribution_delivery_allowed(db,n)

def test_convert_shared_personal_link_retains_answer_and_replaces_invitation(appointment):
    pid,opt=appointment;settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    c,url=manager(pid);assert add(c,pid,url,LIST,"personal").status_code==303
    with SessionLocal() as db:
        poll=db.get(Poll,pid);p=poll.participants[0];old="/t/p/"+p.edit_token;person_id=p.id
        assert not poll.distributions and p.invited_at
    guest=client();page=guest.get(old)
    assert guest.post(old,data={"csrf":csrf_of(page.text),"name":"Recorded last respondent","email":"recorded@example.org","o_"+str(opt):"yes","comment":"Existing answer"}).status_code==303
    page=c.get(url);assert "Als Verteiler umstellen" in page.text
    r=c.post(f"/polls/{pid}/participants/{person_id}/to-distribution",data={"csrf":csrf_of(page.text),"email":LIST})
    assert r.status_code==303
    with SessionLocal() as db:
        poll=db.get(Poll,pid);p=db.get(PollParticipant,person_id)
        assert len(poll.participants)==1 and len(poll.distributions)==1 and poll.distributions[0].email==LIST
        assert p.retired_at and p.edit_token not in old
        assert p.name=="Recorded last respondent" and p.email=="recorded@example.org" and p.answers[str(opt)]=="yes" and p.comment=="Existing answer"
        assert not polls.participant_emails(poll,False)
        bad=db.scalar(select(Notification).where(Notification.kind=="poll_invite",Notification.body.contains(old)).order_by(Notification.id.desc()))
        assert bad.status=="failed"
        new=db.scalar(select(Notification).where(Notification.kind=="poll_distribution_invite",Notification.to_addr==LIST).order_by(Notification.id.desc()))
        assert new and "/t/"+TOKEN in new.body and "/t/p/" not in new.body
    assert guest.get(old).status_code==404
    assert guest.post(old,data={"csrf":csrf_of(page.text),"name":"Someone else","o_"+str(opt):"no"}).status_code in (400,404)
    assert vote(client(),"/t/"+TOKEN,opt,"Fresh respondent","no","fresh@example.org").status_code==303
    with SessionLocal() as db:
        poll=db.get(Poll,pid);assert len(poll.participants)==2 and polls.tally(poll)[opt]["yes"]==1 and polls.tally(poll)[opt]["no"]==1

def test_conversion_requires_edit_rights_and_public_link(appointment):
    pid,opt=appointment;settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    c,url=manager(pid);assert add(c,pid,url,LIST,"personal").status_code==303
    with SessionLocal.begin() as db:
        poll=db.get(Poll,pid);p=poll.participants[0];person_id=p.id;original=p.edit_token;poll.public_token=None
    page=c.get(url);assert 'id="poll-invite-distribution" value="distribution" disabled' in page.text
    assert c.post(f"/polls/{pid}/participants/{person_id}/to-distribution",data={"csrf":csrf_of(page.text),"email":LIST}).status_code==303
    assert add(c,pid,url,"another@example.org","distribution").status_code==303
    with SessionLocal() as db:
        assert not db.get(Poll,pid).distributions and db.get(PollParticipant,person_id).edit_token==original and not db.get(PollParticipant,person_id).retired_at
    # A guest cannot perform administrative conversion.
    guest=client();personal="/t/p/"+original;page=guest.get(personal)
    assert guest.post(f"/polls/{pid}/participants/{person_id}/to-distribution",data={"csrf":csrf_of(page.text),"email":LIST}).status_code in (303,401,403,404)

def test_draft_distribution_waits_until_published_and_stale_delivery_rejected(appointment):
    pid,opt=appointment
    settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    with SessionLocal.begin() as db:
        poll=db.get(Poll,pid);poll.published_at=None;poll.closed=True;poll.public_token=None
    c,url=manager(pid);before=len(queue(pid))
    assert add(c,pid,url,LIST,"distribution").status_code==303
    assert len(queue(pid))==before
    with SessionLocal() as db:
        poll=db.get(Poll,pid);assert len(poll.distributions)==1 and not poll.participants and not poll.distributions[0].invited_at
    assert c.post(f"/polls/{pid}/state",data={"csrf":csrf_of(c.get(url).text),"action":"publish"}).status_code==303
    with SessionLocal.begin() as db:
        poll=db.get(Poll,pid);assert poll.public_token and poll.distributions[0].invited_at
        n=db.scalar(select(Notification).where(Notification.kind=="poll_distribution_invite",Notification.to_addr==LIST).order_by(Notification.id.desc()))
        assert notify._poll_distribution_delivery_allowed(db,n)
        poll.public_token=new_link_token();db.flush()
        assert not notify._poll_distribution_delivery_allowed(db,n)

def test_additive_schema_preserves_old_answers_and_creates_distribution_table(appointment,tmp_path,monkeypatch):
    pid,opt=appointment
    c=client();assert vote(c,"/t/"+TOKEN,opt,"Legacy","yes","legacy@example.org").status_code==303
    target=tmp_path/"old.db"
    with sqlite3.connect(schema.engine.url.database) as src,sqlite3.connect(target) as dst:
        src.backup(dst)
        dst.execute("DROP TABLE poll_distributions")
        dst.execute("ALTER TABLE poll_participants DROP COLUMN retired_at")
        original=dst.execute("SELECT id,edit_token,answers_json,email FROM poll_participants WHERE poll_id=?",(pid,)).fetchall()
    en=create_engine(f"sqlite:///{target}");monkeypatch.setattr(schema,"engine",en)
    try:
        schema.Base.metadata.create_all(en);schema._migrate()
        schema.Base.metadata.create_all(en);schema._migrate()
        with sqlite3.connect(target) as out:
            assert out.execute("SELECT id,edit_token,answers_json,email FROM poll_participants WHERE poll_id=?",(pid,)).fetchall()==original
            assert out.execute("SELECT retired_at FROM poll_participants WHERE poll_id=?",(pid,)).fetchall()==[(None,)]
            assert out.execute("SELECT count(*) FROM poll_distributions").fetchone()==(0,)
            assert out.execute("PRAGMA integrity_check").fetchall()==[("ok",)]
            assert not out.execute("PRAGMA foreign_key_check").fetchall()
    finally:en.dispose()

def test_distribution_address_never_gets_personal_capability_from_public_ballot(appointment):
    pid,opt=appointment;settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    c,url=manager(pid);assert add(c,pid,url,LIST,"distribution").status_code==303
    v=vote(client(),"/t/"+TOKEN,opt,"List subscriber","yes",LIST)
    assert v.status_code==303
    with SessionLocal.begin() as db:
        poll=db.get(Poll,pid);p=poll.participants[0];cfg=schema.get_settings(db)
        assert not polls._mail(db,poll,p,"poll_suggestion_participant",None,cfg,{"termin":"Fiktiv"})
        assert not polls._mail(db,poll,p,"poll_final",None,cfg,{"termin":"Fiktiv"})
        assert not polls.participant_emails(poll,False)

def test_distribution_targets_are_not_accessible_to_other_poll_or_unshared_user(appointment):
    pid,opt=appointment;settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    c,url=manager(pid);assert add(c,pid,url,LIST,"distribution").status_code==303
    email="distribution-outsider@example.org"
    with SessionLocal.begin() as db:
        d=db.get(Poll,pid).distributions[0];did=d.id
        outsider=User(email=email,name="Other",permissions="polls",password_hash=hash_password("test-password"),must_change_password=False)
        db.add(outsider);db.flush();uid=outsider.id
        foreign=Poll(owner_id=uid,title="Foreign poll",published_at=utcnow(),public_token=new_link_token());db.add(foreign);db.flush();fid=foreign.id
    try:
        o=login(email,"test-password");page=o.get(f"/polls/{fid}?tab=share")
        for path in (f"/polls/{pid}/distributions/{did}/resend",f"/polls/{pid}/distributions/{did}/delete",
                     f"/polls/{fid}/distributions/{did}/resend",f"/polls/{fid}/distributions/{did}/delete"):
            assert o.post(path,data={"csrf":csrf_of(page.text)}).status_code in (403,404)
        with SessionLocal() as db:assert db.get(PollDistribution,did) is not None
    finally:
        with SessionLocal.begin() as db:
            db.delete(db.get(Poll,fid));db.flush();db.delete(db.get(User,uid))

def test_personal_invitation_still_allows_explicit_edit_and_no_public_link_when_disabled(appointment):
    pid,opt=appointment;settings(smtp_host="smtp.example.org",mail_from="portal@example.org")
    c,url=manager(pid);assert add(c,pid,url,"person@example.org","personal").status_code==303
    with SessionLocal.begin() as db:
        poll=db.get(Poll,pid);p=poll.participants[0];personal="/t/p/"+p.edit_token;poll.public_token=None
    guest=client();page=guest.get(personal)
    assert page.status_code==200 and "/t/None" not in page.text
    for ans in ("yes","no"):
        page=guest.get(personal)
        assert guest.post(personal,data={"csrf":csrf_of(page.text),"name":"Person","email":"person@example.org","o_"+str(opt):ans}).status_code==303
    with SessionLocal() as db:
        rows=db.get(Poll,pid).participants
        assert len(rows)==1 and rows[0].answers[str(opt)]=="no"
