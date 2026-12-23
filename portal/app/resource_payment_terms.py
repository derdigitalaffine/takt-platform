"""Source-defined payment due events. No payment is created from this module's policy or preview."""
import re
from datetime import datetime,timedelta,timezone
from .db import LOCAL_TZ,to_local,utcnow

COMPONENTS=("rent","deposit")
TRIGGERS={
    "demand":"Dokumentierte Zahlungsanforderung",
    "signature":"Dokumentierte Vertragsunterzeichnung",
    "before_start":"Nutzungsbeginn / belegte Frist davor",
}
FORM_KEYS={f"payment_{part}_{key}" for part in COMPONENTS for key in ("trigger","days","locator")}|{"payment_deposit_effective"}


def canonical(raw):
    """An absent component is not a zero amount or a due date."""
    if type(raw) is not dict or set(raw)!={"rent","deposit","deposit_effectiveness"} or type(raw["deposit_effectiveness"]) is not bool:
        raise ValueError("Unvollständige Fälligkeitsregel.")
    result={"rent":None,"deposit":None,"deposit_effectiveness":raw["deposit_effectiveness"]}
    for part in COMPONENTS:
        row=raw[part]
        if row is None:continue
        if type(row) is not dict or set(row)!={"trigger","days","source_locator"} or not isinstance(row["trigger"],str) or row["trigger"] not in TRIGGERS or type(row["days"]) is not int or not 0<=row["days"]<=365 or not isinstance(row["source_locator"],str):
            raise ValueError("Bitte den Fälligkeitsauslöser, die belegte Frist und Fundstelle ausdrücklich festlegen.")
        loc=" ".join(row["source_locator"].split())
        if not 1<=len(loc)<=160:raise ValueError("Eine konkrete Fälligkeitsfundstelle ist erforderlich.")
        result[part]=dict(row,source_locator=loc)
    if not any(result[p] for p in COMPONENTS) or result["deposit_effectiveness"] and result["deposit"] is None:
        raise ValueError("Die Fälligkeitsregel oder die Kautionsvoraussetzung ist nicht vollständig belegt.")
    return result


def from_form(data):
    values={}
    for part in COMPONENTS:
        trigger,days,loc=(str(data.get(f"payment_{part}_{key}") or "").strip() for key in ("trigger","days","locator"))
        if not any((trigger,days,loc)):
            values[part]=None;continue
        if not trigger or not re.fullmatch(r"[0-9]{1,3}",days) or not loc:
            raise ValueError("Bitte Auslöser, Frist (auch 0) und Fundstelle vollständig angeben.")
        values[part]={"trigger":trigger,"days":int(days),"source_locator":loc}
    effect=str(data.get("payment_deposit_effective") or "").strip()
    if effect not in ("","1"):raise ValueError("Ungültige Wirksamkeitsbedingung.")
    if not any(values.values()) and not effect:return None
    return canonical(values|{"deposit_effectiveness":effect=="1"})


def form_values(policy):
    if not policy:return {}
    policy=canonical(policy)
    result={"payment_deposit_effective":"1" if policy["deposit_effectiveness"] else ""}
    for part in COMPONENTS:
        row=policy[part]
        if row:
            result.update({f"payment_{part}_trigger":row["trigger"],f"payment_{part}_days":str(row["days"]),f"payment_{part}_locator":row["source_locator"]})
    return result


def utc_from_local(value):
    if not isinstance(value,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}",value):
        raise ValueError("Bitte Datum und Uhrzeit in Ortszeit vollständig dokumentieren.")
    try:
        wall=datetime.fromisoformat(value)
        if wall.replace(tzinfo=LOCAL_TZ,fold=0).utcoffset()!=wall.replace(tzinfo=LOCAL_TZ,fold=1).utcoffset():
            raise ValueError("Die Ortszeit ist wegen einer Zeitumstellung nicht eindeutig.")
        return wall.replace(tzinfo=LOCAL_TZ).astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError,OverflowError) as exc:
        raise ValueError("Datum oder Uhrzeit ist nicht eindeutig.") from exc


