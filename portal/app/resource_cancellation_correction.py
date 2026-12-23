"""Explicit, source-backed downward correction of a separate cancellation fee."""
import json,re
from datetime import datetime,time,timezone,date
from sqlalchemy import select
from . import resource_cancellation as cancel,resource_rule_policies as policies,resource_price_rules as rules,resources as rs,payments as pay,notify
from .db import ResourceBooking,Notification,LOCAL_TZ,to_local,utcnow


TITLES={"relet":"Vollständige Nachvermietung","hardship":"Belegte Härtefallbefreiung","discretion":"Delegierte Herabsetzung"}


def context(db,b,actor):
    if b.status!="cancelled" or not actor.active or rs.level(db,actor,b.resource)<3:
        raise ValueError("Keine Berechtigung für diese gesonderte Absageberichtigung.")
    original=cancel.source_policy(b)
    if not original or not original["policy"].get("corrections"):
        raise ValueError("Die ursprüngliche Rechtsgrundlage sieht keine belegte Berichtigung vor.")
    cancel._check_sources(db,b,original)
    decision=cancel.decision_of(b)
    if not decision or not decision["draft"]["fee_cents"] or decision["draft"].get("retained_cents") or decision["draft"].get("refund_plan"):
        raise ValueError("Bereits vereinnahmte Beträge, Erstattungen oder Nullbeträge benötigen eine gesonderte Klärung.")
    p=cancel.payment_for(db,b)
    if not p or p.refunded_cents or p.active_refund:
        raise ValueError("Der eindeutige Zahlungsstand ohne laufende Erstattung muss zuerst geklärt werden.")
    if p.status=="open":
        if p.paid_at or p.paypal_order_id or p.paypal_capture_id or not set((p.methods or "").split(","))<= {"transfer","cash"}:
            raise ValueError("Nur eindeutig offene Bar-/Überweisungsforderungen ohne Anbieterauftrag können hier berichtigt werden.")
    elif p.status=="paid":
        if not p.paid_at or p.paid_at<b.cancelled_at or p.paid_at>utcnow() or p.method not in ("transfer","cash","paypal"):
            raise ValueError("Bereits bezahlte Gebühren benötigen einen eindeutigen Zahlungsnachweis.")
        if p.method=="paypal":
            if not cancel.provider_identity(db,p):
                raise ValueError("Die PayPal-Zahlung ist nicht eindeutig belegt. Anbieterzahlung gesondert klären.")
        elif p.paypal_order_id or p.paypal_capture_id:
            raise ValueError("Bar-/Überweisungszahlung mit Anbieterkennung gesondert klären.")
    else:
        raise ValueError("Zahlungsstand bitte gesondert klären.")
    return original,decision,p


