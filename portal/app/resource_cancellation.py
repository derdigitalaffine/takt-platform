"""Source-backed cancellation, separate fee and refund obligations.

A confirmed cancellation never claims that an unperformed payout succeeded.
Open unpaid amounts can be cancelled; already received amounts are allocated
and the exact refund obligation is documented for separate execution.
"""
import json,re
from datetime import timedelta,datetime,time,timezone
from hashlib import sha256
from sqlalchemy import select
from .resource_input_errors import ResourceInputError
from . import resource_rule_policies as policies, resource_price_rules as rules, payments as pay, resources as rs
from .db import Payment, ResourceBooking,LOCAL_TZ,to_local,utcnow


def digest(value):
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def encode(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True)


def protected_booking_claim(db,p):
    """Direct rule-booking claims require the booking's reviewed workflow."""
    if getattr(p,"kind","") not in ("resource","resource_deposit") or not p.id:return False
    b=db.get(ResourceBooking,p.subject_id) if p.subject_id else None
    if b and p.id in (b.payment_id,b.deposit_payment_id):
        if b.pricing_basis in ("rules","native_rules"):return True
    return any(row.pricing_basis in ("rules","native_rules") for row in db.scalars(select(ResourceBooking).where(
        (ResourceBooking.payment_id==p.id)|(ResourceBooking.deposit_payment_id==p.id))))


def source_policy(b):
    try:
        snapshot=json.loads(b.cancel_policy_json or "{}")
        if not snapshot:
            return None
        if type(snapshot) is not dict or set(snapshot)!={"policy","sources","payment_methods","cost_center"} or not snapshot["sources"]:
            raise ValueError
        if policies.canonical_cancellation(snapshot["policy"])!=snapshot["policy"]:
            raise ValueError
        inputs=json.loads(b.rule_inputs_json or "{}")
        if inputs.get("cancel_policy_digest")!=digest(snapshot):
            raise ValueError
        return snapshot
    except (ValueError,TypeError,KeyError,AttributeError):
        raise ResourceInputError("Die gespeicherte Absageregel ist nicht mehr eindeutig.") from None


def initialize(b,actor):
    snapshot=source_policy(b)
    if snapshot is None:
        return
    if b.cancellation_record_json not in ("","{}"):
        raise ValueError("Die Absageregel ist bereits versiegelt.")
    payload={"v":1,"booking_id":b.id,"actor_id":actor.id,"at":utcnow().isoformat(),
             "policy_digest":digest(snapshot),"lines_digest":digest(rs.lines_of(b)),
             "cancel_items_digest":digest(rs.cancel_items_of(b)),
             "total_cents":b.total_cents,"deposit_cents":b.deposit_cents,"starts_at":b.starts_at.isoformat()}
    b.cancellation_record_json=encode({"seal":payload,"seal_digest":digest(payload),"decision":None})


def _record(b):
    snapshot=source_policy(b)
    if snapshot is None:
        raise ResourceInputError("Für diese Buchung ist keine belegte Absageregel gespeichert.")
    try:
        data=json.loads(b.cancellation_record_json or "{}")
        if type(data) is not dict or set(data)!={"seal","seal_digest","decision"}:
            raise ValueError
        seal=data["seal"]
        if (type(seal) is not dict or seal["v"]!=1 or data["seal_digest"]!=digest(seal) or seal["booking_id"]!=b.id
                or seal["policy_digest"]!=digest(snapshot) or seal["lines_digest"]!=digest(rs.lines_of(b))
                or seal["cancel_items_digest"]!=digest(rs.cancel_items_of(b)) or seal["total_cents"]!=b.total_cents
                or seal["deposit_cents"]!=b.deposit_cents or seal["starts_at"]!=b.starts_at.isoformat()):
            raise ValueError
        return snapshot,data
    except (ValueError,KeyError,TypeError,AttributeError):
        raise ResourceInputError("Der bestätigte Absage- und Preisstand ist nicht mehr eindeutig.") from None


