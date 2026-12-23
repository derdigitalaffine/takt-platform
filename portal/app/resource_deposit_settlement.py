"""Reviewed deposit accounting for source-priced bookings; existing handover and payment objects."""
import json
from datetime import datetime
from sqlalchemy import select
from .db import PaymentRefund,ResourceBooking,utcnow
from . import resources as rs, payments as pay,resource_payment_terms as terms,resource_cancellation as cancellation
from .resource_rule_policies import decision_text


def applies(b):
    return b.pricing_basis in ("rules","native_rules")


def _base(db,b):
    h=rs.handover(b);p=b.deposit_payment
    if not applies(b) or b.status!="confirmed" or not b.deposit_cents or not h.get("back") or b.group_ref:
        raise ValueError("Diese Buchung hat keine bestätigte, getrennt abrechenbare Kaution.")
    if (not p or p.kind!="resource_deposit" or p.subject_id!=b.id or p.amount_cents!=b.deposit_cents
        or p.deposit_cents!=b.deposit_cents or not terms.claim_valid(db,p) or p.currency!="EUR"
        or p.method not in ("cash","transfer","paypal") or not p.paid_at):
        raise ValueError("Die tatsächliche separat gezahlte Kaution ist noch nicht eindeutig. Bitte mit der Kasse klären.")
    if db.scalar(select(ResourceBooking.id).where(ResourceBooking.id!=b.id,
            (ResourceBooking.payment_id==p.id)|(ResourceBooking.deposit_payment_id==p.id)).limit(1)) is not None:
        raise ValueError("Die Kaution ist nicht eindeutig nur dieser Buchung zugeordnet.")
    if sum(x["cents"] for x in rs.lines_of(b) if x.get("kind")=="deposit")!=b.deposit_cents:
        raise ValueError("Der bestätigte Kautionsbetrag ist nicht eindeutig belegt.")
    return h,p


def _draft(b,h,p,keep):
    return {"v":1,"booking_id":b.id,"payment_id":p.id,"payment_ref":p.ref,"amount_cents":p.amount_cents,
            "keep_cents":keep,"refund_cents":p.amount_cents-keep,"method":p.method,
            "paid_at":p.paid_at.isoformat(),"capture_id":p.paypal_capture_id,
            "back_digest":terms.digest(h["back"])}


def _stored(b,h,p):
    try:
        record=h.get("deposit_settlement")
        if type(record) is not dict or set(record)!={"draft","review","digest"} or record["digest"]!=terms.digest({k:v for k,v in record.items() if k!="digest"}):
            raise ValueError
        draft=record["draft"];review=record["review"]
        if draft!=_draft(b,h,p,draft["keep_cents"]) or type(draft["keep_cents"]) is not int or not 0<=draft["keep_cents"]<=p.amount_cents:
            raise ValueError
        if type(review) is not dict or set(review)!={"actor_id","actor","reference","reason","occurred_at","at"}:
            raise ValueError
        if not 0<=p.refunded_cents<=draft["refund_cents"]:
            raise ValueError
        return record
    except (TypeError,ValueError,KeyError,AttributeError):
        raise ValueError("Der gespeicherte Kautionsabrechnungsstand ist nicht mehr eindeutig.") from None


def _note(record):
    # The immutable digest makes retries and actual refund records attributable.
    return f"Kautionsabrechnung {record['digest']}"


def _refunds(db,p,record):
    rows=list(db.scalars(select(PaymentRefund).where(PaymentRefund.payment_id==p.id)))
    if any(row.note!=_note(record) or row.cents!=record["draft"]["refund_cents"] or row.method!=p.method for row in rows):
        raise ValueError("Ein anderer Erstattungsauftrag ist vorhanden. Bitte die Kaution gesondert abgleichen.")
    return rows


