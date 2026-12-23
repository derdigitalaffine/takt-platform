"""Separate, source-backed post-use settlement of deferred resource extras.

The booking keeps its original quoted sum and deposit. Each extra is assessed
once, with a sealed obligation, evidence reference, explicit amount and due
date. Payment records use a separate kind and never expire the booking.
"""
import json
import re
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256

from . import payments as pay, resource_price_rules as rules, resource_rule_policies as policies, resources as rs
from .db import LOCAL_TZ, Payment, User, to_local, utcnow


def digest(value):
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def encode(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True)


def initialize(b,actor):
    obligations=rs.deferred_extras_of(b)
    if not obligations:
        return
    if b.actual_settlement_json not in ("","{}"):
        raise ValueError("Die Istkostenverpflichtungen sind bereits dokumentiert.")
    record={"v":1,"booking_id":b.id,"obligations_digest":digest(obligations),
            "actor_id":actor.id,"at":utcnow().isoformat(),
            "methods":b.resource.pay_methods or "transfer","cost_center":b.resource.cost_center}
    history={"seal":record,"seal_digest":digest(record),"entries":[]}
    b.actual_settlement_json=encode(history|{"history_digest":digest(history)})


def sealed(b):
    try:
        raw=json.loads(b.actual_settlement_json)
        if (type(raw) is not dict or set(raw)!={"seal","seal_digest","entries","history_digest"}
                or raw["history_digest"]!=digest({k:v for k,v in raw.items() if k!="history_digest"})):
            raise ValueError
        seal=raw["seal"]
        if (type(seal) is not dict or set(seal)!={"v","booking_id","obligations_digest","actor_id","at","methods","cost_center"}
                or seal["v"]!=1 or seal["booking_id"]!=b.id or raw["seal_digest"]!=digest(seal)
                or seal["obligations_digest"]!=digest(rs.deferred_extras_of(b))
                or type(raw["entries"]) is not list):
            raise ValueError
        seen=set()
        items={row["extra_id"]:row for row in rs.deferred_extras_of(b)}
        keys={"extra_id","amount_cents","assessment","revision","at","payment_id","payment_ref","digest"}
        for row in raw["entries"]:
            if (type(row) is not dict or set(row) not in (keys,keys|{"monthly_billed"})
                    or row["digest"]!=digest({k:v for k,v in row.items() if k!="digest"})
                    or type(row["extra_id"]) is not int or row["extra_id"] in seen or row["extra_id"] not in items
                    or type(row["amount_cents"]) is not int or not 0<=row["amount_cents"]<=pay.MAX_CENTS):
                raise ValueError
            assessment=row["assessment"]
            if (row["revision"]!=digest(assessment) or assessment["booking_id"]!=b.id
                    or assessment["extra_id"]!=row["extra_id"] or assessment["amount_cents"]!=row["amount_cents"]
                    or assessment["obligation_digest"]!=digest(items[row["extra_id"]]) or assessment["seal_digest"]!=raw["seal_digest"]):
                raise ValueError
            monthly=assessment.get("collection")=="monthly"
            has_payment=type(row["payment_id"]) is int and row["payment_id"]>0 and bool(row["payment_ref"])
            if monthly:
                link=row.get("monthly_billed")
                m=assessment.get("monthly")
                if (row["amount_cents"]<=0 or type(m) is not dict or set(m)!={"club_id","month","cost_center"}
                    or type(m["club_id"]) is not int or m["club_id"]!=b.club_id or not isinstance(m["month"],str)
                    or not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])",m["month"]) or type(m["cost_center"]) is not str):
                    raise ValueError
                if link is not None:
                    if (type(link) is not dict or set(link)!={"batch_id","actor_id","at"} or not has_payment
                        or type(link["batch_id"]) is not int or type(link["actor_id"]) is not int
                        or type(link["at"]) is not str):raise ValueError
                elif row["payment_id"] is not None or row["payment_ref"]:raise ValueError
            elif "monthly_billed" in row or (row["amount_cents"] and not has_payment) or (
                    not row["amount_cents"] and (row["payment_id"] is not None or row["payment_ref"])):
                raise ValueError
            seen.add(row["extra_id"])
        return raw
    except (ValueError,TypeError,KeyError,AttributeError):
        raise ValueError("Die Istkostenverpflichtung oder ihre Historie ist nicht mehr eindeutig.") from None


def records(b):
    if not rs.deferred_extras_of(b):
        return []
    try:
        return sealed(b)["entries"]
    except ValueError:
        return []


def open_extras(b):
    if b.status in ("rejected","cancelled","expired",rs.PRICE_DISCARDED,rs.INDIVIDUAL_WITHDRAWN):
        return []
    done={row["extra_id"] for row in records(b)}
    return [row for row in rs.deferred_extras_of(b) if row["extra_id"] not in done]


