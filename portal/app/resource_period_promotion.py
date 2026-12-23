"""Explicit promotion of a reviewed internal period draft.

No duplicate booking, no payment or notification during promotion.
"""
import json
from datetime import datetime,timedelta
from hashlib import sha256
from . import resource_price_rules as rules, resources as rs, resource_tariff_proof
from .db import User,utcnow


def digest(value):
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def snapshot(db,b,q):
    res=b.resource
    if not q or len(q.get("day_proof",[]))<2 or not res.active or rs.fields(res) or res.terms_text or res.terms_file or any(ref.get("accept") for ref in rs.legal_raw(res)):
        raise ValueError("Der Mehrtagesentwurf entspricht nicht mehr den aktuellen Buchungsbedingungen.")
    receipt=resource_tariff_proof.current_receipt(b)
    if receipt is None:
        raise ValueError("Der Tarifnachweis ist nicht mehr vollständig.")
    return {"v":1,"booking_id":b.id,"resource_id":res.id,"ref":b.ref,"price_revision":q["revision"],
            "receipt_digest":receipt.get("digest"),"min_notice_hours":res.min_notice_hours or 0,
            "max_advance_days":res.max_advance_days or 365}


def preview(db,b,*,now=None):
    if b.status!=rs.PRICE_DRAFT or b.period_promotion_json not in ("","{}"):
        raise ValueError("Dieser Mehrtagesentwurf ist nicht mehr offen.")
    q=rules.native_rule_evidence_quote(db,b)
    state=snapshot(db,b,q)
    now=now or utcnow()
    proof=q.get("notice_proof")
    if proof:rules.check_notice(proof,now,b.starts_at)
    min_hours=0 if proof and proof["fallback_hours"] is None else state["min_notice_hours"]
    if b.starts_at < now+timedelta(hours=min_hours) or b.starts_at>now+timedelta(days=state["max_advance_days"]):
        raise ValueError("Der Nutzungstag liegt außerhalb des zulässigen Buchungsvorlaufs.")
    return state,digest(state),q


def promote(db,b,actor,expected):
    now=utcnow()
    state,revision,q=preview(db,b,now=now)
    if revision!=expected or not actor.active or rs.level(db,actor,b.resource)<3:
        raise ValueError("Der Prüfstand hat sich geändert. Bitte erneut prüfen.")
    record={"snapshot":state,"revision":revision,"actor_id":actor.id,"at":now.isoformat()}
    record["digest"]=digest(record)
    b.period_promotion_json=json.dumps(record,ensure_ascii=False,sort_keys=True)
    b.status="requested"
    rs._note(b,"Mehrtagesentwurf in eine offene Nutzungsanfrage übernommen; keine Freigabe oder Zahlungsanforderung.")


def valid_promotion(db,b,q):
    try:
        record=json.loads(b.period_promotion_json)
        if set(record)!={"snapshot","revision","actor_id","at","digest"} or record["digest"]!=digest({k:v for k,v in record.items() if k!="digest"}):
            return False
        state=snapshot(db,b,q)
        if type(record["actor_id"]) is not int or record["actor_id"]<=0:
            return False
        actor=db.get(User,record["actor_id"])
        at=datetime.fromisoformat(record["at"])
        proof=q.get("notice_proof")
        if proof:rules.check_notice(proof,at,b.starts_at)
        min_hours=0 if proof and proof["fallback_hours"] is None else state["min_notice_hours"]
        return (actor is not None and record["snapshot"]==state and record["revision"]==digest(state)
                and b.created_at<=at<=utcnow() and b.starts_at>=at+timedelta(hours=min_hours)
                and b.starts_at<=at+timedelta(days=state["max_advance_days"]))
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
