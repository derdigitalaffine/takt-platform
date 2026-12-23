"""Verified monthly/yearly usage contracts, independent of monthly invoice batches.

The existing resource, room/bundle, club and source-price rule remain authoritative.
A contract documents the relationship and its source; it does not reserve dates,
issue a payment, or substitute a zero price for a missing contract.
"""
from .resource_input_errors import ResourceInputError
from datetime import date,datetime,timedelta
from hashlib import sha256
import json,re
from sqlalchemy import ForeignKey,CheckConstraint,select
from sqlalchemy.orm import Mapped,mapped_column
from .db import Base,Resource,ResourceClub,utcnow
from . import resource_rule_policies as policies,resource_price_rules as rules


class ResourcePeriodicAgreement(Base):
    __tablename__="resource_periodic_agreements"
    __table_args__=(CheckConstraint("ends_before > starts_on"),)
    id:Mapped[int]=mapped_column(primary_key=True)
    resource_id:Mapped[int]=mapped_column(ForeignKey("resources.id"),index=True)
    club_id:Mapped[int]=mapped_column(ForeignKey("resource_clubs.id"),index=True)
    starts_on:Mapped[date]
    ends_before:Mapped[date]
    snapshot_json:Mapped[str]
    snapshot_digest:Mapped[str]
    reference:Mapped[str]
    actor_id:Mapped[int]
    created_at:Mapped[datetime]=mapped_column(default=utcnow)


def digest(value):
    return sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def exact_date(raw):
    if not isinstance(raw,str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}",raw):
        raise ValueError("Bitte ein vollständiges Datum angeben.")
    return date.fromisoformat(raw)


def period_bounds(first,unit):
    if first.day!=1 or unit not in ("month","year") or unit=="year" and first.month!=1:
        raise ValueError("Bitte den ersten Tag eines vollständigen Kalendermonats bzw. Kalenderjahres wählen.")
    try:
        until=date(first.year+1,1,1) if unit=="year" or first.month==12 else date(first.year,first.month+1,1)
    except ValueError:
        raise ValueError("Die Periode überschreitet den darstellbaren Kalender.") from None
    return first,until


def period_count(first,until,unit):
    period_bounds(first,unit);period_bounds(until,unit)
    months=(until.year-first.year)*12+until.month-first.month
    if not 1<=months<=240:
        raise ValueError("Bitte einen vollständigen Vertragszeitraum von höchstens 20 Jahren wählen.")
    return months if unit=="month" else months//12


def rule_options(db,res):
    sources=rules.source_choices(db,res)
    rooms=rules.native_request_rooms(db,res)
    tariffs={x.id:x.name for x in res.tariffs}
    out={}
    for row in rules.native_rule_rows(db,res):
        try:policy=policies.load(row.policy_json)
        except ValueError:continue
        if not policy or policy["kind"]!="periodic" or not rules.current_source(row,sources):continue
        if row.room_key not in rooms or row.tariff_id not in tariffs:continue
        key=("bundle:" if isinstance(row,rules.ResourceBundlePriceRule) else "rule:")+str(row.id)
        out[key]={"label":f'{rooms[row.room_key]} · {tariffs[row.tariff_id]} · {row.usage}',
                  "policy":policy,"source_locator":row.source_locator,"from":row.valid_from,"until":row.valid_until}
    return out