def pending_monthly(b):
    return [row for row in records(b) if row["assessment"].get("collection")=="monthly" and not row["payment_id"]]


def payment_for(db,b,row):
    if row["assessment"].get("collection")=="monthly":
        from . import resource_club_actual
        return resource_club_actual.payment_for(db,b,row)
    pid=row.get("payment_id")
    if type(pid) is not int or pid<1:
        return None
    p=db.get(Payment,pid)
    if p is None or p.kind!="resource_actual" or p.subject_id!=b.id or p.amount_cents!=row.get("amount_cents") or p.ref!=row.get("payment_ref"):
        return None
    return p


def rows_for_view(db,b):
    return [row|{"payment":payment_for(db,b,row)} for row in records(b)]


def _reading(raw):
    raw=str(raw or "").strip().replace(",",".")
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,3})?",raw):
        raise ValueError("Bitte einen nichtnegativen Zählerstand mit höchstens drei Nachkommastellen eingeben.")
    whole,_,frac=raw.partition(".")
    return int(whole)*1000+int(frac.ljust(3,"0"))


def quantity_text(milli):
    return f"{milli//1000},{milli%1000:03d}".rstrip("0").rstrip(",")


def context(db,b,extra_id,actor):
    if (b.status!="confirmed" or b.ends_at>utcnow() or b.group_ref or b.series_id or b.billing not in ("","invoice","monthly") or not rs.valid_rule_club_billing(b)
            or b.pricing_basis not in ("rules","native_rules") or not actor.active or rs.level(db,actor,b.resource)<3):
        raise ValueError("Istkosten können erst nach Ende einer bestätigten Einzelbuchung durch die zuständige Verwaltung festgesetzt werden.")
    history=sealed(b)
    if db.get(User,history["seal"]["actor_id"]) is None:
        raise ValueError("Die ursprüngliche Bestätigung ist nicht mehr nachvollziehbar.")
    from sqlalchemy import select
    existing=db.scalars(select(Payment).where(Payment.kind=="resource_actual",Payment.subject_id==b.id)).all()
    recorded_ids={row["payment_id"] for row in history["entries"] if row["payment_id"] and row["assessment"].get("collection")!="monthly"}
    if ({p.id for p in existing}!=recorded_ids or any(row["payment_id"] and payment_for(db,b,row) is None for row in history["entries"])):
        raise ValueError("Die bereits vorhandenen Istkostenforderungen lassen sich nicht eindeutig zuordnen.")
    if any(row["extra_id"]==extra_id for row in history["entries"]):
        raise ValueError("Diese Istkostenposition wurde bereits festgesetzt.")
    item=next((x for x in rs.deferred_extras_of(b) if x["extra_id"]==extra_id),None)
    if not item or not item.get("sources"):
        raise ValueError("Keine belegte offene Istkostenposition gefunden.")
    actual=policies.canonical_actual(item["actual"])
    sources=rules.source_choices(db,b.resource)
    for source in item["sources"]:
        found=sources.get(f'{source["law_id"]}:{source["source_anchor"] or ""}')
        if not found or rules.fingerprint(found[0])!=source["source_digest"]:
            raise ValueError("Die ursprüngliche Rechtsgrundlage wurde geändert. Bitte fachlich klären.")
    return history,item,actual


TICKET_ROWS=8
TICKET_FIELDS={f"ticket_{key}_{i}" for key in ("qty","price") for i in range(1,TICKET_ROWS+1)}