def fee_lines(b,now=None):
    if b.status in ("unconfirmed","requested"):
        return [],None
    snapshot,record=_record(b)
    if record["decision"] is not None or b.status!="confirmed":
        raise ResourceInputError("Diese Buchung ist nicht mehr für eine Absage offen.")
    now=now or utcnow()
    if now>=b.starts_at:
        raise ResourceInputError("Nach Nutzungsbeginn sind Absage und Kosten gesondert zu klären.")
    policy=snapshot["policy"]
    days=(to_local(b.starts_at).date()-to_local(now).date()).days
    row=next((r for r in policy["rows"] if r["until"] is None or days<r["until"]),None)
    if row is None or row["method"]=="manual":
        raise ResourceInputError("Für diese Absagefrist ist eine gesonderte belegte Gebührenentscheidung erforderlich.")
    extra=policy["additional_terms"]=="include"
    out=[]
    base=0
    if row["method"]=="fixed":
        base=row["value"]
    elif row["method"]=="percent":
        if rs.has_deferred_rent(b):
            raise ResourceInputError("Eine Prozentgebühr auf die noch unbekannte Eintrittsmiete ist nicht automatisch festsetzbar.")
        lines=[ln for ln in rs.lines_of(b) if ln.get("kind")!="deposit" and not ln.get("deferred_rent")]
        if row["basis"]=="rent":
            subtotal=sum(ln["cents"] for ln in lines if ln.get("kind")=="rent")
        else:
            subtotal=sum(ln["cents"] for ln in lines if ln.get("cancel")!="refund" and (not extra or ln.get("cancel")!="keep"))
        base=(subtotal*row["value"]+50)//100
    if base:
        out.append({"label":"Absagegebühr"+(f' ({row["value"]} %)' if row["method"]=="percent" else ""),
                    "cents":base,"source_locator":row["source_locator"]})
    if extra:
        for ln in rs.lines_of(b):
            if ln.get("kind")!="deposit" and not ln.get("deferred_rent") and ln.get("cancel")=="keep" and days<int(ln.get("cancel_days") or 0) and ln["cents"]:
                out.append({"label":f'{ln["label"]} (bleibt fällig)',"cents":ln["cents"],"source_locator":row["source_locator"]})
        for item in rs.cancel_items_of(b):
            if (days<int(item.get("days") or 0) or not item.get("days")) and item.get("cents"):
                out.append({"label":item["label"],"cents":item["cents"],"source_locator":row["source_locator"]})
    return out,row


def _check_sources(db,b,snapshot):
    choices=rules.source_choices(db,b.resource)
    for source in snapshot["sources"]:
        found=choices.get(f'{source["law_id"]}:{source["source_anchor"] or ""}')
        if not found or rules.fingerprint(found[0])!=source["source_digest"]:
            raise ResourceInputError("Die ursprüngliche Absagerechtsgrundlage wurde geändert. Bitte fachlich klären.")


def _payment_snapshot(db,b,p,kind,amount):
    if p is None:
        return None
    if (p.kind!=kind or p.subject_id!=b.id or p.amount_cents!=amount
            or not 0<=p.refunded_cents<=p.amount_cents or p.active_refund
            or p.status not in ("open","cancelled","paid","partially_refunded","refunded")
            or p.status in ("open","cancelled") and (p.paypal_order_id or p.paypal_capture_id or p.refunded_cents)):
        raise ResourceInputError("Beim Zahlungsanbieter laufende oder uneindeutige Forderungen benötigen einen gesonderten Kassenabgleich.")
    if db.scalar(select(ResourceBooking.id).where(ResourceBooking.id!=b.id,
                    (ResourceBooking.payment_id==p.id)|(ResourceBooking.deposit_payment_id==p.id)).limit(1)) is not None:
        raise ResourceInputError("Eine gemeinsame Zahlung muss gesondert abgewickelt werden.")
    if (p.status=="paid" and p.refunded_cents!=0 or p.status=="partially_refunded" and not 0<p.refunded_cents<p.amount_cents
            or p.status=="refunded" and p.refunded_cents!=p.amount_cents):
        raise ResourceInputError("Der Zahlungsstatus stimmt nicht mit den bisherigen Erstattungen überein.")
    received=p.amount_cents-p.refunded_cents if p.status in ("paid","partially_refunded","refunded") else 0
    return {"id":p.id,"ref":p.ref,"status":p.status,"amount_cents":p.amount_cents,
            "refunded_cents":p.refunded_cents,"received_cents":received,"method":p.method}