def preview(db,b,actor,raw):
    original,current,p=context(db,b,actor)
    kind=raw.get("kind")
    rule=next((x for x in original["policy"]["corrections"] if x["kind"]==kind),None)
    if rule is None:raise ValueError("Bitte einen ausdrücklich belegten Berichtigungsgrund wählen.")
    authority=policies.decision_text(raw.get("authority"),160,"Zuständige Stelle")
    if authority.casefold()!=rule["authority"].casefold():raise ValueError("Die tatsächlich zuständige Stelle muss dem belegten Entscheidungsvorbehalt entsprechen.")
    ref=policies.decision_text(raw.get("reference"),500,"Beleg / Aktenzeichen")
    reason=policies.decision_text(raw.get("reason"),500,"Begründung und geprüfte Voraussetzungen")
    if raw.get("cash_confirm")!="1":
        raise ValueError("Bitte den tatsächlichen Zahlungsstand und den Kassenabgleich ausdrücklich bestätigen.")
    replacement=None
    if kind=="relet":
        br=str(raw.get("replacement_id") or "").strip()
        external=str(raw.get("replacement_reference") or "").strip()
        if bool(br)==bool(external):
            raise ValueError("Bitte genau einen bestätigten Ersatztermin in TAKT oder einen dokumentierten externen Nachvermietungsnachweis angeben.")
        if br:
            if not re.fullmatch(r"[1-9][0-9]{0,18}",br) or int(br)>=2**63:raise ValueError("Ungültige Ersatzbuchung.")
            other=db.get(ResourceBooking,int(br))
            if (not other or other.id==b.id or other.resource_id!=b.resource_id or other.status!="confirmed"
                or other.starts_at>b.starts_at or other.ends_at<b.ends_at or rs.unit_ids(other)!=rs.unit_ids(b)):
                raise ValueError("Der Ersatztermin deckt den vollständigen ursprünglich gebuchten Raum und Zeitraum nicht nachweisbar ab.")
            replacement={"booking_id":other.id,"reference":other.ref}
        else:replacement={"external_reference":policies.decision_text(external,500,"Beleg vollständiger Nachvermietung")}
        if raw.get("new_amount"):raise ValueError("Die belegte vollständige Nachvermietung führt hier zur Aufhebung, nicht zu einem frei eingegebenen Preis.")
        amount=0
    elif kind=="hardship":
        if raw.get("new_amount") or raw.get("replacement_id") or raw.get("replacement_reference"):
            raise ValueError("Beim belegten Härtefall keine Ersatzbuchung oder frei gewählte Gebühr erfassen.")
        amount=0
    else:
        if raw.get("replacement_id") or raw.get("replacement_reference"):
            raise ValueError("Eine delegierte Einzelfallherabsetzung benötigt ihren eigenen Entscheidungsnachweis.")
        amount=policies.cents(raw.get("new_amount",""))
    if not 0<=amount<current["draft"]["fee_cents"]:
        raise ValueError("Die Korrektur muss die bisherige Gebühr senken. Keine Erhöhung oder unveränderte Forderung.")
    paid=p.status=="paid"
    if amount and not paid:
        due=rules.when(raw.get("due_date") or "")
        if date.fromisoformat(due)<to_local(utcnow()).date():raise ValueError("Bitte eine aktuelle oder zukünftige belegte Fälligkeit wählen.")
        due_reason=policies.decision_text(raw.get("due_reason"),200,"Belegte Fälligkeit")
    else:
        if raw.get("due_date") or raw.get("due_reason"):raise ValueError("Ohne neue Forderung keine Fälligkeit angeben.")
        due=due_reason=""
    state={"v":1,"booking_id":b.id,"decision_digest":current["digest"],"policy_digest":cancel.digest(original),
            "old_payment_id":p.id,"old_payment_ref":p.ref,"old_fee_cents":p.amount_cents,"new_fee_cents":amount,
            "paid_cents":p.amount_cents if paid else 0,"refund_cents":p.amount_cents-amount if paid else 0,
            "paid_at":p.paid_at.isoformat() if paid else "","payment_method":p.method if paid else "",
            "provider_capture":p.paypal_capture_id if paid and p.method=="paypal" else "",
            "currency":p.currency if paid else "",
            "rule":rule,"authority":authority,"reference":ref,"reason":reason,"replacement":replacement,
            "due_date":due,"due_reason":due_reason,"actor_id":actor.id,"payer_name":b.name,"payer_email":b.email}
    return state,cancel.digest(state)


def _stop_old_mail(db,p):
    token=pay.link(p)
    for n in db.scalars(select(Notification).where(Notification.kind.in_(("pay_request","pay_reminder","pay_remind")),
                  Notification.status=="pending",Notification.to_addr==p.payer_email)):
        if token in n.body or re.search(r"(?<![\w-])"+re.escape(p.ref)+r"(?![\w-])",n.body):
            n.status="failed";n.error="Absagegebühr nachträglich berichtigt, alte Zahlungsaufforderung aufgehoben."


