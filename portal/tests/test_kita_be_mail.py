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