def _accounting(b,fee,payment,deposit):
    base_received=payment["received_cents"] if payment else 0
    embedded=0
    from . import resource_payment_terms
    if not (b.deposit_payment_id or resource_payment_terms.has_terms(b)) and b.deposit_cents and base_received:
        if payment["refunded_cents"]:
            raise ResourceInputError("Die bereits teilweise erstattete eingebettete Kaution muss zuerst eindeutig zugeordnet werden.")
        embedded=b.deposit_cents
        if embedded>base_received:
            raise ResourceInputError("Kautionsanteil und Zahlungseingang stimmen nicht überein.")
    rent_received=base_received-embedded
    retained=min(fee,rent_received)
    refund_base=rent_received-retained+embedded
    refund_deposit=deposit["received_cents"] if deposit else 0
    refund_plan=[]
    for p,amount in ((payment,refund_base),(deposit,refund_deposit)):
        if amount:
            refund_plan.append({"payment_id":p["id"],"payment_ref":p["ref"],"amount_cents":amount,
                "baseline_refunded":p["refunded_cents"],"expected_refunded":p["refunded_cents"]+amount,
                "method":p["method"]})
    return {"retained_cents":retained,"new_due_cents":fee-retained,"refund_plan":refund_plan}


def preview(db,b,*,public=False):
    if b.pricing_basis not in ("rules","native_rules") or b.status not in rs.ACTIVE or b.group_ref or b.series_id or b.billing not in ("","invoice","monthly") or not rs.valid_rule_club_billing(b):
        raise ResourceInputError("Diese Buchung kann nicht über die geprüfte Einzelabsage abgewickelt werden.")
    if b.billed_payment_id:
        raise ResourceInputError("Diese Nutzung wurde bereits über eine Sammelrechnung abgerechnet. Ihre Absage muss mit der Sammelrechnung fachlich abgeglichen werden.")
    if b.starts_at<=utcnow():
        raise ResourceInputError("Nach Nutzungsbeginn ist keine automatische Absage möglich.")
    snapshot=source_policy(b)
    if public and not (snapshot["policy"]["self_cancel"] if snapshot else b.resource.self_cancel and b.status!="confirmed"):
        raise ResourceInputError("Eine Absage muss durch die Verwaltung geprüft werden.")
    if b.status=="confirmed":
        snapshot,record=_record(b)
        _check_sources(db,b,snapshot)
    else:
        if b.payment_id or b.deposit_payment_id:
            raise ResourceInputError("Die unbestätigte Anfrage besitzt bereits eine Forderung. Bitte fachlich prüfen.")
        record=None
    fees,row=fee_lines(b)
    total=sum(x["cents"] for x in fees)
    if not 0<=total<=pay.MAX_CENTS:
        raise ResourceInputError("Die Absagegebühr überschreitet den darstellbaren Zahlungsbetrag.")
    if total and (not snapshot or snapshot["policy"]["due_days"] is None):
        raise ResourceInputError("Für diese Absagegebühr ist noch eine belegte Fälligkeit erforderlich.")
    due=(to_local(utcnow()).date()+timedelta(days=snapshot["policy"]["due_days"])).isoformat() if total else ""
    from . import resource_payment_terms
    if b.status=="confirmed" and resource_payment_terms.has_terms(b):resource_payment_terms.record(db,b)
    payment=_payment_snapshot(db,b,b.payment,"resource",b.total_cents-(b.deposit_cents if b.deposit_payment_id or resource_payment_terms.has_terms(b) else 0))
    deposit=_payment_snapshot(db,b,b.deposit_payment,"resource_deposit",b.deposit_cents)
    accounting=_accounting(b,total,payment,deposit)
    result={"v":1,"booking_id":b.id,"status":b.status,"policy_digest":digest(snapshot) if snapshot else None,
            "seal_digest":record["seal_digest"] if record else None,"fees":fees,"fee_cents":total,
            "row":row,"due_date":due,"payment":payment,"deposit_payment":deposit,"payer_name":b.name,"payer_email":b.email}
    if accounting["retained_cents"] or accounting["refund_plan"]:
        result.update(accounting)
    return result,digest(result)