def due_instant(row,starts_at,event_at="",*,now=None):
    """Return a UTC due instant only from a recorded trigger or the actual start.
    Local calendar-day offsets preserve the stated wall time, not an arbitrary
    24-hour offset across a DST boundary. No future signature/demand is evidence.
    """
    if type(row) is not dict:raise ValueError("Für diesen Betrag fehlt die Fälligkeitsregel.")
    row=canonical({"rent":row,"deposit":None,"deposit_effectiveness":False})["rent"]
    now=now or utcnow()
    if row["trigger"]=="before_start":
        if event_at:raise ValueError("Diese Frist richtet sich ausschließlich nach dem vereinbarten Nutzungsbeginn.")
        if not isinstance(starts_at,datetime) or starts_at.tzinfo is not None:
            raise ValueError("Der Nutzungsbeginn ist nicht eindeutig.")
        instant=starts_at
        direction=-1
    else:
        instant=utc_from_local(event_at)
        if instant>now:raise ValueError("Ein zukünftiges Ereignis ist kein tatsächlicher Nachweis.")
        direction=1
    if row["days"]==0:return instant
    try:
        wall=to_local(instant).replace(tzinfo=None)+timedelta(days=direction*row["days"])
        if wall.replace(tzinfo=LOCAL_TZ,fold=0).utcoffset()!=wall.replace(tzinfo=LOCAL_TZ,fold=1).utcoffset():
            raise ValueError("Die belegte Fälligkeit liegt in einer nicht eindeutigen Zeitumstellung.")
        return wall.replace(tzinfo=LOCAL_TZ).astimezone(timezone.utc).replace(tzinfo=None)
    except (ValueError,OverflowError) as exc:
        raise ValueError("Die belegte Frist ist zeitlich nicht eindeutig.") from exc


def rule_text(row):
    if row is None:return "Fälligkeit nicht aus dieser Regel ableitbar."
    days=row["days"];trigger=row["trigger"]
    if trigger=="before_start":
        base=f"{days} Kalendertag(e) vor Nutzungsbeginn" if days else "Bis zum Nutzungsbeginn"
    else:
        event="Zahlungsanforderung" if trigger=="demand" else "Vertragsunterzeichnung"
        base=f"{days} Kalendertag(e) nach dokumentierter {event}" if days else f"Mit dokumentierter {event}"
    return base+" · "+row["source_locator"]


def digest(value):
    import json
    from hashlib import sha256
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def encode(value):
    import json
    return json.dumps(value,ensure_ascii=False,sort_keys=True)


def quote_snapshot(res,quote,policy,proof,club=None,periodic=None):
    """Amounts are known but no demand or legal trigger has occurred in this preview."""
    from . import payments as pay
    policy=canonical(policy)
    rent,deposit=quote["total"]-quote["deposit"],quote["deposit"]
    if not 0<=rent<=pay.MAX_CENTS or not 0<=deposit<=pay.MAX_CENTS:
        raise ValueError("Fälligkeit nur für einen eindeutig feststellbaren Betrag.")
    monthly=bool(club and club["billing"]=="monthly")
    if monthly and policy["rent"]:
        raise ValueError("Das laufende Nutzungsentgelt wird über die vereinbarte Sammelrechnung abgerechnet; bitte dafür keine Einzel-Fälligkeit erfassen.")
    if (rent and not monthly and not policy["rent"]) or (deposit and not policy["deposit"]):
        raise ValueError("Für jeden feststehenden Zahlungsbestandteil ist eine eigene Fälligkeitsregel nötig.")
    methods_set=set((res.pay_methods or "transfer").split(","))
    rent_methods="transfer" if club and club["billing"]=="invoice" else ",".join(m for m in ("paypal","transfer","cash","epaybl") if m in methods_set) or "transfer"
    allowed=[m for m in (res.deposit_methods or "cash").split(",") if m in ("paypal","transfer","cash")]
    deposit_methods=",".join(allowed if res.deposit_guest_choice else allowed[:1]) or "cash"
    snapshot={"policy":policy,"rent_cents":rent,"deposit_cents":deposit,
            "sources":[{key:d[key] for key in ("law_id","source_anchor","source_digest","day")} for d in proof],
            "rent_methods":rent_methods,"deposit_methods":deposit_methods,"cost_center":res.cost_center or ""}
    if monthly:snapshot["rent_collection"]="monthly"
    return snapshot


