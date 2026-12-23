"""One reviewed period assessment per verified usage contract and calendar period."""
import json,re
from datetime import datetime,date,time,timedelta,timezone
from io import BytesIO
from xml.sax.saxutils import escape
from sqlalchemy import ForeignKey,UniqueConstraint,select
from sqlalchemy.orm import Mapped,mapped_column
from .db import Base,Resource,ResourceClub,Payment,DmsArea,DmsRecord,LOCAL_TZ,to_local,utcnow
from . import resource_periodic_agreements as agreements,resources as rs,payments as pay,resource_rule_policies as policies,dms


class ResourcePeriodicAssessment(Base):
    __tablename__="resource_periodic_assessments"
    __table_args__=(UniqueConstraint("agreement_id","period_start"),)
    id:Mapped[int]=mapped_column(primary_key=True)
    agreement_id:Mapped[int]=mapped_column(ForeignKey("resource_periodic_agreements.id"),index=True)
    period_start:Mapped[date]
    assessment_json:Mapped[str]
    assessment_digest:Mapped[str]
    payment_id:Mapped[int|None]=mapped_column(ForeignKey("payments.id"),nullable=True,unique=True)
    payment_ref:Mapped[str]
    dms_record_id:Mapped[int|None]=mapped_column(ForeignKey("dms_records.id",ondelete="SET NULL"),nullable=True)
    pdf_sha256:Mapped[str]
    created_at:Mapped[datetime]=mapped_column(default=utcnow)


def context(db,agreement,actor):
    res=db.get(Resource,agreement.resource_id)
    if not res or not actor.active or rs.level(db,actor,res)<3:
        raise ValueError("Keine Berechtigung für diesen Nutzungsvertrag.")
    state=agreements.current_snapshot(db,agreement)
    club=db.get(ResourceClub,agreement.club_id)
    return state,res,club


def archive_area(db,res,actor):
    area=db.get(DmsArea,res.dms_area_id) if res.dms_area_id else None
    if not dms.enabled(db) or area is None or dms.levels(db,actor).get(area.id,0)<dms.WRITE:
        return None
    return area


def preview(db,agreement,actor,raw):
    state,res,club=context(db,agreement,actor)
    p=state["policy"]
    first=agreements.exact_date(raw.get("period_start"))
    _,until=agreements.period_bounds(first,p["unit"])
    if first<agreement.starts_on or until>agreement.ends_before:
        raise ValueError("Die vollständige Abrechnungsperiode muss im bestätigten Nutzungsvertrag liegen.")
    if db.scalar(select(ResourcePeriodicAssessment.id).where(ResourcePeriodicAssessment.agreement_id==agreement.id,
                                                              ResourcePeriodicAssessment.period_start==first)):
        raise ValueError("Diese Abrechnungsperiode wurde bereits festgesetzt.")
    if raw.get("complete")!="1":
        raise ValueError("Bitte die vollständige Abrechnungsgrundlage ausdrücklich bestätigen.")
    now=to_local(utcnow()).date()
    if first>now:
        raise ValueError("Eine noch nicht begonnene Abrechnungsperiode wird nicht automatisch festgesetzt.")
    credit_text=raw.get("credit_days") or ""
    if len(credit_text)>5000:raise ValueError("Zu viele Abzugstage für eine einzelne Kalenderperiode.")
    dates=[agreements.exact_date(line.strip()) for line in credit_text.splitlines() if line.strip()]
    if p["credit_cents"] is not None and until>now:
        raise ValueError("Tagesabzüge können erst nach Abschluss der Abrechnungsperiode vollständig festgestellt werden.")
    result=agreements.period_fee(p,first,dates)
    report={}
    if "report_days" in p:
        deadline=until-timedelta(days=1)+timedelta(days=p["report_days"])
        actual=agreements.exact_date(raw.get("report_received"))
        if not until<=actual<=now:
            raise ValueError("Die tatsächliche Meldung muss nach Abschluss der Periode und spätestens heute eingegangen sein.")
        report={"deadline":deadline.isoformat(),"received":actual.isoformat(),"late":actual>deadline,
                "reference":policies.decision_text(raw.get("report_reference"),500,"Meldungsnachweis"),
                "source_locator":p["report_locator"]}
        if raw.get("report_confirm")!="1":
            raise ValueError("Bitte die tatsächliche vollständige Meldung ausdrücklich bestätigen.")
        if report["late"]:
            report["late_reason"]=policies.decision_text(raw.get("report_late_reason"),500,"Geprüfte Folgen der verspäteten Meldung")
        elif raw.get("report_late_reason"):
            raise ValueError("Bei fristgerechter Meldung keine Verspätungsentscheidung erfassen.")
    elif any(raw.get(k) for k in ("report_received","report_reference","report_confirm","report_late_reason")):
        raise ValueError("Für diese Preisregel ist keine gesonderte Meldefrist belegt.")
    reference=policies.decision_text(raw.get("reference"),500,"Abrechnungs- und Nachweisreferenz")
    reason=policies.decision_text(raw.get("reason"),500,"Begründung und vollständige Abzugstage")
    if result["amount_cents"]>pay.MAX_CENTS:
        raise ValueError("Der Betrag überschreitet die zulässige Zahlungsobergrenze.")
    if result["amount_cents"]==0:
        if raw.get("zero_confirm")!="1" or raw.get("due_date") or raw.get("due_reason"):
            raise ValueError("Bitte den belegten Nullbetrag ausdrücklich bestätigen; keine Fälligkeit erfassen.")
        due=due_reason=""
    else:
        if raw.get("zero_confirm")=="1":raise ValueError("Der Betrag ist nicht null.")
        if p["due_basis"]:
            if raw.get("due_date") or raw.get("due_reason"):
                raise ValueError("Die Fälligkeit wird aus der belegten Periodenregel errechnet.")
            due=((first if p["due_basis"]=="start" else until)+timedelta(days=p["due_days"])).isoformat()
            due_reason=p["due_locator"]
        else:
            due=agreements.exact_date(raw.get("due_date")).isoformat()
            due_reason=policies.decision_text(raw.get("due_reason"),200,"Belegte Fälligkeit")
    archive=raw.get("archive")=="1"
    area=archive_area(db,res,actor) if archive else None
    if archive and area is None:
        raise ValueError("Kein ausdrücklich zugeordneter beschreibbarer DMS-Bereich vorhanden.")
    methods="transfer" if "transfer" in (res.pay_methods or "transfer").split(",") else ""
    if result["amount_cents"] and not methods:
        raise ValueError("Für Periodenforderungen ist noch keine belegte Überweisungsart konfiguriert.")
    draft=result|{"v":1,"agreement_id":agreement.id,"agreement_digest":agreement.snapshot_digest,
           "resource_id":res.id,"club_id":club.id,"actor_id":actor.id,"payer_name":club.name,
           "payer_email":club.email,"reference":reference,"reason":reason,"due_date":due,
           "due_reason":due_reason,"methods":methods,"cost_center":res.cost_center,"archive_area":area.id if area else None,
           "source_locator":p["source_locator"],"credit_locator":p["credit_locator"]}
    if report:draft["report"]=report
    return draft,agreements.digest(draft)


