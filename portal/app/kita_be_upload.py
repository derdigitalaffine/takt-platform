"""Scoped, write-only public document intake; no existing records are disclosed."""
import hashlib,io,secrets,uuid,zipfile
from datetime import timedelta
from fastapi import HTTPException
from sqlalchemy import select,func,update
from .db import utcnow
from .kita_be_models import KitaUploadRequest,KitaIncoming,KitaRecord
from . import kita_be_journal as journal,kita_be_tasks as kt,dms

MAX_FILE=20*1024*1024
MAX_TOTAL=40*1024*1024
MAX_COUNT=5
DOCX="application/vnd.openxmlformats-officedocument.wordprocessingml.document"

def validate(name,content):
    name=str(name or "").replace("\\","/").rsplit("/",1)[-1][:255]
    if not name or any(ord(c)<32 for c in name) or not content or len(content)>MAX_FILE:
        raise ValueError("Datei fehlt, Name ungültig oder größer als 20 MB.")
    if name.lower().endswith(".pdf") and content.startswith(b"%PDF-"):
        return name,"application/pdf"
    if name.lower().endswith(".docx"):
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as z:
                entries=z.infolist()
                names={x.filename for x in entries}
                if len(entries)>2000 or sum(x.file_size for x in entries)>100*1024*1024 or any(x.flag_bits&1 for x in entries):
                    raise ValueError()
                if not {"[Content_Types].xml","word/document.xml","_rels/.rels"}<=names or any("vbaproject" in n.lower() or n.lower().startswith("word/embeddings/") for n in names):
                    raise ValueError()
                if any(n.startswith(("/", "\\")) or ".." in n.replace("\\","/").split("/") for n in names):
                    raise ValueError()
                return name,DOCX
        except (ValueError,zipfile.BadZipFile,RuntimeError):
            pass
    raise ValueError("Nur gültige PDF- oder makrofreie DOCX-Dateien ohne eingebettete Objekte sind zulässig.")

def issue(db,user,kid,collection,key,recipient,days=14):
    if not kt.visible(db,user) or not user.can("kita_be_edit") or not dms.enabled(db):
        raise HTTPException(403,"Keine Uploadfreigabe möglich.")
    if collection not in ("testate","auflagen") or not db.get(KitaRecord,("kitas",kid)):
        raise HTTPException(404)
    raw=secrets.token_urlsafe(32)
    row=KitaUploadRequest(id=uuid.uuid4().hex,token_hash=hashlib.sha256(raw.encode()).hexdigest(),kita_id=kid,collection=collection,item_key=key,recipient=recipient,created_by=user.id,expires_at=utcnow()+timedelta(days=max(1,min(30,int(days)))))
    db.add(row)
    journal.record(db,user,"upload_link",collection,key,kid,"Uploadfreigabe bis "+row.expires_at.strftime("%d.%m.%Y %H:%M")+" UTC")
    return row,raw

def resolve(db,token,lock=False):
    if not kt.enabled(db) or not dms.enabled(db) or len(token)>100:
        raise HTTPException(404,"Uploadfreigabe nicht verfügbar.")
    digest=hashlib.sha256(token.encode()).hexdigest()
    if lock:db.execute(update(KitaUploadRequest).where(KitaUploadRequest.token_hash==digest).values(token_hash=KitaUploadRequest.token_hash))
    row=db.scalar(select(KitaUploadRequest).where(KitaUploadRequest.token_hash==digest))
    if not row or row.revoked_at or row.expires_at<=utcnow() or not db.get(KitaRecord,("kitas",row.kita_id)) or (row.collection=="auflagen" and not db.get(KitaRecord,(row.collection,row.item_key))):
        raise HTTPException(404,"Uploadfreigabe nicht verfügbar oder abgelaufen.")
    return row

def receive(db,link,name,content):
    name,mime=validate(name,content)
    count,total=db.execute(select(func.count(KitaIncoming.id),func.coalesce(func.sum(KitaIncoming.size),0)).where(KitaIncoming.request_id==link.id)).one()
    if count>=MAX_COUNT or total+len(content)>MAX_TOTAL:
        raise ValueError("Uploadlimit erreicht. Bitte wenden Sie sich an die zuständige Stelle.")
    digest=hashlib.sha256(content).hexdigest()
    if db.scalar(select(KitaIncoming.id).where(KitaIncoming.request_id==link.id,KitaIncoming.sha256==digest)):
        raise ValueError("Diese Datei wurde bereits eingereicht.")
    row=KitaIncoming(id=uuid.uuid4().hex,request_id=link.id,name=name,media_type=mime,size=len(content),sha256=digest,content=content)
    db.add(row)
    journal.record(db,None,"upload_received",link.collection,link.item_key,link.kita_id,name+" · Prüfung ausstehend")
    return row