def has_terms(b):
    import json
    if getattr(b,"pricing_basis","legacy") not in ("rules","native_rules"):return False
    if b.payment_terms_record_json not in (None,"","{}"):return True
    try:
        data=json.loads(b.rule_inputs_json or "{}")
        return isinstance(data,dict) and "payment_terms" in data
    except (ValueError,TypeError):return False


def source_snapshot(b):
    import json
    try:
        inputs=json.loads(b.rule_inputs_json or "{}")
        value=inputs.get("payment_terms")
        if value is None:
            if b.payment_terms_record_json not in (None,"","{}"):raise ValueError
            return None
        keys={"policy","rent_cents","deposit_cents","sources","rent_methods","deposit_methods","cost_center"}
        if type(value) is not dict or set(value) not in (keys,keys|{"rent_collection"}):
            raise ValueError
        monthly=value.get("rent_collection")=="monthly"
        if "rent_collection" in value and not monthly or monthly!=(b.billing=="monthly"):
            raise ValueError
        if canonical(value["policy"])!=value["policy"] or type(value["rent_cents"]) is not int or type(value["deposit_cents"]) is not int or value["rent_cents"]!=b.total_cents-b.deposit_cents or value["deposit_cents"]!=b.deposit_cents:
            raise ValueError
        if any(not isinstance(value[k],str) for k in ("rent_methods","deposit_methods","cost_center")) or not value["rent_methods"] or not value["deposit_methods"]:
            raise ValueError
        if type(value["sources"]) is not list or not value["sources"] or any(type(x) is not dict or set(x)!={"law_id","source_anchor","source_digest","day"} for x in value["sources"]):
            raise ValueError
        if monthly and value["policy"]["rent"] or any(value[f"{p}_cents"] and not value["policy"][p] for p in COMPONENTS if p!="rent" or not monthly):
            raise ValueError
        return value
    except (ValueError,TypeError,AttributeError,KeyError):
        raise ValueError("Die belegte Fälligkeitsgrundlage ist nicht mehr eindeutig.") from None


def _check_sources(db,b,snapshot):
    from . import resource_price_rules as prices
    choices=prices.source_choices(db,b.resource)
    for source in snapshot["sources"]:
        found=choices.get(f'{source["law_id"]}:{source["source_anchor"] or ""}')
        if not found or prices.fingerprint(found[0])!=source["source_digest"]:
            raise ValueError("Die ursprüngliche Fälligkeitsgrundlage wurde geändert. Bitte fachlich klären.")


def initialize(db,b,actor):
    from . import resources as rs
    if not has_terms(b):return
    snapshot=source_snapshot(b)
    if not snapshot or b.payment_terms_record_json not in (None,"","{}") or b.payment_id or b.deposit_payment_id or b.billed_payment_id or b.group_ref:
        raise ValueError("Fälligkeitsfestsetzung benötigt einen eindeutigen, noch unberührten Einzelzahlungsstand.")
    _check_sources(db,b,snapshot)
    seal={"v":1,"booking_id":b.id,"actor_id":actor.id,"at":utcnow().isoformat(),
          "snapshot_digest":digest(snapshot),"lines_digest":digest(rs.lines_of(b)),"starts_at":b.starts_at.isoformat()}
    payload={"seal":seal,"seal_digest":digest(seal),"entries":[]}
    b.payment_terms_record_json=encode(payload|{"record_digest":digest(payload)})


def _payment_id(b,part):
    return b.payment_id if part=="rent" else b.deposit_payment_id


def claim_lines(b,part,amount):
    from . import resources as rs
    source=[{"label":"Kaution","cents":amount}] if part=="deposit" else [
        line for line in rs.lines_of(b) if line.get("kind")!="deposit" and not line.get("deferred_rent")]
    lines=[{"label":str(line["label"])[:200],"qty":1,"unit_cents":line["cents"],"cents":line["cents"]} for line in source]
    if sum(x["cents"] for x in lines)!=amount:
        raise ValueError("Die feststehenden Preispositionen stimmen nicht mit dem bestätigten Betrag überein.")
    return lines