def pdf_bytes(agreement,assessment,payment_ref):
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer
    styles=getSampleStyleSheet();buf=BytesIO()
    doc=SimpleDocTemplate(buf,leftMargin=20*mm,rightMargin=20*mm,topMargin=20*mm,bottomMargin=20*mm,
                          title=f"Periodenabrechnung {agreement.id}",invariant=1)
    def P(text,style="Normal"):return Paragraph(escape(str(text)),styles[style])
    a=assessment
    rows=[P("Periodenabrechnung","Title"),P(f"Vertrag {agreement.id}: {agreement.reference}"),
          P(f"{a['payer_name']} · {a['starts_on']} bis ausschließlich {a['ends_before']}"),
          Spacer(1,4*mm),P(f"Belegte Periodengebühr: {pay.money(a['gross_cents'])} · {a['source_locator']}"),
          P(f"Belegter Tagesabzug: {pay.money(a['credit_cents'])} · {a['credit_locator']}")]
    rows.extend(P(day) for day in a["credit_days"])
    rows.extend([P(f"Abrechnungsnachweis: {a['reference']}"),P(a["reason"]),P(f"Festgesetzter Betrag: {pay.money(a['amount_cents'])}","Heading2")])
    if a.get("report"):
        report=a["report"]
        rows.extend([P(f"Meldung: Frist {report['deadline']} · Eingang {report['received']} · {'verspätet' if report['late'] else 'fristgerecht'}"),
                     P(f"Meldungsnachweis: {report['reference']} · Fundstelle {report['source_locator']} (keine Zahlungsfälligkeit)")])
        if report.get("late_reason"):rows.append(P(f"Geprüfte Verspätungsfolgen: {report['late_reason']}"))
    if a["amount_cents"]:
        rows.extend([P(f"Fälligkeit: {a['due_date']} · {a['due_reason']}"),P(f"Zahlungsreferenz: {payment_ref}")])
    else:rows.append(P("Nachgewiesener Nullbetrag. Keine Zahlungsforderung."))
    doc.build(rows);return buf.getvalue()