def preview(db,b):
    h,p=_base(db,b)
    if h.get("deposit_done"):
        raise ValueError("Diese Kaution wurde bereits abgerechnet.")
    if not h.get("deposit_pending"):
        raise ValueError("Bitte zunächst die Abnahme und den vorgeschlagenen Einbehalt dokumentieren.")
    if h.get("deposit_settlement"):
        record=_stored(b,h,p);_refunds(db,p,record)
        return record["draft"],record["digest"],record
    keep=h["deposit_pending"].get("keep_cents")
    if type(keep) is not int or not 0<=keep<=p.amount_cents or p.status!="paid" or p.refunded_cents or p.active_refund:
        raise ValueError("Unklare oder bereits begonnene Kautionsabrechnung. Bitte mit der Kasse abgleichen.")
    draft=_draft(b,h,p,keep)
    return draft,terms.digest(draft),None


def view(db,b):
    if not applies(b) or not rs.deposit_pending(b):return None,""
    try:
        draft,revision,record=preview(db,b)
        return {"draft":draft,"revision":revision,"record":record},""
    except ValueError as exc:return None,str(exc)


def complete(db,b,p):
    """Only close when exact previously reviewed payout or retention is proven."""
    h=rs.handover(b)
    if not applies(b) or not h.get("deposit_settlement") or h.get("deposit_done"):return False
    try:
        h,p2=_base(db,b)
        if p.id!=p2.id:return False
        record=_stored(b,h,p);d=record["draft"]
        rows=_refunds(db,p,record)
    except ValueError:return False
    if p.active_refund or p.refunded_cents!=d["refund_cents"]:return False
    completed=[r for r in rows if r.status=="completed" and r.completed_at]
    if d["refund_cents"] and (len(completed)!=1 or completed[0].cents!=d["refund_cents"]):return False
    if not d["refund_cents"] and rows:return False
    if d["keep_cents"]:
        pay.make_receipt(db,p,"retained",d["keep_cents"],p.method,record["review"]["actor"],_note(record),event=f"retained-{b.id}")
    h["deposit_done"]=True;h.pop("deposit_pending",None)
    h["deposit_released"]={"by":record["review"]["actor"],"at":utcnow().isoformat(timespec="minutes"),"keep_cents":d["keep_cents"]}
    b.handover_json=json.dumps(h,ensure_ascii=False)
    rs._note(b,f"Kautionsabrechnung {p.ref}: {pay.money(d['refund_cents'])} zurückgezahlt, {pay.money(d['keep_cents'])} einbehalten. Nachweis dokumentiert.")
    rs.sync_dms(db,b,existing_only=True)
    return True