def cancel_reviewed(db,b,by,reason,revision,*,public=False,written_paths=None):
    draft,expected=preview(db,b,public=public)
    if not revision or revision!=expected:
        raise ResourceInputError("Die Absagebedingungen wurden geändert. Bitte den aktuellen Prüfstand bestätigen.")
    snapshot=source_policy(b)
    for p in (b.payment,b.deposit_payment):
        if p is not None and p.status=="open" and not pay.cancel(db,p,by,f"Absage {b.ref}",fire=False,reviewed_rule_cancellation=True):
            raise ResourceInputError("Die Forderung wurde inzwischen geändert. Bitte erneut prüfen.")
    fee_payment=None
    new_due=draft.get("new_due_cents",draft["fee_cents"])
    if new_due:
        positions=([{"label":"Offener Rest der Absagegebühr","unit_cents":new_due}] if draft.get("retained_cents") else
                   [{"label":x["label"],"unit_cents":x["cents"]} for x in draft["fees"]])
        fee_payment=pay.create(db,kind="resource_cancellation",subject_id=b.id,purpose=f"Absagegebühr {b.ref}",
            lines=positions,
            payer_name=b.name,payer_email=b.email,methods=snapshot["payment_methods"],cost_center=snapshot["cost_center"],back_url=f"/r/b/{b.token}")
        fee_payment.due_at=datetime.combine(datetime.fromisoformat(draft["due_date"]).date(),time(23,59,59),LOCAL_TZ).astimezone(timezone.utc).replace(tzinfo=None)
    record=json.loads(b.cancellation_record_json or "{}")
    decision={"draft":draft,"revision":expected,"at":utcnow().isoformat(),"by":by,"reason":reason,
              "payment_id":fee_payment.id if fee_payment else None,"payment_ref":fee_payment.ref if fee_payment else ""}
    record["decision"]=decision|{"digest":digest(decision)}
    b.cancellation_record_json=encode(record)
    b.status="cancelled"
    b.cancelled_at=utcnow()
    info=(f"Absagegebühr {pay.money(draft['fee_cents'])} festgesetzt." if draft["fee_cents"] else "Keine Absagegebühr festgesetzt.")
    if draft.get("retained_cents"):info+=f" {pay.money(draft['retained_cents'])} werden aus der bereits erhaltenen Zahlung einbehalten."
    if fee_payment:info+=f" Separate offene Forderung: {pay.money(new_due)}."
    if draft.get("refund_plan"):
        info+=f" Erstattung von {pay.money(sum(x['amount_cents'] for x in draft['refund_plan']))} noch offen; die Verwaltung wickelt sie gesondert ab."
    if fee_payment:
        if not pay.request_payment(db,fee_payment):
            info+=" Zahlungsaufforderung bitte bei Bedarf gesondert übermitteln."
    rs._note(b,f"Storniert von {by}: {reason}. {info}")
    rs._mail(db,b,"res_cancelled",{"grund":reason,"erstattung":info})
    if public:rs._staff_mail(db,b,"Storniert durch die buchende Person")
    dms_record=rs.sync_dms(db,b)
    if dms_record is not None:
        from . import dms
        paths=written_paths if written_paths is not None else []
        original=len(paths)
        try:
            db.flush()
            dms._store(dms_record,f"Absagefestsetzung {b.ref}.pdf",decision_pdf(b,decision),"dokument",by,
                       "Dokumentierte Absage und Gebühr","application/pdf",written_paths=paths)
        except Exception as exc:
            for path in paths[original:]:
                path.unlink(missing_ok=True)
            raise ResourceInputError("Die Absagefestsetzung konnte nicht sicher abgelegt werden.") from exc
    rs.release(db,b)
    return info


