"""One separate monthly invoice for exact already assessed resource Istkosten."""
import json,re
from datetime import date,datetime,time,timezone
from sqlalchemy import ForeignKey,select
from sqlalchemy.orm import Mapped,mapped_column
from .db import Base,ResourceBooking,ResourceClub,Payment,LOCAL_TZ,to_local,utcnow,User
from . import resource_actual_costs as actual,resource_price_rules as rules,resources as rs,payments as pay,notify


class ResourceClubActualBatch(Base):
    __tablename__="resource_club_actual_batches"
    id:Mapped[int]=mapped_column(primary_key=True)
    club_id:Mapped[int]=mapped_column(ForeignKey("resource_clubs.id"),index=True)
    snapshot_json:Mapped[str]
    snapshot_digest:Mapped[str]
    payment_id:Mapped[int|None]=mapped_column(ForeignKey("payments.id"),nullable=True,unique=True)
    payment_ref:Mapped[str]
    actor_id:Mapped[int]
    created_at:Mapped[datetime]=mapped_column(default=utcnow)


def snapshot(batch):
    try:
        state=json.loads(batch.snapshot_json)
        if (type(state) is not dict or actual.digest(state)!=batch.snapshot_digest
            or state["club_id"]!=batch.club_id or not isinstance(state["entries"],list)
            or sum(r["amount_cents"] for r in state["entries"])!=state["amount_cents"]
            or len({(r["booking_id"],r["extra_id"]) for r in state["entries"]})!=len(state["entries"])):
            raise ValueError
        return state
    except (ValueError,TypeError,KeyError,AttributeError):
        raise ValueError("Die Sammelzusatzrechnung ist nicht mehr eindeutig.") from None


def batch_payment(db,batch):
    try:
        state=snapshot(batch);p=db.get(Payment,batch.payment_id) if batch.payment_id else None
        if not p or p.kind!="resource_club_actual" or p.subject_id!=batch.id or p.ref!=batch.payment_ref or p.amount_cents!=state["amount_cents"]:
            return None
        return p
    except ValueError:return None


def payment_for(db,b,row):
    linked=row.get("monthly_billed")
    if not linked:return None
    batch=db.get(ResourceClubActualBatch,linked.get("batch_id"))
    if not batch or batch.club_id!=b.club_id:return None
    try:state=snapshot(batch)
    except ValueError:return None
    p=batch_payment(db,batch)
    if not p or p.id!=row["payment_id"] or p.ref!=row["payment_ref"]:return None
    return p if any(r["booking_id"]==b.id and r["extra_id"]==row["extra_id"] and
                    r["revision"]==row["revision"] and r["amount_cents"]==row["amount_cents"] for r in state["entries"]) else None


def _pending_row(db,b,row,club):
    history=actual.sealed(b)
    draft=row["assessment"];monthly=draft["monthly"]
    if (b.status!="confirmed" or b.billing!="monthly" or b.club_id!=club.id or not rs.valid_rule_club_billing(b)
        or monthly["club_id"]!=club.id or draft["payer_email"]!=club.email or draft["payer_name"]!=club.name or b.email!=club.email
        or monthly["cost_center"]!=history["seal"]["cost_center"]):
        raise ValueError(f"{b.ref}: Vereins- oder Abrechnungsdaten haben sich geändert.")
    if row["payment_id"] or row.get("monthly_billed"):
        raise ValueError("Die Istkostenposition wurde bereits abgerechnet.")
    item=next((x for x in rs.deferred_extras_of(b) if x["extra_id"]==row["extra_id"]),None)
    if not item or not item.get("sources"):raise ValueError("Der ursprüngliche Kostennachweis fehlt.")
    sources=rules.source_choices(db,b.resource)
    for source in item["sources"]:
        found=sources.get(f'{source["law_id"]}:{source["source_anchor"] or ""}')
        if not found or rules.fingerprint(found[0])!=source["source_digest"]:
            raise ValueError(f"{b.ref}: Die ursprüngliche Rechtsgrundlage wurde geändert.")
    return {"booking_id":b.id,"resource_id":b.resource_id,"extra_id":row["extra_id"],"revision":row["revision"],
            "amount_cents":row["amount_cents"],"booking_ref":b.ref,"name":item["name"]}


