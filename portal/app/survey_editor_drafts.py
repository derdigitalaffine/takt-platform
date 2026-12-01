"""Private server-side recovery snapshots, separate from actual survey records."""
import json,re
from datetime import timedelta
from fastapi import HTTPException
from sqlalchemy import delete
from .db import SurveyEditorDraft,Poll,Vote,LivePoll,VoteBallot,utcnow
from . import shares, poll_lifecycle
from .security import encrypt,decrypt

MAX_BYTES=512*1024
TTL=timedelta(days=14)
KEY=re.compile(r"(poll|vote):(new|simple|[1-9][0-9]{0,9})|live:([1-9][0-9]{0,9}):([1-9][0-9]{0,9}|new-[a-z]+)")
ALLOWED={
    "poll":{"title","description","location","duration","expires_at","allow_maybe","single_choice","max_per_option","hidden","require_email","notify_votes","options_snapshot","suggestion_settings","allow_suggestions","approve_suggestions","suggestion_notify_owner","suggestion_notify_proposer","suggestion_notify_audience","options_json"},
    "vote":{"title","description","ends_at","secrecy","access","results","chart","allow_change","questions_json","simple"},
    "live":{"title","options","max_choices","correct","points","seconds","top_n","partial","nickname","max_entries","max_len","approve","filter","kind","min","max","step","low","high","labels","placeholder","multiple","show_results","max_words","max_word_len","question_id","scale_min","scale_max","scale_step","label_min","label_max","chart","unit"},
}
def authorize(db,user,key):
    if not KEY.fullmatch(key):raise HTTPException(404)
    parts=key.split(":");kind,ident=parts[:2]
    if ident in ("new","simple"):
        if (kind=="poll" and ident=="simple") or not user.can("polls" if kind=="poll" else "votes"):raise HTTPException(403)
    elif kind=="live":
        obj=db.get(LivePoll,int(ident))
        if not obj or not user.can("votes") or not poll_lifecycle.owner(obj,user):raise HTTPException(404)
        poll_lifecycle.mutable(obj)
        if parts[2].isdigit() and not any(q.id==int(parts[2]) for q in obj.questions):raise HTTPException(404)
    else:
        obj=db.get(Poll if kind=="poll" else Vote,int(ident))
        if shares.access_level(db,kind,obj,user)<shares.EDIT:raise HTTPException(403)
        poll_lifecycle.mutable(obj)
    return kind

def clean(kind,raw):
    if not isinstance(raw,dict):raise ValueError("Ungültiger Entwurf.")
    result={}
    for key,value in raw.items():
        if key not in ALLOWED[kind]:continue
        if not isinstance(value,list) or len(value)>200 or any(not isinstance(v,str) for v in value):raise ValueError("Ungültige Eingaben.")
        result[key]=value
    payload=json.dumps(result,ensure_ascii=False)
    if len(payload.encode())>MAX_BYTES:raise ValueError("Entwurf zu groß.")
    return payload

def get(db,user,key):
    row=db.get(SurveyEditorDraft,(user.id,key))
    if not row or row.updated_at<utcnow()-TTL:return None
    try:return {"fields":json.loads(decrypt(row.payload_enc)),"at":row.updated_at.isoformat()+"Z"}
    except (ValueError,TypeError):return None

def save(db,user,key,kind,raw):
    payload=clean(kind,raw)
    # Bound storage and expire stale recovery snapshots.
    db.execute(delete(SurveyEditorDraft).where(SurveyEditorDraft.updated_at<utcnow()-TTL))
    row=db.get(SurveyEditorDraft,(user.id,key))
    if row is None:
        from sqlalchemy import func,select
        count=db.scalar(select(func.count()).select_from(SurveyEditorDraft).where(SurveyEditorDraft.user_id==user.id))
        if count>=50:raise ValueError("Zu viele Wiederherstellungsentwürfe. Bitte alte Entwürfe verwerfen.")
        row=SurveyEditorDraft(user_id=user.id,editor_key=key,payload_enc="")
        db.add(row)
    row.payload_enc=encrypt(payload);row.updated_at=utcnow()
    return row.updated_at.isoformat()+"Z"

def clear(db,user,key):
    db.execute(delete(SurveyEditorDraft).where(SurveyEditorDraft.user_id==user.id,SurveyEditorDraft.editor_key==key))