def settle(db,b,user,raw):
    if raw.get("confirm_review")!="1":raise ValueError("Bitte die geprüfte Kautionsabrechnung ausdrücklich bestätigen.")
    conn=db.connection()
    if not conn.connection.driver_connection.in_transaction:conn.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all()
    if not user.active or rs.level(db,user,b.resource)<3:raise ValueError("Keine Berechtigung zur Kautionsabrechnung.")
    h,p=_base(db,b);draft,revision,record=preview(db,b)
    if raw.get("revision")!=revision:
        raise ValueError("Der Kautionsstand wurde geändert. Bitte neu prüfen.")
    if not record:
        ref=decision_text(raw.get("reference"),200,"Aktenzeichen / Auszahlungsnachweis")
        reason=decision_text(raw.get("reason"),500,"Begründung des Einbehalts bzw. der Rückzahlung")
        when=""
        if draft["refund_cents"] and p.method in ("cash","transfer"):
            when=terms.utc_from_local(raw.get("actual_datetime") or "")
            if when<p.paid_at or when>utcnow():
                raise ValueError("Bitte tatsächlichen Auszahlungszeitpunkt nach Zahlungseingang und spätestens jetzt belegen.")
            when=when.isoformat()
        elif raw.get("actual_datetime"):
            raise ValueError("Bei Anbieterauftrag oder vollständigem Einbehalt keinen fiktiven Auszahlungszeitpunkt erfassen.")
        review={"actor_id":user.id,"actor":user.name,"reason":reason,"reference":ref,"occurred_at":when,"at":utcnow().isoformat()}
        record={"draft":draft,"review":review}
        record["digest"]=terms.digest(record)
        h["deposit_settlement"]=record;b.handover_json=json.dumps(h,ensure_ascii=False)
        db.flush()
    if complete(db,b,p):return "Kaution nachweisbar abgerechnet."
    rows=_refunds(db,p,record)
    if p.active_refund:
        active=next((r for r in rows if r.request_id==p.active_refund),None)
        if not active:raise ValueError("Erstattungsauftrag nicht eindeutig. Bitte gesondert abgleichen.")
        if p.method=="paypal":
            return "Erstattungsauftrag bereits vorhanden. Bitte den Status in der Zahlungsansicht abgleichen und danach die Kautionsabrechnung bestätigen."
        if active.completed_at or active.status!="created" or not record["review"]["occurred_at"] or active.occurred_at!=datetime.fromisoformat(record["review"]["occurred_at"]):
            raise ValueError("Der tatsächliche Auszahlungsnachweis ist nicht mehr eindeutig.")
        pay._complete_refund(db,p,active)
        if complete(db,b,p) or rs.handover(b).get("deposit_done"):return "Kaution nachweisbar abgerechnet."
        return "Auszahlungsstand bitte gesondert prüfen."
    if p.refunded_cents or any(r.status!="failed" for r in rows):
        raise ValueError("Eine Abrechnung wurde bereits begonnen. Bitte nicht erneut auszahlen.")
    if p.method!="paypal" and rows:
        raise ValueError("Manueller Auszahlungsnachweis erfordert einen gesonderten Kassenabgleich.")
    if p.method=="paypal":
        if not p.paypal_capture_id:raise ValueError("Kein eindeutiger Anbieterzahlungseingang.")
        try:cap=pay._api(db,"GET",f"/v2/payments/captures/{p.paypal_capture_id}")
        except pay.PayPalError as exc:raise ValueError("Anbieterzahlung vor Erstattung nicht eindeutig prüfbar.") from exc
        supplementary=cap.get("supplementary_data") if isinstance(cap,dict) else None
        related=supplementary.get("related_ids") if isinstance(supplementary,dict) else None
        related_id=related.get("order_id") if isinstance(related,dict) else None
        if (cap.get("id")!=p.paypal_capture_id or cap.get("status")!="COMPLETED"
            or (str(cap.get("custom_id") or "")!=str(p.id) and not (not cap.get("custom_id") and related_id and related_id==p.paypal_order_id))
            or not pay._exact_provider_amount(cap.get("amount"),p.currency,p.amount_cents)):
            raise ValueError("Anbieterzahlung stimmt nicht eindeutig mit der belegten Kaution überein.")
    actual=datetime.fromisoformat(record["review"]["occurred_at"]) if record["review"]["occurred_at"] else None
    message=pay.refund(db,p,draft["refund_cents"],user.name,_note(record),fire=False,occurred_at=actual)
    if not message and (complete(db,b,p) or rs.handover(b).get("deposit_done")):
        return "Kaution nachweisbar abgerechnet."
    return message or "Erstattungsauftrag vorhanden. Bitte den Zahlungsstand abgleichen."


def reviewed_payment(db,p):
    if getattr(p,"kind","")!="resource_deposit":return False
    b=db.get(ResourceBooking,p.subject_id) if p.subject_id else None
    if b and applies(b) and rs.handover(b).get("deposit_settlement"):return True
    return bool(p.id and any(applies(row) and rs.handover(row).get("deposit_settlement") for row in db.scalars(
        select(ResourceBooking).where(ResourceBooking.deposit_payment_id==p.id))))


def intent_valid(db,p,intent):
    try:
        b=db.get(ResourceBooking,p.subject_id);h,p2=_base(db,b)
        record=_stored(b,h,p2);rows=_refunds(db,p2,record)
        return bool(p.id==p2.id and intent.payment_id==p.id and intent in rows and
                    intent.note==_note(record) and intent.cents==record["draft"]["refund_cents"] and intent.method==p.method)
    except (ValueError,TypeError,AttributeError):return False