def record(db,b):
    """Validate immutable policy, confirmed amounts and exact payment references."""
    import json
    from . import resources as rs
    from .db import Payment
    snap=source_snapshot(b)
    try:
        if snap is None:raise ValueError
        value=json.loads(b.payment_terms_record_json or "{}")
        if type(value) is not dict or set(value)!={"seal","seal_digest","entries","record_digest"}:
            raise ValueError
        payload={k:v for k,v in value.items() if k!="record_digest"}
        seal=value["seal"]
        if value["record_digest"]!=digest(payload) or value["seal_digest"]!=digest(seal) or type(seal) is not dict or set(seal)!={"v","booking_id","actor_id","at","snapshot_digest","lines_digest","starts_at"}:
            raise ValueError
        if seal["v"]!=1 or seal["booking_id"]!=b.id or seal["snapshot_digest"]!=digest(snap) or seal["lines_digest"]!=digest(rs.lines_of(b)) or seal["starts_at"]!=b.starts_at.isoformat():
            raise ValueError
        if type(value["entries"]) is not list or len(value["entries"])>2:raise ValueError
        seen=set()
        for entry in value["entries"]:
            if type(entry) is not dict or set(entry)!={"component","draft","revision","payment_id","payment_ref","at","digest"} or entry["digest"]!=digest({k:v for k,v in entry.items() if k!="digest"}):
                raise ValueError
            part=entry["component"];draft=entry["draft"]
            if part not in COMPONENTS or part=="rent" and snap.get("rent_collection")=="monthly" or part in seen or entry["revision"]!=digest(draft) or draft["booking_id"]!=b.id or draft["component"]!=part or draft["seal_digest"]!=value["seal_digest"] or draft["amount_cents"]!=snap[f"{part}_cents"] or not draft["amount_cents"]:
                raise ValueError
            if draft["policy"]!=snap["policy"][part] or datetime.fromisoformat(draft["due_at"])!=due_instant(draft["policy"],b.starts_at,draft["event_at"],now=datetime.fromisoformat(entry["at"])):
                raise ValueError
            p=db.get(Payment,entry["payment_id"])
            if not p or p.id!=_payment_id(b,part) or p.ref!=entry["payment_ref"] or p.subject_id!=b.id or p.kind!=("resource" if part=="rent" else "resource_deposit") or p.amount_cents!=draft["amount_cents"] or p.due_at is None or p.due_at.isoformat()!=draft["due_at"] or p.cost_center!=snap["cost_center"] or p.methods!=snap[f"{part}_methods"] or p.currency!="EUR":
                raise ValueError
            if p.payer_name!=draft["payer_name"][:255] or p.payer_email!=draft["payer_email"][:255] or p.deposit_cents!=(draft["amount_cents"] if part=="deposit" else 0) or json.loads(p.items_json)!=claim_lines(b,part,draft["amount_cents"]):
                raise ValueError
            seen.add(part)
        if any(bool(_payment_id(b,p))!=(p in seen) for p in COMPONENTS):
            raise ValueError
        return snap,value
    except (ValueError,TypeError,KeyError,AttributeError):
        raise ValueError("Die dokumentierte Fälligkeit oder ihre Forderung ist nicht mehr eindeutig.") from None


def context(db,b,part,actor):
    from . import resources as rs
    from .db import User
    if part not in COMPONENTS or b.status!="confirmed" or not actor.active or rs.level(db,actor,b.resource)<3 or b.group_ref or b.pricing_basis not in ("rules","native_rules"):
        raise ValueError("Nur die zuständige Verwaltung darf belegte Fälligkeit einer bestätigten Einzelbuchung festsetzen.")
    snap,history=record(db,b)
    if db.get(User,history["seal"]["actor_id"]) is None:
        raise ValueError("Die ursprüngliche Bestätigung ist nicht mehr nachvollziehbar.")
    if not snap[f"{part}_cents"] or not snap["policy"][part] or part=="rent" and snap.get("rent_collection")=="monthly":
        raise ValueError("Für diesen Bestandteil ist keine offene belegte Forderung vorhanden.")
    if any(row["component"]==part for row in history["entries"]):
        raise ValueError("Für diesen Bestandteil wurde bereits eine Zahlungsforderung festgesetzt.")
    _check_sources(db,b,snap)
    return snap,history,snap["policy"][part]