def decision_chain(b):
    try:
        record=json.loads(b.cancellation_record_json)
        current=record["decision"]
        if not current or current["digest"]!=digest({k:v for k,v in current.items() if k!="digest"}) or current["draft"]["booking_id"]!=b.id:
            return []
        chain=[current]
        used={current["payment_id"]} if current["payment_id"] else set()
        for row in record.get("corrections",[]):
            if (type(row) is not dict or row["digest"]!=digest({k:v for k,v in row.items() if k!="digest"})
                or row["previous_digest"]!=current["digest"] or row["old_payment_id"]!=current["payment_id"]
                or row["old_payment_ref"]!=current["payment_ref"] or row["revision"]!=digest(row["draft"])):
                return []
            nxt=row["decision"]
            if (nxt["digest"]!=digest({k:v for k,v in nxt.items() if k!="digest"}) or nxt["draft"]["booking_id"]!=b.id
                or not 0<=nxt["draft"]["fee_cents"]<current["draft"]["fee_cents"]
                or nxt["draft"]["fee_cents"]!=row["draft"]["new_fee_cents"]
                or bool(nxt["draft"].get("new_due_cents",nxt["draft"]["fee_cents"]))!=bool(nxt["payment_id"]) or nxt["payment_id"] in used):
                return []
            if row["draft"].get("paid_cents"):
                paid=row["draft"]["paid_cents"];amount=nxt["draft"]["fee_cents"];plan=nxt["draft"].get("refund_plan",[])
                if (paid!=current["draft"]["fee_cents"] or nxt["payment_id"] or nxt["draft"].get("new_due_cents")!=0
                    or nxt["draft"].get("retained_cents")!=amount or row["draft"].get("refund_cents")!=paid-amount
                    or plan!=[{"payment_id":current["payment_id"],"payment_ref":current["payment_ref"],
                      "amount_cents":paid-amount,"method":row["draft"]["payment_method"],"baseline_refunded":0,"expected_refunded":paid-amount}]):
                    return []
            if nxt["payment_id"]:used.add(nxt["payment_id"])
            chain.append(nxt);current=nxt
        return chain
    except (ValueError,TypeError,KeyError,AttributeError):
        return []


def decision_of(b):
    chain=decision_chain(b)
    return chain[-1] if chain else None


def corrections_of(b):
    if not decision_chain(b):return []
    return json.loads(b.cancellation_record_json).get("corrections",[])


def is_superseded(db,p):
    if p.kind!="resource_cancellation" or not p.subject_id:return False
    b=db.get(ResourceBooking,p.subject_id)
    if not b:return False
    return any(d["payment_id"]==p.id and d["payment_ref"]==p.ref for d in decision_chain(b)[:-1])


def payment_for(db,b):
    d=decision_of(b)
    if not d or not d["payment_id"]:return None
    p=db.get(Payment,d["payment_id"])
    if p is not None and p.kind=="resource_cancellation" and p.subject_id==b.id and p.ref==d["payment_ref"] and p.amount_cents==d["draft"].get("new_due_cents",d["draft"]["fee_cents"]):
        return p
    return None