def ticket_actual(actual,raw):
    groups=[]
    seen=set()
    for i in range(1,TICKET_ROWS+1):
        qty=str(raw.get(f"ticket_qty_{i}") or "").strip()
        price=str(raw.get(f"ticket_price_{i}") or "").strip()
        if not (qty or price):
            continue
        if not re.fullmatch(r"[1-9][0-9]{0,5}",qty) or int(qty)>100000:
            raise ValueError("Bitte eine gültige positive Anzahl tatsächlicher Eintritte je Gruppe angeben.")
        cents=policies.cents(price)
        if cents in seen:
            raise ValueError("Bitte jede Eintrittspreisgruppe nur einmal erfassen.")
        seen.add(cents)
        per_person=0 if cents==0 and not actual["count_free"] else max(actual["minimum_cents"],(cents*actual["percent"]+50)//100)
        groups.append({"qty":int(qty),"price_cents":cents,"per_person_cents":per_person,"amount_cents":int(qty)*per_person})
    if not groups and raw.get("zero_confirm")!="1":
        raise ValueError("Bitte die tatsächlichen Eintritte oder ausdrücklich den belegten Nullfall angeben.")
    if sum(g["qty"] for g in groups)>100000:
        raise ValueError("Die tatsächliche Eintrittszahl überschreitet die darstellbare Menge.")
    groups.sort(key=lambda g:g["price_cents"])
    return {"groups":groups,"visitors":sum(g["qty"] for g in groups)},sum(g["amount_cents"] for g in groups)


def preview(db,b,extra_id,actor,raw):
    history,item,actual=context(db,b,extra_id,actor)
    reference=policies.decision_text(raw.get("reference"),200,"Nachweis / Aktenzeichen")
    reason=policies.decision_text(raw.get("reason"),500,"Begründung")
    if actual["method"]!="tickets" and any(raw.get(k) for k in TICKET_FIELDS):
        raise ValueError("Eintrittszahlen sind nur bei einer Eintrittspreisregel zulässig.")
    if actual["method"]=="invoice":
        amount=policies.cents(str(raw.get("amount") or ""))
        if raw.get("reading_start") or raw.get("reading_end"):
            raise ValueError("Bei Rechnungsaufwand bitte keinen Zählerstand erfassen.")
        basis={"invoice_cents":amount}
    elif actual["method"]=="meter":
        if raw.get("amount"):
            raise ValueError("Der Betrag wird aus den Zählerständen berechnet.")
        first,last=_reading(raw.get("reading_start")),_reading(raw.get("reading_end"))
        if last<first:
            raise ValueError("Der Endstand darf nicht unter dem Anfangsstand liegen.")
        consumed=last-first
        amount=(consumed*actual["rate_cents"]+500)//1000
        basis={"start_milli":first,"end_milli":last,"consumed_milli":consumed}
    else:
        if raw.get("amount") or raw.get("reading_start") or raw.get("reading_end"):
            raise ValueError("Der Betrag wird ausschließlich aus den tatsächlichen Eintritten berechnet.")
        basis,amount=ticket_actual(actual,raw)
    if not 0<=amount<=pay.MAX_CENTS:
        raise ValueError("Die Istkosten überschreiten den zulässigen Zahlungsbetrag.")
    if amount==0:
        if raw.get("zero_confirm")!="1" or raw.get("due_date") or raw.get("due_reason"):
            raise ValueError("Bitte einen tatsächlichen Nullbetrag ausdrücklich belegen; keine Fälligkeit angeben.")
        due, due_reason="",""
    else:
        if raw.get("zero_confirm")=="1":
            raise ValueError("Ein positiver Betrag ist kein Nullfall.")
        due=rules.when(str(raw.get("due_date") or ""))
        if date.fromisoformat(due)<to_local(utcnow()).date():
            raise ValueError("Bitte eine aktuelle oder zukünftige Fälligkeit erfassen.")
        due_reason=policies.decision_text(raw.get("due_reason"),200,"Grundlage der Fälligkeit")
    collection=raw.get("collection") or ""
    month=raw.get("billing_month") or ""
    monthly=None
    if b.billing=="monthly" and amount:
        if collection not in ("separate","monthly"):
            raise ValueError("Bitte ausdrücklich zwischen separater Forderung und Sammelzusatzrechnung wählen.")
        if collection=="monthly":
            from . import res_clubs
            if res_clubs.month_range(month) is None or month<to_local(b.ends_at-timedelta(microseconds=1)).strftime("%Y-%m") or month>to_local(utcnow()).strftime("%Y-%m"):
                raise ValueError("Bitte den belegten Abrechnungsmonat zwischen Nutzungsende und aktuellem Monat angeben.")
            club=b.club
            if not club or club.pending or b.email!=club.email or "transfer" not in history["seal"]["methods"].split(","):
                raise ValueError("Vereinskonto und Abrechnung per Überweisung müssen eindeutig belegt sein.")
            monthly={"club_id":club.id,"month":month,"cost_center":history["seal"]["cost_center"]}
        elif month:
            raise ValueError("Der Abrechnungsmonat ist nur bei einer Sammelzusatzrechnung anzugeben.")
    elif collection=="monthly" or month:
        raise ValueError("Nur positive Istkosten einer bestätigten Sammelrechnungsbuchung können gruppiert werden.")
    elif collection not in ("","separate"):
        raise ValueError("Ungültige Abrechnungsart.")
    record={"v":1,"booking_id":b.id,"extra_id":extra_id,"obligation_digest":digest(item),"seal_digest":history["seal_digest"],
            "basis":basis,"amount_cents":amount,"actor_id":actor.id,"reference":reference,"reason":reason,
            "due_date":due,"due_reason":due_reason,"payer_name":b.name,"payer_email":b.email}
    if monthly:
        record.update(collection="monthly",monthly=monthly,payer_name=b.club.name,payer_email=b.club.email)
    return record,digest(record),item


def settle(db,b,extra_id,actor,raw,expected,*,written_paths=None):
    draft,revision,item=preview(db,b,extra_id,actor,raw)
    if revision!=expected:
        raise ValueError("Der Prüfstand hat sich geändert. Bitte erneut prüfen.")
    history=sealed(b)
    amount=draft["amount_cents"]
    payment=None
    if amount and draft.get("collection")!="monthly":
        payment=pay.create(db,kind="resource_actual",subject_id=b.id,purpose=f"Istkosten {b.ref}: {item['name']}",
            lines=[{"label":item["name"],"qty":1,"unit_cents":amount}],payer_name=b.name,payer_email=b.email,
            methods=history["seal"]["methods"],cost_center=history["seal"]["cost_center"],back_url=f"/r/b/{b.token}")
        payment.due_at=datetime.combine(date.fromisoformat(draft["due_date"]),time(23,59,59),LOCAL_TZ).astimezone(timezone.utc).replace(tzinfo=None)
    entry={"extra_id":extra_id,"amount_cents":amount,"assessment":draft,"revision":revision,"at":utcnow().isoformat(),
           "payment_id":payment.id if payment else None,"payment_ref":payment.ref if payment else ""}
    entry["digest"]=digest(entry)
    history["entries"].append(entry)
    history["history_digest"]=digest({k:v for k,v in history.items() if k!="history_digest"})
    b.actual_settlement_json=encode(history)
    rs._note(b,f"Istkosten {item['name']}: {pay.money(amount)} festgesetzt ({draft['reference']})."+(" Sammelzusatzrechnung vorgemerkt." if draft.get("collection")=="monthly" else ""))
    notified=bool(payment and pay.request_payment(db,payment))
    record=rs.sync_dms(db,b)
    if record is not None:
        from . import dms
        db.flush()
        dms._store(record,f"Istkostenfestsetzung {b.ref} - {item['name']}.pdf",assessment_pdf(b,item,entry,actor),
                  "dokument",actor.name,draft["reference"],"application/pdf",written_paths=written_paths)
    return entry,notified


def related_booking(db,p):
    from .db import ResourceBooking
    b=db.get(ResourceBooking,p.subject_id) if p.subject_id else None
    if b is None or not any(payment_for(db,b,row) is p for row in records(b)):
        return None
    return b


def assessment_pdf(b,item,entry,actor):
    from io import BytesIO
    from xml.sax.saxutils import escape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer
    styles=getSampleStyleSheet()
    buf=BytesIO()
    doc=SimpleDocTemplate(buf,leftMargin=20*mm,rightMargin=20*mm,topMargin=20*mm,bottomMargin=20*mm,
                          title=f"Istkostenfestsetzung {b.ref}")
    def P(text,style="Normal"):
        return Paragraph(escape(str(text)),styles[style])
    a=entry["assessment"]
    lines=[P("Istkostenfestsetzung","Title"),P(f"Buchung {b.ref} · {b.resource.name}"),P(rs.when_text(b)),P(b.name),
           Spacer(1,4*mm),P(item["name"],"Heading2"),P(rs.deferred_extra_text(item))]
    if item["actual"]["method"]=="meter":
        basis=a["basis"]
        lines.append(P(f"Zählerstand {quantity_text(basis['start_milli'])} bis {quantity_text(basis['end_milli'])}; Verbrauch {quantity_text(basis['consumed_milli'])} {item['actual']['unit']}"))
    elif item["actual"]["method"]=="tickets":
        for group in a["basis"]["groups"]:
            lines.append(P(f"{group['qty']} × Eintritt {pay.money(group['price_cents'])} · Gebühr je Person {pay.money(group['per_person_cents'])} = {pay.money(group['amount_cents'])}"))
        lines.append(P(f"Tatsächliche Eintritte: {a['basis']['visitors']}"))
    else:
        lines.append(P(f"Nachgewiesener Rechnungsaufwand: {pay.money(a['amount_cents'])}"))
    lines.extend([P(f"Nachweis/Aktenzeichen: {a['reference']}"),P(f"Begründung: {a['reason']}"),
                  P(f"Festgesetzter Betrag: {pay.money(entry['amount_cents'])}","Heading2")])
    if a["amount_cents"]:
        lines.append(P(f"Fälligkeit: {a['due_date']} · {a['due_reason']}"))
        if a.get("collection")=="monthly":
            lines.append(P(f"Zur Sammelzusatzrechnung {a['monthly']['month']} vorgemerkt. Zahlungsforderung erst nach gesonderter Abrechnung."))
        else:lines.append(P(f"Zahlungsreferenz: {entry['payment_ref']}"))
    else:
        lines.append(P("Nachgewiesener Nullbetrag; keine Zahlungsforderung."))
    lines.append(P(f"Festgesetzt durch {actor.name} · {to_local(utcnow()):%d.%m.%Y %H:%M}"))
    doc.build(lines)
    return buf.getvalue()