def preview(db,b,part,actor,raw):
    from .resource_rule_policies import decision_text
    snap,history,row=context(db,b,part,actor)
    reference=decision_text(raw.get("reference"),200,"Nachweis / Aktenzeichen")
    reason=decision_text(raw.get("reason"),500,"Begründung")
    event=str(raw.get("event_at") or "").strip()
    due=due_instant(row,b.starts_at,event)
    draft={"v":1,"booking_id":b.id,"component":part,"actor_id":actor.id,"policy":row,
           "seal_digest":history["seal_digest"],"amount_cents":snap[f"{part}_cents"],"due_at":due.isoformat(),
           "event_at":event,"reference":reference,"reason":reason,"payer_name":b.name,"payer_email":b.email}
    return draft,digest(draft)


def entry_for(db,b,part):
    if not has_terms(b) or b.payment_terms_record_json in (None,"","{}"):return None
    try:
        _,value=record(db,b)
        return next((e for e in value["entries"] if e["component"]==part),None)
    except ValueError:return None


def settle(db,b,part,actor,raw,revision,*,written_paths=None):
    from . import resources as rs,payments as pay
    snap,history,_=context(db,b,part,actor)
    draft,recomputed=preview(db,b,part,actor,raw)
    if revision!=recomputed:raise ValueError("Fälligkeit oder Buchung hat sich geändert. Bitte erneut prüfen.")
    lines=claim_lines(b,part,draft["amount_cents"])
    p=pay.create(db,kind="resource" if part=="rent" else "resource_deposit",subject_id=b.id,
        purpose=(f"Nutzung {b.ref}: {b.resource.name}" if part=="rent" else f"Kaution {b.ref}: {b.resource.name}"),
        lines=lines,payer_name=b.name,payer_email=b.email,methods=snap[f"{part}_methods"],cost_center=snap["cost_center"],
        due_days=0,back_url=f"/r/b/{b.token}",deposit_cents=draft["amount_cents"] if part=="deposit" else 0)
    p.due_at=datetime.fromisoformat(draft["due_at"])
    if part=="rent":b.payment_id=p.id
    else:b.deposit_payment_id=p.id
    entry={"component":part,"draft":draft,"revision":revision,"payment_id":p.id,"payment_ref":p.ref,"at":utcnow().isoformat()}
    payload={k:v for k,v in history.items() if k!="record_digest"}
    payload["entries"]=[*payload["entries"],entry|{"digest":digest(entry)}]
    b.payment_terms_record_json=encode(payload|{"record_digest":digest(payload)})
    db.flush()
    db.refresh(b,["payment" if part=="rent" else "deposit_payment"])
    record(db,b)
    rs._note(b,f"Fälligkeit {p.ref} durch {actor.name} dokumentiert; Forderung {p.ref} angelegt. Keine automatische Zahlung.")
    completed=entry|{"digest":digest(entry)}
    dms_record=rs.sync_dms(db,b)
    if dms_record is not None:
        from . import dms
        paths=written_paths if written_paths is not None else []
        start=len(paths)
        try:
            db.flush()
            dms._store(dms_record,f"Fälligkeitsnachweis {p.ref}.pdf",decision_pdf(b,completed,actor),"dokument",actor.name,
                       "Dokumentierte Fälligkeitsfestsetzung","application/pdf",written_paths=paths)
        except Exception as exc:
            for path in paths[start:]:path.unlink(missing_ok=True)
            raise ValueError("Der Fälligkeitsnachweis konnte nicht sicher abgelegt werden.") from exc
    return completed,p


def rows_for_view(db,b):
    """Public-safe status; internals only returned in the protected detail view."""
    if not has_terms(b):return [],False
    try:
        snap=source_snapshot(b)
        entries={}
        if b.status=="confirmed" or b.payment_terms_record_json not in (None,"","{}"):
            snap,value=record(db,b)
            entries={row["component"]:row for row in value["entries"]}
        rows=[]
        for part in COMPONENTS:
            amount=snap[f"{part}_cents"]
            if not amount or part=="rent" and snap.get("rent_collection")=="monthly":continue
            entry=entries.get(part)
            p=b.payment if part=="rent" else b.deposit_payment
            rows.append({"component":part,"label":("Zusätzlicher Buchungsbetrag" if b.periodic_agreement_id else "Nutzungsentgelt") if part=="rent" else "Kaution","amount_cents":amount,
                         "rule":rule_text(snap["policy"][part]),"documented":bool(entry),"due_at":p.due_at if p else None,
                         "status":p.status if p else "not_documented"})
        condition=bool(snap["policy"]["deposit_effectiveness"] and snap["deposit_cents"])
        return rows,condition
    except (ValueError,TypeError,KeyError):
        return [],False