def provider_identity(db,p):
    """A recorded capture must identify exactly one original received payment."""
    from .db import PaymentReceipt
    capture=p.paypal_capture_id or ""
    if (p.method!="paypal" or p.currency!="EUR" or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",capture)
        or not p.paid_at or p.amount_cents<=0):
        return False
    payments=list(db.scalars(select(Payment.id).where(Payment.paypal_capture_id==capture)))
    receipts=list(db.scalars(select(PaymentReceipt).where(PaymentReceipt.payment_id==p.id,PaymentReceipt.kind=="received")))
    return bool(payments==[p.id] and len(receipts)==1 and receipts[0].cents==p.amount_cents
                and receipts[0].method=="paypal" and receipts[0].occurred_at==p.paid_at)


def provider_refund_obligation(db,p,amount):
    b=related_booking(db,p)
    if not b or not provider_identity(db,p):
        return False
    row=next((x for x in refunds_for_view(db,b) if x["payment_id"]==p.id),None)
    return bool(row and row["remaining"] is not None and row["remaining"]==amount and row["method"]=="paypal")


def refunds_for_view(db,b):
    d=decision_of(b)
    if not d:return []
    out=[]
    try:
        evidence_rows=[x for x in json.loads(b.cancellation_record_json).get("refund_evidence",[])
                       if type(x) is dict and x.get("digest")==digest({k:v for k,v in x.items() if k!="digest"})]
    except (ValueError,TypeError,AttributeError):
        evidence_rows=[]
    for row in d["draft"].get("refund_plan",[]):
        p=db.get(Payment,row["payment_id"])
        historical = bool(p and p.kind=="resource_cancellation" and p.subject_id==b.id and
             any(x["payment_id"]==p.id and x["payment_ref"]==p.ref and x["draft"]["fee_cents"]==p.amount_cents for x in decision_chain(b)[:-1]))
        if historical:
            correction=next((x["draft"] for x in corrections_of(b) if x["old_payment_id"]==p.id and x["draft"].get("paid_cents")),None)
            historical=bool(correction and correction["paid_cents"]==p.amount_cents and p.paid_at and
                correction["paid_at"]==p.paid_at.isoformat() and correction["payment_method"]==p.method==row["method"]
                and p.status==("paid" if p.refunded_cents==0 else "refunded" if p.refunded_cents==p.amount_cents else "partially_refunded"))
            if historical and p.method=="paypal":
                historical=bool(correction.get("provider_capture")==p.paypal_capture_id and correction.get("currency")==p.currency
                                and provider_identity(db,p))
        if (p is None or p.ref!=row["payment_ref"] or p.subject_id!=b.id or (p.id not in (b.payment_id,b.deposit_payment_id) and not historical)
                or p.refunded_cents<row["baseline_refunded"] or p.refunded_cents>row["expected_refunded"]):
            out.append(row|{"payment":None,"remaining":None,"state":"Abgleich erforderlich"})
            continue
        remaining=row["expected_refunded"]-p.refunded_cents
        if not remaining and p.active_refund:
            out.append(row|{"payment":p,"remaining":None,"state":"Abgleich erforderlich"})
            continue
        state="Erstattet" if not remaining else "Erstattungsauftrag läuft" if p.active_refund else "Erstattung noch offen"
        out.append(row|{"payment":p,"remaining":remaining,"state":state,
                        "evidence":[x for x in evidence_rows if x.get("payment_id")==p.id]})
    return out


def remember_refund_evidence(db,b,p,actor,reference,occurred,amount):
    from .db import PaymentRefund
    refund=db.scalars(select(PaymentRefund).where(PaymentRefund.payment_id==p.id,
                       PaymentRefund.cents==amount,PaymentRefund.occurred_at==occurred,
                       PaymentRefund.status=="completed").order_by(PaymentRefund.id.desc())).first()
    if refund is None:
        raise ValueError("Der tatsächliche Auszahlungsnachweis lässt sich nicht eindeutig zuordnen.")
    record=json.loads(b.cancellation_record_json)
    rows=record.get("refund_evidence",[])
    if any(row["payment_refund_id"]==refund.id for row in rows):return
    entry={"payment_id":p.id,"payment_refund_id":refund.id,"actor_id":actor.id,
           "reference":reference,"occurred_at":occurred.isoformat(),"cents":amount}
    entry["digest"]=digest(entry)
    rows.append(entry)
    record["refund_evidence"]=rows
    b.cancellation_record_json=encode(record)