def groups(db,club,actor):
    result={};errors=[]
    rows=db.scalars(select(ResourceBooking).where(ResourceBooking.club_id==club.id,ResourceBooking.billing=="monthly",
                   ResourceBooking.status=="confirmed").order_by(ResourceBooking.id))
    for b in rows:
        if rs.level(db,actor,b.resource)<3 or not rs.deferred_extras_of(b):continue
        try:history=actual.sealed(b)
        except ValueError as exc:
            errors.append(f"{b.ref}: {exc}");continue
        for row in history["entries"]:
            draft=row["assessment"]
            if draft.get("collection")!="monthly" or row["payment_id"] or row.get("monthly_billed"):continue
            try:entry=_pending_row(db,b,row,club)
            except ValueError as exc:
                errors.append(str(exc));continue
            m=draft["monthly"]
            key=actual.digest((m["month"],m["cost_center"],draft["due_date"],draft["due_reason"],draft["payer_name"],draft["payer_email"]))
            group=result.setdefault(key,{"key":key,"club_id":club.id,"month":m["month"],"cost_center":m["cost_center"],
                    "due_date":draft["due_date"],"due_reason":draft["due_reason"],"payer_name":draft["payer_name"],
                    "payer_email":draft["payer_email"],"entries":[],"amount_cents":0})
            group["entries"].append(entry);group["amount_cents"]+=entry["amount_cents"]
    groups=[]
    for group in result.values():
        group["revision"]=actual.digest(group)
        group["error"]="Der Betrag überschreitet die Zahlungsobergrenze; bitte fachlich aufteilen." if group["amount_cents"]>pay.MAX_CENTS else ""
        groups.append(group)
    return {"groups":groups,"errors":errors}


def settle(db,club,actor,key,revision):
    if not actor.active or not actor.can("resources"):raise ValueError("Keine Berechtigung für die Sammelzusatzrechnung.")
    group=next((g for g in groups(db,club,actor)["groups"] if g["key"]==key),None)
    if group is None or group["revision"]!=revision:raise ValueError("Der Prüfstand hat sich geändert. Bitte erneut prüfen.")
    if group["error"]:raise ValueError(group["error"])
    state={k:v for k,v in group.items() if k not in ("revision","error")}
    batch=ResourceClubActualBatch(club_id=club.id,snapshot_json=json.dumps(state,ensure_ascii=False,sort_keys=True),
                                 snapshot_digest=actual.digest(state),payment_ref="",actor_id=actor.id)
    db.add(batch);db.flush()
    p=pay.create(db,kind="resource_club_actual",subject_id=batch.id,
          purpose=f'Sammelzusatzrechnung {state["month"]} {club.name}'[:255],
          lines=[{"label":f'{r["booking_ref"]}: {r["name"]}',"qty":1,"unit_cents":r["amount_cents"]} for r in state["entries"]],
          payer_name=state["payer_name"],payer_email=state["payer_email"],methods="transfer",cost_center=state["cost_center"],due_days=0)
    p.due_at=datetime.combine(date.fromisoformat(state["due_date"]),time(23,59,59),LOCAL_TZ).astimezone(timezone.utc).replace(tzinfo=None)
    batch.payment_id=p.id;batch.payment_ref=p.ref
    for item in state["entries"]:
        b=db.get(ResourceBooking,item["booking_id"])
        history=actual.sealed(b)
        entry=next(r for r in history["entries"] if r["extra_id"]==item["extra_id"])
        _pending_row(db,b,entry,club)
        entry["payment_id"]=p.id;entry["payment_ref"]=p.ref
        entry["monthly_billed"]={"batch_id":batch.id,"actor_id":actor.id,"at":utcnow().isoformat()}
        entry["digest"]=actual.digest({k:v for k,v in entry.items() if k!="digest"})
        history["history_digest"]=actual.digest({k:v for k,v in history.items() if k!="history_digest"})
        b.actual_settlement_json=actual.encode(history)
        rs._note(b,f"Istkosten {item['name']} mit Sammelzusatzrechnung {p.ref} abgerechnet.")
        rs.sync_dms(db,b)
    queued=pay.request_payment(db,p)
    return batch,p,queued


def for_club(db,club,actor=None):
    rows=db.scalars(select(ResourceClubActualBatch).where(ResourceClubActualBatch.club_id==club.id)
                    .order_by(ResourceClubActualBatch.created_at.desc()))
    result=[]
    for batch in rows:
        try:state=snapshot(batch)
        except ValueError:continue
        if actor is not None:
            bookings=[db.get(ResourceBooking,r["booking_id"]) for r in state["entries"]]
            if any(not b or rs.level(db,actor,b.resource)<3 for b in bookings):continue
        p=batch_payment(db,batch)
        if p:result.append({"batch":batch,"state":state,"payment":p})
    return result


def _can_manage(db,user,p):
    batch=db.get(ResourceClubActualBatch,p.subject_id) if p.subject_id else None
    if not batch or batch_payment(db,batch) is not p:return False
    try:state=snapshot(batch)
    except ValueError:return False
    bookings=[db.get(ResourceBooking,r["booking_id"]) for r in state["entries"]]
    return bool(bookings and all(b and rs.level(db,user,b.resource)>=3 for b in bookings))


def _payment_event(db,p,event):
    if event!="paid":return
    batch=db.get(ResourceClubActualBatch,p.subject_id) if p.subject_id else None
    if not batch or batch_payment(db,batch) is not p:return
    state=snapshot(batch)
    for bid in sorted({r["booking_id"] for r in state["entries"]}):
        b=db.get(ResourceBooking,bid)
        if b:
            rs._note(b,f"Sammelzusatzrechnung {p.ref} bezahlt.")
            rs.sync_dms(db,b)


pay.register("resource_club_actual",event=_payment_event,can_manage=_can_manage,
             link=lambda p:f"/resources/vereinszusatzrechnungen/{p.subject_id}")
