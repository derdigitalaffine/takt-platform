"""Calendar-year allowance for a verified existing club, not a second tariff catalog.

The grant records the verified prior OFF-portal use, never assumed zero. Pending
requests reserve one event; their ordinary booking lifecycle determines release.
"""
from .resource_input_errors import ResourceInputError
import json
from hashlib import sha256
from datetime import date, datetime
import re
from sqlalchemy import ForeignKey, UniqueConstraint, CheckConstraint, select
from sqlalchemy.orm import Mapped, mapped_column
from .db import Base, ResourceBooking, ResourceClub, utcnow
from . import resource_rule_policies as policies, resources


class ResourceAnnualQuota(Base):
    __tablename__="resource_annual_quotas"
    __table_args__=(
        UniqueConstraint("resource_id","club_id","quota_key","year"),
        UniqueConstraint("resource_id","quota_key","year","identity_key"),
        CheckConstraint("year >= 1900 AND year <= 9998 AND allowance > 0 AND external_used >= 0 AND external_used <= allowance"),
    )
    id: Mapped[int]=mapped_column(primary_key=True)
    resource_id: Mapped[int]=mapped_column(ForeignKey("resources.id"),index=True)
    club_id: Mapped[int]=mapped_column(ForeignKey("resource_clubs.id"),index=True)
    quota_key: Mapped[str]
    year: Mapped[int]
    allowance: Mapped[int]
    external_used: Mapped[int]
    identity_key: Mapped[str]  # stable verified club identifier, normalized
    reference: Mapped[str]  # internal case reference to entitlement and prior use
    actor_id: Mapped[int]  # historical decision, preserved if staff account is removed
    created_at: Mapped[datetime]=mapped_column(default=utcnow)


def verified_clubs(db):
    return list(db.scalars(select(ResourceClub).where(ResourceClub.active.is_(True),
                     ResourceClub.pending.is_(False)).order_by(ResourceClub.name)))


def club_by_value(db,raw):
    if not raw:return None
    if not re.fullmatch(r"[1-9][0-9]{0,18}",str(raw)) or int(raw)>=2**63:
        raise ValueError("Bitte ein bestätigtes Vereinskonto wählen.")
    club=db.get(ResourceClub,int(raw))
    if not club or not club.active or club.pending:
        raise ValueError("Das Vereinskonto ist nicht mehr berechtigt.")
    return club


def policy_options(db,res,year):
    """Only still-linked, published source rules whose validity overlaps this year."""
    from . import resource_price_rules as rules
    first=date(year,1,1).isoformat();last=date(year,12,31).isoformat()
    sources=rules.source_choices(db,res)
    out={}
    for row in rules.native_rule_rows(db,res):
        try:
            policy=policies.load(row.policy_json)
        except ValueError:continue
        quota=(policy or {}).get("annual_quota")
        if not quota or row.valid_from>last or row.valid_until and row.valid_until<=first:continue
        source=sources.get(f"{row.law_id}:{row.source_anchor}")
        if not source or rules.fingerprint(source[0])!=row.source_digest:continue
        key=quota["key"]
        out.setdefault(key,[]).append(quota)
    return {key:items[0] for key,items in out.items()
            if len({item["allowance"] for item in items})==1}


def create_grant(db,res,club,key,year,external_used,identity,reference,actor_id):
    policy=policy_options(db,res,year).get(key)
    if not policy:
        raise ValueError("Für dieses Jahr fehlt ein einheitliches, belegtes Freikontingent.")
    if not club or not club.active or club.pending:
        raise ValueError("Bitte ein freigegebenes Vereinskonto wählen.")
    identity=" ".join(identity.split()).casefold()
    ref=" ".join(reference.split())
    if not 1<=len(identity)<=160 or not 1<=len(ref)<=500:
        raise ValueError("Vereinsidentität und Beleg für Berechtigung und bisherigen Verbrauch sind erforderlich.")
    if type(external_used) is not int or not 0<=external_used<=policy["allowance"]:
        raise ValueError("Bitte den nachgewiesenen bisherigen Verbrauch ausdrücklich angeben.")
    other=db.scalar(select(ResourceAnnualQuota).where(ResourceAnnualQuota.resource_id==res.id,
         ResourceAnnualQuota.quota_key==key,ResourceAnnualQuota.year==year,
         ((ResourceAnnualQuota.club_id==club.id)|(ResourceAnnualQuota.identity_key==identity))))
    if other:
        raise ValueError("Für diese Vereinsidentität ist bereits ein Jahresbestand dokumentiert. Keine Doppelanlage.")
    row=ResourceAnnualQuota(resource_id=res.id,club_id=club.id,quota_key=key,year=year,
                            allowance=policy["allowance"],external_used=external_used,
                            identity_key=identity,reference=ref,actor_id=actor_id)
    db.add(row);db.flush()
    return row


def consumed(db,grant,exclude_id=None):
    rows=db.scalars(select(ResourceBooking).where(ResourceBooking.annual_quota_id==grant.id))
    count=0
    for b in rows:
        if b.id==exclude_id:continue
        if b.status in resources.ACTIVE:
            count+=1
        elif b.status=="cancelled" and (b.cancelled_at is None or b.cancelled_at>=b.starts_at):
            count+=1
    return grant.external_used+count


def checked(db,res,policy,club,first,last,*,exclude_id=None):
    if not club or not club.active or club.pending:
        raise ResourceInputError("Freikontingente stehen nur einem bestätigten, berechtigten Vereinskonto zur Verfügung.")
    from . import res_clubs
    billing=res_clubs.billing_proof(res,club)["billing"]
    if first.year!=last.year:
        raise ResourceInputError("Ein Jahresfreikontingent kann nicht über einen Jahreswechsel hinweg beantragt werden.")
    options=policy_options(db,res,first.year)
    if policy["key"] not in options or options[policy["key"]]["allowance"]!=policy["allowance"]:
        raise ResourceInputError("Widersprüchliche oder veraltete Jahreskontingent-Regeln. Bitte die Verwaltung kontaktieren.")
    grant=db.scalar(select(ResourceAnnualQuota).where(ResourceAnnualQuota.resource_id==res.id,
          ResourceAnnualQuota.club_id==club.id,ResourceAnnualQuota.quota_key==policy["key"],ResourceAnnualQuota.year==first.year))
    if grant is None or grant.allowance!=policy["allowance"]:
        raise ResourceInputError("Der Jahresbestand und die Vereinsberechtigung sind noch nicht bestätigt.")
    used=consumed(db,grant,exclude_id)
    if used>=grant.allowance:
        raise ResourceInputError("Das belegte Jahresfreikontingent ist ausgeschöpft. Bitte einen anderen Tarif ausdrücklich wählen.")
    # Do NOT bind dynamic usage counts to the historical quote. Later valid
    # reservations must not invalidate an already timely reserved event.
    digest=sha256(json.dumps((grant.id,grant.resource_id,grant.club_id,grant.quota_key,
         grant.year,grant.allowance,grant.external_used,grant.identity_key,grant.reference,
         grant.actor_id,grant.created_at.isoformat()),ensure_ascii=False).encode()).hexdigest()
    proof={"grant_id":grant.id,"club_id":club.id,"year":grant.year,"policy":policy,"grant_digest":digest,"billing":billing}
    return proof,{"year":grant.year,"allowance":grant.allowance,"available":grant.allowance-used,
                  "source_locator":policy["source_locator"]}
