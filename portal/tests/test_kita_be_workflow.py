from datetime import date
from types import SimpleNamespace
import io,zipfile
import pytest
from app import kita_be_workflow as wf,kita_be_upload as ku,kita_be_tasks as kt

def test_safe_returns_and_year_identity():
    assert wf.safe_back("/kita-betriebserlaubnisse?tab=aufgaben&assignee=mine")
    assert wf.safe_back("/kita-betriebserlaubnisse?kita=a#testat-brandschutz")
    assert not wf.safe_back("//evil.example/kita-betriebserlaubnisse")
    assert not wf.safe_back("/kita-betriebserlaubnisse/upload/token")
    assert not wf.safe_back("/kita-betriebserlaubnisse?tab=invalid")
    assert wf.facility_href("a","testate","a__brandschutz").endswith("#testat-brandschutz")
    task=SimpleNamespace(source_key=kt.source_key("anpassung","a",date(2027,5,31)))
    assert kt.annual_matches(task,"a",2027) and not kt.annual_matches(task,"a",2026)

def test_upload_allowlist():
    assert ku.validate("test.pdf",b"%PDF-1.4\nexample")[1]=="application/pdf"
    with pytest.raises(ValueError):ku.validate("test.pdf",b"<html>")
    with pytest.raises(ValueError):ku.validate("test.exe",b"%PDF-1.4")
    buf=io.BytesIO()
    with zipfile.ZipFile(buf,"w") as z:
        for path in ("[Content_Types].xml","word/document.xml","_rels/.rels"):z.writestr(path,"<xml/>")
    assert ku.validate("test.docx",buf.getvalue())[1]==ku.DOCX
    with zipfile.ZipFile(buf,"a") as z:z.writestr("word/vbaProject.bin",b"unsafe")
    with pytest.raises(ValueError):ku.validate("test.docx",buf.getvalue())

def test_upload_is_write_only_until_review(tmp_path,monkeypatch):
    from app.db import Base,User,Setting,DmsRecord
    from app.kita_be_models import KitaRecord,KitaIncoming,KitaJournal
    from sqlalchemy import create_engine,select
    from sqlalchemy.orm import Session
    from fastapi import HTTPException
    engine=create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        user=User(name="Editor",email="editor@example.org",password_hash="x",permissions="kita_be_edit",active=True)
        db.add_all([user,Setting(key="module_kita_be",value="1"),Setting(key="module_dms",value="1"),KitaRecord(collection="kitas",key="a",payload='{"name":"Kita A"}')])
        db.flush()
        link,token=ku.issue(db,user,"a","testate","a__brandschutz","amt@example.org")
        db.flush()
        assert token!=link.token_hash and ku.resolve(db,token).id==link.id
        incoming=ku.receive(db,link,"test.pdf",b"%PDF-1.4\nexample")
        db.flush()
        assert incoming.status=="pending" and db.get(KitaRecord,("testate","a__brandschutz")) is None
        assert not db.scalars(select(DmsRecord)).all()
        assert [x.action for x in db.scalars(select(KitaJournal).order_by(KitaJournal.id))]==["upload_link","upload_received"]
        with pytest.raises(ValueError):ku.receive(db,link,"duplicate.pdf",b"%PDF-1.4\nexample")
        from app.db import utcnow
        link.revoked_at=utcnow();db.flush()
        with pytest.raises(HTTPException):ku.resolve(db,token)
    engine.dispose()