def settle(db,b,actor,raw,expected,*,written_paths=None):
    state,revision=preview(db,b,actor,raw)
    if revision!=expected:raise ValueError("Der Prüfstand hat sich geändert. Bitte erneut prüfen.")
    original,current,p=context(db,b,actor)
    paid=p.status=="paid"
    if not paid and not pay.cancel(db,p,actor.name,"Belegte Absageberichtigung",fire=False,reviewed_cancellation_correction=True):
        raise ValueError("Die Forderung hat sich geändert. Bitte den Kassenstand abgleichen.")
    _stop_old_mail(db,p)
    amount=state["new_fee_cents"];new=None
    if amount and not paid:
        new=pay.create(db,kind="resource_cancellation",subject_id=b.id,purpose=f"Berichtigte Absagegebühr {b.ref}",
            lines=[{"label":"Berichtigte Absagegebühr","qty":1,"unit_cents":amount}],
            payer_name=b.name,payer_email=b.email,methods=p.methods,cost_center=original["cost_center"],back_url=f"/r/b/{b.token}",due_days=0)
        new.due_at=datetime.combine(date.fromisoformat(state["due_date"]),time(23,59,59),LOCAL_TZ).astimezone(timezone.utc).replace(tzinfo=None)
    draft=dict(current["draft"],fee_cents=amount,new_due_cents=0 if paid else amount,due_date=state["due_date"],
          fees=[{"label":"Berichtigte Absagegebühr","cents":amount,"source_locator":state["rule"]["source_locator"]}] if amount else [])
    if paid:
        draft.update(retained_cents=amount,refund_plan=[{"payment_id":p.id,"payment_ref":p.ref,
            "amount_cents":state["refund_cents"],"method":p.method,"baseline_refunded":0,"expected_refunded":state["refund_cents"]}])
    effective={"draft":draft,"revision":cancel.digest(draft),"at":utcnow().isoformat(),"by":actor.name,
               "reason":state["reason"],"payment_id":new.id if new else None,"payment_ref":new.ref if new else ""}
    effective["digest"]=cancel.digest(effective)
    entry={"previous_digest":current["digest"],"old_payment_id":p.id,"old_payment_ref":p.ref,"draft":state,
           "revision":revision,"decision":effective,"at":effective["at"],"actor_id":actor.id}
    entry["digest"]=cancel.digest(entry)
    record=json.loads(b.cancellation_record_json)
    record.setdefault("corrections",[]).append(entry)
    b.cancellation_record_json=cancel.encode(record)
    if cancel.decision_of(b)!=effective:raise ValueError("Der neue Berichtigungsnachweis ist nicht eindeutig.")
    rs._note(b,f"Absagegebühr berichtigt: {pay.money(p.amount_cents)} → {pay.money(amount)} · {TITLES[state['rule']['kind']]} ({state['reference']}).")
    queued=bool(new and pay.request_payment(db,new))
    corrected=bool(b.email and notify.enqueue(db,b.email, f"Berichtigung der Absagegebühr {b.ref}",
         f"Guten Tag {b.name},\n\n" + (f"Die Zahlung {p.ref} bleibt dokumentiert. " if paid else f"Die frühere Zahlungsaufforderung {p.ref} wurde aufgehoben. ")
         + f"Die berichtigte Absagegebühr beträgt {pay.money(amount)}. "
         + (f"Die neue Zahlungsreferenz lautet {new.ref}." if new else f"Eine Erstattung von {pay.money(state['refund_cents'])} wird gesondert abgewickelt; den aktuellen Stand findest du im Buchungsvorgang." if paid else "Es besteht keine offene Absagegebühr."),
        "res_cancellation_correction",guard={"type":"resource_cancellation_correction","booking_id":b.id,"decision_digest":effective["digest"]}))
    dms_record=rs.sync_dms(db,b)
    if dms_record:
        from . import dms
        db.flush()
        dms._store(dms_record,f"Berichtigung Absagefestsetzung {b.ref}.pdf",pdf(b,entry),"dokument",actor.name,state["reference"],"application/pdf",written_paths=written_paths)
    return entry,queued,corrected


def pdf(b,entry):
    from io import BytesIO
    from xml.sax.saxutils import escape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate,Paragraph
    s=getSampleStyleSheet();buf=BytesIO();doc=SimpleDocTemplate(buf,leftMargin=20*mm,rightMargin=20*mm)
    def P(text,style="Normal"):return Paragraph(escape(str(text)),s[style])
    a=entry["draft"];d=entry["decision"]
    lines=[P("Berichtigung einer Absagefestsetzung","Title"),P(f"{b.ref} · {b.resource.name} · {rs.when_text(b)}"),
        P(TITLES[a["rule"]["kind"]],"Heading2"),P(f"Fundstelle: {a['rule']['source_locator']} · {a['authority']}"),
        P(a["rule"]["terms"]),P(f"Nachweis {a['reference']} · {a['reason']}"),
        P(f"Bisherige Gebühr: {pay.money(a['old_fee_cents'])} · {'vereinnahmte Zahlung' if a.get('paid_cents') else 'aufgehobene Forderung'} {a['old_payment_ref']}"),
        P(f"Berichtigter Betrag: {pay.money(a['new_fee_cents'])}","Heading2")]
    if a["replacement"]:lines.append(P(f"Nachvermietungsnachweis: {a['replacement'].get('reference') or a['replacement'].get('external_reference')}"))
    if d["payment_ref"]:lines.append(P(f"Neue Forderung {d['payment_ref']} · fällig {a['due_date']} · {a['due_reason']}"))
    elif a.get("paid_cents"):lines.append(P(f"Vereinnahmt {pay.money(a['paid_cents'])}; Erstattung {pay.money(a['refund_cents'])} noch gesondert abzuwickeln. Keine Auszahlung behauptet."))
    else:lines.append(P("Keine offene Absagegebühr. Keine Auszahlung oder Erstattung behauptet."))
    doc.build(lines);return buf.getvalue()