def refund_preview(db,b,pid):
    row=next((x for x in refunds_for_view(db,b) if x["payment_id"]==pid),None)
    if b.status!="cancelled" or row is None or row["remaining"] is None or row["remaining"]<=0 or row["payment"].active_refund:
        raise ValueError("Keine eindeutig offene Erstattung; bitte Zahlungsstand abgleichen.")
    p=row["payment"]
    if p.method not in ("transfer","cash","paypal") or p.method=="paypal" and not p.paypal_capture_id or p.status not in ("paid","partially_refunded"):
        raise ValueError("Für diesen Zahlungsweg ist ein manueller Kassenabgleich erforderlich.")
    evidence={"booking_id":b.id,"decision_digest":decision_of(b)["digest"],"payment_id":pid,
              "payment_ref":p.ref,"refunded_cents":p.refunded_cents,"remaining":row["remaining"],"method":p.method}
    return row,digest(evidence)


def related_booking(db,p):
    b=db.get(ResourceBooking,p.subject_id) if p.subject_id else None
    if b is None:return None
    if payment_for(db,b) is p:return b
    if any(d["payment_id"]==p.id and d["payment_ref"]==p.ref and p.amount_cents==d["draft"].get("new_due_cents",d["draft"]["fee_cents"]) for d in decision_chain(b)[:-1]):return b
    return None


def decision_pdf(b,decision):
    from io import BytesIO
    from xml.sax.saxutils import escape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer
    styles=getSampleStyleSheet()
    buf=BytesIO()
    doc=SimpleDocTemplate(buf,leftMargin=20*mm,rightMargin=20*mm,topMargin=20*mm,bottomMargin=20*mm,
                          title=f"Absagefestsetzung {b.ref}")
    def P(text,style="Normal"):
        return Paragraph(escape(str(text)),styles[style])
    draft=decision["draft"]
    lines=[P("Absagefestsetzung","Title"),P(f"Buchung {b.ref} · {b.resource.name}"),P(rs.when_text(b)),P(b.name),
           Spacer(1,4*mm),P(f"Geprüfte Absagegebühr: {pay.money(draft['fee_cents'])}","Heading2")]
    if draft["row"]:
        lines.append(P(f"Rechtsgrundlage: {draft['row']['source_locator']}"))
    else:
        lines.append(P("Unbestätigte Anfrage – keine Absagegebühr."))
    for fee in draft["fees"]:
        lines.append(P(f"{fee['label']}: {pay.money(fee['cents'])} · {fee['source_locator']}"))
    if draft.get("retained_cents"):
        lines.append(P(f"Von bereits erhaltenem Entgelt einbehalten: {pay.money(draft['retained_cents'])}"))
    if decision["payment_ref"]:
        lines.append(P(f"Separate offene Forderung: {pay.money(draft.get('new_due_cents',draft['fee_cents']))} · fällig {draft['due_date']} · Zahlungsreferenz {decision['payment_ref']}"))
    for refund in draft.get("refund_plan",[]):
        lines.append(P(f"Noch abzuwickelnde Erstattung: {pay.money(refund['amount_cents'])} · ursprüngliche Zahlung {refund['payment_ref']}"))
    if draft["payment"] and draft["payment"]["status"]=="open":
        lines.append(P(f"Bisherige offene Forderung {draft['payment']['ref']} aufgehoben."))
    if draft["deposit_payment"] and draft["deposit_payment"]["status"]=="open":
        lines.append(P(f"Bisherige offene Kautionsforderung {draft['deposit_payment']['ref']} aufgehoben."))
    lines.append(P(f"Absage durch {decision['by']} · {to_local(utcnow()):%d.%m.%Y %H:%M}"))
    if decision.get("reason"):lines.append(P(decision["reason"]))
    doc.build(lines)
    return buf.getvalue()