def rule_snapshot(db,res,key,first,until):
    if not re.fullmatch(r"(?:rule|bundle):[1-9][0-9]{0,18}",key or ""):
        raise ValueError("Bitte eine eindeutige Periodengebühr wählen.")
    kind,raw=key.split(":");rid=int(raw)
    if rid>=2**63:raise ValueError("Ungültige Preisregel.")
    model=rules.ResourceBundlePriceRule if kind=="bundle" else rules.ResourcePriceRule
    row=db.get(model,rid)
    if not row or row.resource_id!=res.id or key not in rule_options(db,res):
        raise ValueError("Die belegte Periodenregel ist nicht für diese Ressource verfügbar.")
    policy=policies.load(row.policy_json)
    count=period_count(first,until,policy["unit"])
    if first.isoformat()<row.valid_from or row.valid_until and until.isoformat()>row.valid_until:
        raise ValueError("Der vollständige Vertrag muss innerhalb der belegten Geltung der gewählten Regel liegen.")
    if kind=="bundle":
        bundle=rules.load_bundle(db,res.id,row.bundle_id)
        if bundle is None:raise ValueError("Das belegte Raumbündel fehlt.")
        units=list(bundle.room_unit_ids)
        rows=rules._bundle_rules(db,res,bundle.id)
    else:
        units=sorted(part.id for part in res.parts) if row.room_key=="all" else [row.room_unit_id]
        rows=rules.list_rules(db,res)
    selected=(row.tariff_id,row.room_key,row.usage,row.usage_key)
    sources=rules.source_choices(db,res)
    for check_day in (first,until-timedelta(days=1)):
        result,active=rules._resolve_selected(res,{"am":check_day.isoformat()},rows,sources,selected)
        if active is None or active.id!=row.id or result["state"]!="periodic":
            raise ValueError("Die Periodengebühr ist nicht eindeutig belegt.")
    tariff=next(t for t in res.tariffs if t.id==row.tariff_id)
    return {"rule_key":key,"resource_id":res.id,"room_key":row.room_key,"room_ids":units,
            "tariff_id":row.tariff_id,"tariff_name":tariff.name,"tariff_needs_proof":bool(tariff.needs_proof),"tariff_description":tariff.description,"usage":row.usage,"usage_key":row.usage_key,
            "starts_on":first.isoformat(),"ends_before":until.isoformat(),"period_count":count,
            "law_id":row.law_id,"source_anchor":row.source_anchor,"source_digest":row.source_digest,
            "source_locator":row.source_locator,"rule_valid_from":row.valid_from,"rule_valid_until":row.valid_until,
            "policy":policy}


def read_snapshot(agreement):
    try:
        state=json.loads(agreement.snapshot_json)
        if type(state) is not dict or digest(state)!=agreement.snapshot_digest:
            raise ValueError
        if state["resource_id"]!=agreement.resource_id or state["club_id"]!=agreement.club_id or (
            state["starts_on"]!=agreement.starts_on.isoformat() or state["ends_before"]!=agreement.ends_before.isoformat()
            or state["reference"]!=agreement.reference or state["actor_id"]!=agreement.actor_id):
            raise ValueError
        return state
    except (ValueError,TypeError,KeyError,AttributeError):
        raise ValueError("Der Vertragsnachweis ist nicht mehr vollständig.") from None


def current_snapshot(db,agreement):
    stored=read_snapshot(agreement)
    res=db.get(Resource,agreement.resource_id);club=db.get(ResourceClub,agreement.club_id)
    if not res or not club or not club.active or club.pending:
        raise ValueError("Das berechtigte Vereinskonto bzw. die Ressource ist nicht mehr verfügbar.")
    checked=rule_snapshot(db,res,stored["rule_key"],agreement.starts_on,agreement.ends_before)
    if checked|{"club_id":club.id,"reference":agreement.reference,"actor_id":agreement.actor_id} != stored:
        raise ValueError("Die belegte Vertrags- oder Rechtsgrundlage wurde geändert. Bitte erneut fachlich prüfen.")
    return stored