def settle(db,agreement,actor,raw,expected,*,written_paths=None):
    from hashlib import sha256
    draft,revision=preview(db,agreement,actor,raw)
    if revision!=expected:raise ValueError("Der Prüfstand hat sich geändert. Bitte erneut prüfen.")
    amount=draft["amount_cents"]
    row=ResourcePeriodicAssessment(agreement_id=agreement.id,period_start=date.fromisoformat(draft["starts_on"]),
         assessment_json=json.dumps(draft,ensure_ascii=False,sort_keys=True),assessment_digest=revision,
         payment_ref="",pdf_sha256="")
    db.add(row);db.flush()
    payment=None
    if amount:
        lines=[{"label":"Periodengebühr","qty":1,"unit_cents":draft["gross_cents"]}]
        if draft["credit_cents"]:lines.append({"label":"Belegter Tagesabzug","qty":1,"unit_cents":-draft["credit_cents"]})
        payment=pay.create(db,kind="resource_periodic",subject_id=row.id,
             purpose=f"Periodenabrechnung Vertrag {agreement.id}: {draft['starts_on']}",
             lines=lines,payer_name=draft["payer_name"],payer_email=draft["payer_email"],
             methods=draft["methods"],cost_center=draft["cost_center"],due_days=0)
        payment.due_at=datetime.combine(date.fromisoformat(draft["due_date"]),time(23,59,59),LOCAL_TZ).astimezone(timezone.utc).replace(tzinfo=None)
        row.payment_id=payment.id;row.payment_ref=payment.ref
    pdf=pdf_bytes(agreement,draft,row.payment_ref)
    row.pdf_sha256=sha256(pdf).hexdigest()
    if draft["archive_area"]:
        record=DmsRecord(area_id=draft["archive_area"],kind="manuell",title=f"Periodenabrechnung Vertrag {agreement.id}",
            ref_no=f"PER-{row.id}",applicant=draft["payer_name"],applicant_email=draft["payer_email"],
            status="offen" if amount else "erledigt",closed_at=None if amount else utcnow(),note=draft["reference"],created_by=actor.name)
        db.add(record);db.flush()
        dms._store(record,f"Periodenabrechnung {row.id}.pdf",pdf,"dokument",actor.name,draft["reference"],"application/pdf",written_paths=written_paths)
        row.dms_record_id=record.id
        if record.closed_at:
            by_id={a.id:a for a in dms.areas(db)}
            area=by_id.get(record.area_id)
            record.retention_until=dms.retention_date(record.closed_at,dms.retention_years(area,by_id)) if area else None
    return row,payment


def assessment_of(row):
    try:
        state=json.loads(row.assessment_json)
        if type(state) is not dict or agreements.digest(state)!=row.assessment_digest or state["agreement_id"]!=row.agreement_id or state["starts_on"]!=row.period_start.isoformat():
            raise ValueError
        return state
    except (TypeError,ValueError,KeyError,AttributeError):
        raise ValueError("Der Festsetzungsnachweis wurde verändert.") from None


def payment_for(db,row):
    state=assessment_of(row)
    p=db.get(Payment,row.payment_id) if row.payment_id else None
    if state["amount_cents"] and (not p or p.kind!="resource_periodic" or p.subject_id!=row.id or p.ref!=row.payment_ref or p.amount_cents!=state["amount_cents"]):
        raise ValueError("Die Periodenforderung ist nicht mehr eindeutig zugeordnet.")
    if not state["amount_cents"] and (p is not None or row.payment_ref):
        raise ValueError("Ein belegter Nullbetrag darf keine Forderung besitzen.")
    return p


def related(db,p):
    row=db.get(ResourcePeriodicAssessment,p.subject_id) if p.subject_id else None
    if not row:return None
    try:return row if payment_for(db,row) is p else None
    except ValueError:return None


def can_manage(db,user,p):
    row=related(db,p)
    a=db.get(agreements.ResourcePeriodicAgreement,row.agreement_id) if row else None
    res=db.get(Resource,a.resource_id) if a else None
    return bool(res and rs.level(db,user,res)>=3)


def payment_event(db,p,event):
    row=related(db,p)
    if not row or not row.dms_record_id:return
    record=db.get(DmsRecord,row.dms_record_id)
    if not record:return
    if p.status=="paid":
        record.status="bezahlt";record.closed_at=p.paid_at or utcnow()
        by_id={a.id:a for a in dms.areas(db)}
        area=by_id.get(record.area_id)
        record.retention_until=dms.retention_date(record.closed_at,dms.retention_years(area,by_id)) if area else None
    else:
        record.status=p.status[:16];record.closed_at=None;record.retention_until=None


pay.register("resource_periodic",event=payment_event,can_manage=can_manage,
             link=lambda p:f"/resources/periodenabrechnungen/{p.subject_id}")


def for_club(db,club,actor=None):
    """Only assessments belonging to this verified club; never match by email."""
    pairs=db.execute(select(ResourcePeriodicAssessment,agreements.ResourcePeriodicAgreement)
          .join(agreements.ResourcePeriodicAgreement,ResourcePeriodicAssessment.agreement_id==agreements.ResourcePeriodicAgreement.id)
          .where(agreements.ResourcePeriodicAgreement.club_id==club.id)
          .order_by(ResourcePeriodicAssessment.period_start.desc())).all()
    result=[]
    for row,a in pairs:
        res=db.get(Resource,a.resource_id)
        if not res or actor is not None and rs.level(db,actor,res)<3:continue
        try:
            state=assessment_of(row);payment=payment_for(db,row)
        except ValueError:continue
        if state.get("club_id")!=club.id:continue
        result.append({"row":row,"state":state,"payment":payment,"resource_name":res.name})
    return result