def decision_pdf(b,entry,actor):
    from io import BytesIO
    from xml.sax.saxutils import escape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer
    from . import resources as rs,payments as pay
    styles=getSampleStyleSheet();buf=BytesIO()
    doc=SimpleDocTemplate(buf,leftMargin=20*mm,rightMargin=20*mm,topMargin=20*mm,bottomMargin=20*mm,
                          title=f"Fälligkeitsnachweis {entry['payment_ref']}")
    def P(text,style="Normal"):return Paragraph(escape(str(text)),styles[style])
    draft=entry["draft"]
    lines=[P("Fälligkeitsnachweis","Title"),P(f"Buchung {b.ref} · {b.resource.name}"),P(rs.when_text(b)),P(b.name),
           Spacer(1,4*mm),P(("Zusätzlicher Buchungsbetrag" if b.periodic_agreement_id else "Nutzungsentgelt") if entry["component"]=="rent" else "Kaution","Heading2"),
           P(rule_text(draft["policy"])),P(f"Feststehender Betrag: {pay.money(draft['amount_cents'])}"),
           P(f"Fälligkeit: {to_local(datetime.fromisoformat(draft['due_at'])):%d.%m.%Y %H:%M} Uhr"),
           P(f"Zahlungsreferenz: {entry['payment_ref']}")]
    if draft["event_at"]:lines.append(P(f"Dokumentiertes Ereignis: {draft['event_at'].replace('T',' ')} Uhr"))
    lines.extend([P(f"Nachweis / Aktenzeichen: {draft['reference']}"),P(f"Begründung: {draft['reason']}"),
                  P(f"Festgesetzt durch {actor.name} · {to_local(datetime.fromisoformat(entry['at'])):%d.%m.%Y %H:%M Uhr}"),
                  P("Dieser Nachweis dokumentiert die Fälligkeit und angelegte Forderung, nicht den Zahlungseingang oder eine rechtliche Wirksamkeit.")])
    doc.build(lines);return buf.getvalue()


def protected_claim(db,p):
    from .db import ResourceBooking
    from sqlalchemy import or_,select
    if getattr(p,"kind","") not in ("resource","resource_deposit"):return False
    b=db.get(ResourceBooking,p.subject_id) if p.subject_id else None
    if b and has_terms(b):return True
    if b and p.id and p.id in (b.payment_id,b.deposit_payment_id):return False
    # A lost/mismatched subject reference must not turn a source-based
    # obligation back into an unguarded legacy payment.
    return bool(p.id and any(has_terms(row) for row in db.scalars(select(ResourceBooking).where(
        or_(ResourceBooking.payment_id==p.id,ResourceBooking.deposit_payment_id==p.id)))))


def claim_valid(db,p):
    from .db import ResourceBooking
    if not protected_claim(db,p):return True
    b=db.get(ResourceBooking,p.subject_id) if p.subject_id else None
    if b is None:return False
    part="rent" if p.kind=="resource" else "deposit"
    try:
        _,history=record(db,b)
        return any(e["component"]==part and e["payment_id"]==p.id and e["payment_ref"]==p.ref for e in history["entries"])
    except ValueError:return False


def has_expected_claims(b):
    if not has_terms(b):return False
    try:
        snap=source_snapshot(b)
        return bool(snap["deposit_cents"] or snap["rent_cents"] and snap.get("rent_collection")!="monthly")
    except ValueError:return True


def view_error(db,b,rows):
    if not has_terms(b):return False
    try:
        if b.status=="confirmed" or b.payment_terms_record_json not in (None,"","{}"):
            record(db,b)
        else:
            source_snapshot(b)
        return has_expected_claims(b) and not rows
    except ValueError:return True


def notification_contact_current(db,p):
    """A contact correction never rewrites an already issued legal payer."""
    from .db import ResourceBooking
    if not protected_claim(db,p):return True
    b=db.get(ResourceBooking,p.subject_id) if p.subject_id else None
    return bool(b and b.email.casefold()==p.payer_email.casefold() and claim_valid(db,p))