def create(db,res,club,key,first,until,reference,actor_id):
    if not club or not club.active or club.pending:
        raise ValueError("Bitte ein freigegebenes Vereinskonto wählen.")
    reference=" ".join(reference.split())
    if not 1<=len(reference)<=500:raise ValueError("Bitte den tatsächlich geschlossenen und geprüften Nutzungsvertrag belegen.")
    state=rule_snapshot(db,res,key,first,until)
    # Whole-resource and overlapping bundles cannot grant the same usage twice.
    for old in db.scalars(select(ResourcePeriodicAgreement).where(
            ResourcePeriodicAgreement.resource_id==res.id,ResourcePeriodicAgreement.club_id==club.id,
            ResourcePeriodicAgreement.starts_on<until,ResourcePeriodicAgreement.ends_before>first)):
        other=read_snapshot(old)
        if not state["room_ids"] or not other["room_ids"] or set(state["room_ids"])&set(other["room_ids"]):
            raise ValueError("Ein überlappender Nutzungsvertrag für diese Raumoption besteht bereits.")
    state|={"club_id":club.id,"reference":reference,"actor_id":actor_id}
    row=ResourcePeriodicAgreement(resource_id=res.id,club_id=club.id,starts_on=first,ends_before=until,
        snapshot_json=json.dumps(state,ensure_ascii=False,sort_keys=True),snapshot_digest=digest(state),
        reference=reference,actor_id=actor_id)
    db.add(row);db.flush()
    return row


def period_fee(policy,first,credit_days):
    """Pure exact calculation; a later workflow must verify evidence and timing."""
    first,until=period_bounds(first,policy["unit"])
    if not isinstance(credit_days,list) or any(type(day) is not date or not first<=day<until for day in credit_days) or len(set(credit_days))!=len(credit_days):
        raise ValueError("Abzugstage müssen eindeutig innerhalb der Abrechnungsperiode liegen.")
    if credit_days and policy["credit_cents"] is None:
        raise ValueError("Die gewählte Preisregel sieht keinen belegten Tagesabzug vor.")
    credit=len(credit_days)*(policy["credit_cents"] or 0)
    if credit>policy["amount_cents"]:
        raise ValueError("Der Tagesabzug überschreitet die belegte Periodengebühr.")
    return {"starts_on":first.isoformat(),"ends_before":until.isoformat(),"gross_cents":policy["amount_cents"],
            "credit_cents":credit,"amount_cents":policy["amount_cents"]-credit,
            "credit_days":sorted(day.isoformat() for day in credit_days)}


def checked_booking(db,res,club,rule,first,last):
    """Match the exact existing contract, never infer entitlement from a club name."""
    if not club or not club.active or club.pending:
        raise ResourceInputError("Für diese Nutzungsart ist ein belegter Vertrag eines freigegebenen Vereins erforderlich.")
    from . import res_clubs
    billing=res_clubs.billing_proof(res,club)["billing"]
    key=("bundle:" if isinstance(rule,rules.ResourceBundlePriceRule) else "rule:")+str(rule.id)
    matches=[]
    for a in db.scalars(select(ResourcePeriodicAgreement).where(
            ResourcePeriodicAgreement.resource_id==res.id,ResourcePeriodicAgreement.club_id==club.id,
            ResourcePeriodicAgreement.starts_on<=first,ResourcePeriodicAgreement.ends_before>last)):
        state=read_snapshot(a)
        if state["rule_key"]!=key:continue
        state=current_snapshot(db,a)
        matches.append((a,state))
    if len(matches)!=1:
        raise ResourceInputError("Kein eindeutig belegter Nutzungsvertrag für diese Raum-, Tarif- und Zeitraumwahl vorhanden.")
    a,state=matches[0]
    p=state["policy"]
    proof={"agreement_id":a.id,"club_id":club.id,"agreement_digest":a.snapshot_digest,
           "rule_key":key,"unit":p["unit"],"period_amount_cents":p["amount_cents"],
           "source_locator":p["source_locator"],"billing":billing}
    summary={"unit":p["unit"],"period_amount_cents":p["amount_cents"],"source_locator":p["source_locator"],
             "starts_on":a.starts_on.isoformat(),"ends_before":a.ends_before.isoformat(),"has_credit":p["credit_cents"] is not None}
    return proof,summary
