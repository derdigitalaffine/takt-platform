"""Specialist event log. Never log access tokens, mail bodies or document bytes."""
import json
import re
from sqlalchemy import select
from .kita_be_models import KitaJournal,KitaAudit,KitaRecord
from .db import User
from . import kita_be as be

LABELS={"save":"Fachdaten gespeichert","delete":"Facheintrag gelöscht","download":"Nachweis heruntergeladen","mail_sent":"E-Mail vom SMTP-Server angenommen","mail_failed":"E-Mail nicht angenommen","mail_unknown":"Versandstatus unklar","mail_partial":"E-Mail teilweise angenommen","mail_extern_vermerkt":"Externer Versand bestätigt","mail_versand_vermerkt":"Anforderung fachlich vermerkt","mail_vermerk":"E-Mail vorbereitet (Altbestand)","mail_draft":"E-Mail-Entwurf geöffnet","mail_copied":"E-Mail-Text kopiert","mail_client_opened":"Lokaler Mailclient aufgerufen","mail_send_started":"Versand ausgelöst","upload_link":"Uploadfreigabe erstellt","upload_revoke":"Uploadfreigabe widerrufen","upload_received":"Datei extern eingereicht","upload_accepted":"Nachweis geprüft und übernommen","upload_rejected":"Nachweis abgelehnt","dms_migration":"DMS-Bestandsübernahme","import":"Bestand importiert","task_activity":"TAKT-Aufgabe geändert","task_create":"Aufgabe zugewiesen","task_status":"Aufgabenstatus geändert","task_assign":"Aufgabe neu zugewiesen","dms_sort":"Nachweis einsortiert","document_added":"Nachweis abgelegt"}

def record(db,user,action,collection="",key="",kid="",detail=""):
    if not kid:
        if collection in ("kitas","anpassung"): kid=key
        elif collection=="testate": kid=key.rsplit("__",1)[0]
        elif collection in ("auflagen","schulungen"):
            row=db.get(KitaRecord,(collection,key))
            if row:
                kid=json.loads(row.payload).get("kita","")
    db.add(KitaJournal(actor_id=user.id if user else None,actor_name=user.name if user else "Extern / System",kita_id=str(kid or "")[:100],collection=collection[:24],item_key=key[:100],action=action[:40],detail=re.sub(r"/kita-betriebserlaubnisse/upload/[A-Za-z0-9_-]+","/kita-betriebserlaubnisse/upload/[Freigabe entfernt]",str(detail or ""))[:3000]))

def events(db,data,kid="",limit=100,offset=0):
    q=select(KitaJournal)
    if kid:q=q.where(KitaJournal.kita_id==kid)
    rows=list(db.scalars(q.order_by(KitaJournal.at.desc(),KitaJournal.id.desc()).offset(offset).limit(limit+1)))
    result=[]
    for r in rows[:limit]:
        title=be.TESTATE.get(r.item_key.rsplit("__",1)[-1],"Testat") if r.collection=="testate" else {"kitas":"Betriebserlaubnis","anpassung":"Jahresanpassung","auflagen":"Auflage","schulungen":"Schulung","kontakte":"Kontakt","config":"Einstellungen"}.get(r.collection,"")
        result.append(dict(at=r.at,actor=r.actor_name,action=r.action,label=LABELS.get(r.action,r.action),kid=r.kita_id,facility=data["kitas"].get(r.kita_id,{}).get("name",""),collection=r.collection,key=r.item_key,title=title,detail=r.detail))
    return result,len(rows)>limit

def legacy(db,data,kid):
    """Historical dates are explicitly imported facts, not reconstructed audit events."""
    result=[]
    for collection in ("testate","auflagen","schulungen"):
        for key,d in data[collection].items():
            if d.get("kita")!=kid:continue
            label=be.TESTATE.get(d.get("typ")) or d.get("text") or d.get("bezeichnung") or be.SCHULUNGEN.get(d.get("typ"),("Nachweis",0))[0]
            for f,meaning in (("anfrageAm","Angefragt am"),("neuBeantragt","Erneuerung beantragt am"),("informiert","Informiert am"),("ausgestellt","Ausgestellt am"),("zuletzt","Schulung absolviert am")):
                day=be.day(d.get(f))
                if day:result.append(dict(date=day,label=meaning,title=label))
    return sorted(result,key=lambda r:r["date"],reverse=True)
