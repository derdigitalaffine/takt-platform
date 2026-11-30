from types import SimpleNamespace
import smtplib
import pytest
from app import kita_be_mail as km, profiles

def test_mail_validation_and_profile_reply():
    user=SimpleNamespace(email="account@example.org",profile_data_enc=profiles.store({"contact_email":"work@example.org"}))
    assert km.reply_choices(user)==[("account@example.org","Konto-E-Mail"),("work@example.org","Zusätzliche Kontakt-E-Mail")]
    raw={"recipient":"a@example.org; b@example.org","subject":"Test","body":"Guten Tag\nTest","reply_to":"work@example.org"}
    assert km.clean(raw,user)==("a@example.org, b@example.org","Test","Guten Tag\nTest","work@example.org")
    with pytest.raises(ValueError):
        km.clean({**raw,"reply_to":"unrelated@example.org"},user)
    with pytest.raises(ValueError):
        km.clean({**raw,"subject":"Test\r\nBcc: attacker@example.org"},user)
    with pytest.raises(ValueError):
        km.clean({**raw,"recipient":"a@example.org\nBcc: attacker@example.org"},user)

def test_smtp_outcomes_no_retry(monkeypatch):
    cfg={"smtp_host":"example.org","mail_from":"portal@example.org","mail_from_name":"TAKT"}
    calls=[]
    class Server:
        outcome={}
        def send_message(self,msg):
            calls.append(msg)
            if isinstance(self.outcome,Exception): raise self.outcome
            return self.outcome
        def quit(self): pass
    server=Server()
    monkeypatch.setattr(km.notify,"_smtp_connect",lambda cfg:server)
    monkeypatch.setattr(km.notify,"_save_to_sent",lambda *a:None)
    assert km.send(cfg,"a@example.org","Test","Nachricht","me@example.org")=="sent"
    assert calls[-1]["Reply-To"]=="me@example.org"
    server.outcome={"b@example.org":(550,b"refused")}
    assert km.send(cfg,"a@example.org, b@example.org","Test","Nachricht",None)=="partial"
    server.outcome=smtplib.SMTPServerDisconnected("lost")
    assert km.send(cfg,"a@example.org","Test","Nachricht",None)=="unknown"
    assert len(calls)==3


def test_explicit_send_route_and_duplicate_protection(db,monkeypatch):
    from app.db import Organization,get_settings
    from app.kita_be_models import KitaRecord,KitaOrgLink,KitaMailAttempt
    from sqlalchemy import select
    from conftest import login,settings,csrf_of
    import json,re
    old=get_settings(db)
    settings(module_kita_be="1",smtp_host="example.org",mail_from="portal@example.org")
    node=Organization(name="Kita Mail Regression",kind="kita",active=True)
    db.add(node);db.flush()
    facility=KitaRecord(collection="kitas",key="mail-regression",payload=json.dumps({"name":node.name}))
    db.add(facility);db.flush()
    link=KitaOrgLink(kita_key=facility.key,org_id=node.id)
    db.add(link);db.commit()
    key="mail-regression__bauaufsicht"
    root="/kita-betriebserlaubnisse/mail/testate/"+key
    calls=[]
    def fake_send(*args):
        calls.append(args)
        return "sent"
    monkeypatch.setattr(km,"send",fake_send)
    try:
        client=login("admin@example.org","admin-passwort-123")
        page=client.get(root)
        assert page.status_code==200 and "Direkt aus TAKT senden" in page.text
        token=re.search(r'name="mail_token" value="([a-f0-9]{32})"',page.text).group(1)
        values={"csrf":csrf_of(page.text),"version":"0","mail_token":token,"recipient":"amt@example.org","subject":"Anforderung","body":"Bitte um Nachweis.","reply_to":"admin@example.org","mark":"1"}
        # Opening/preparing or posting an unconfirmed external draft is not sending.
        unconfirmed=client.post(root,data=values)
        assert "tatsächlich extern versendet" in unconfirmed.text
        assert not calls
        response=client.post(root+"/send",data=values,follow_redirects=False)
        assert response.status_code in (302,303)
        assert len(calls)==1 and calls[0][-1]=="admin@example.org"
        db.expire_all()
        record=db.get(KitaRecord,("testate",key))
        assert json.loads(record.payload)["status"]=="Angefragt"
        assert db.get(KitaMailAttempt,token).status=="sent"
        duplicate=client.post(root+"/send",data={**values,"version":str(record.version)},follow_redirects=False)
        assert duplicate.status_code==200 and len(calls)==1
    finally:
        db.rollback()
        for attempt in db.scalars(select(KitaMailAttempt).where(KitaMailAttempt.item_key==key)):
            db.delete(attempt)
        record=db.get(KitaRecord,("testate",key))
        if record: db.delete(record)
        db.delete(link);db.flush();db.delete(facility);db.flush();db.delete(node);db.commit()
        settings(module_kita_be=old.get("module_kita_be","0"),smtp_host=old.get("smtp_host",""),mail_from=old.get("mail_from",""))
