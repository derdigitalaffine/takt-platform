"""Belegte Festbeträge, interne Preisprüfung und explizite Anfrageerfassung."""

import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256

from sqlalchemy import (
    CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, String, Text, UniqueConstraint, event, func, select, update,
)
from sqlalchemy.orm import Mapped, mapped_column

from .resource_input_errors import ResourceInputError
from . import resources, resource_rule_policies as policies, resource_annual_quota as quotas, resource_participant_pricing as participants
from .resource_room_bundles import list_valid_bundles, load_bundle
from .db import Base, LawText, Resource, ResourceBooking, ResourceTariff, to_local, utcnow

STATES = {"fixed": "Festbetrag", "free": "Unentgeltlich", "manual": "Manuell prüfen"}
EDITOR_STATES = STATES | {"season": "Jährliche Saisonpreise", "individual":"Belegte Einzelfallentscheidung","duration":"Belegter Stunden-/Blocktarif","periodic":"Belegte Monats-/Jahresgebühr"} | policies.EVENT_METHODS
MAX_RULES = 250
MAX_PROBE_DAYS = 31
MISSING = {"state": "missing", "amount_cents": None, "label": "Keine passende Regel erfasst"}
STALE = {"state": "manual", "amount_cents": None, "label": "Rechtsquelle erneut prüfen"}
AMOUNT = re.compile(r"[0-9]{1,7}(?:[,.][0-9]{1,2})?")
ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
MAX_RULE_AMOUNT_CENTS = 999_999_999
INVALID_AMOUNT = {"state": "manual", "amount_cents": None, "label": "Preisstatus und Betrag erneut prüfen"}


class IndividualDecisionRequired(ValueError):
    def __init__(self, context):
        super().__init__("Für diese Preisregel ist eine belegte Einzelfallentscheidung erforderlich.")
        self.context=context


class _PriceRuleData:
    usage: Mapped[str] = mapped_column(String(80))
    usage_key: Mapped[str] = mapped_column(String(160))
    state: Mapped[str] = mapped_column(String(8))
    amount_cents: Mapped[int | None]
    policy_json: Mapped[str] = mapped_column(Text, default="", server_default="")
    valid_from: Mapped[str] = mapped_column(String(10))
    valid_until: Mapped[str] = mapped_column(String(10))
    # Fehlt die Quelle später, bleibt die Regel sichtbar, aber ohne Betrag in der Auskunft.
    law_id: Mapped[int | None] = mapped_column(ForeignKey("law_texts.id", ondelete="SET NULL"))
    source_anchor: Mapped[str] = mapped_column(String(160))
    source_locator: Mapped[str] = mapped_column(String(160))
    source_digest: Mapped[str] = mapped_column(String(64))


class ResourcePriceRule(_PriceRuleData, Base):
    __tablename__ = "resource_price_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    resource_id: Mapped[int] = mapped_column(ForeignKey("resources.id", ondelete="CASCADE"), index=True)
    # NO ACTION schützt Teilräume/Tarife vor Einzellöschung, die ganze Ressource kann mitsamt ihren Regeln gelöscht werden.
    tariff_id: Mapped[int] = mapped_column(ForeignKey("resource_tariffs.id"))
    room_unit_id: Mapped[int | None] = mapped_column(ForeignKey("resource_units.id"))

    @property
    def room_key(self):
        return "all" if self.room_unit_id is None else str(self.room_unit_id)


# SQLite behandelt NULL in normalen Unique-Indizes als jeweils verschieden.
Index("uq_resource_price_rule_start", ResourcePriceRule.resource_id, ResourcePriceRule.tariff_id,
      func.coalesce(ResourcePriceRule.room_unit_id, 0), ResourcePriceRule.usage_key,
      ResourcePriceRule.valid_from, unique=True)


# Separate target storage ensures an older release can never mistake an exact
# bundle amount for a whole-resource amount after a binary rollback.
_TARIFF_SCOPE_INDEX = Index("uq_resource_tariff_scope", ResourceTariff.resource_id,
                            ResourceTariff.id, unique=True)


def bundle_room_key(bundle_id: int) -> str:
    return f"bundle:{bundle_id}"


class ResourceBundlePriceRule(_PriceRuleData, Base):
    __tablename__ = "resource_bundle_price_rules"
    __table_args__ = (
        ForeignKeyConstraint(("resource_id", "bundle_id"),
                             ("resource_room_bundles.resource_id", "resource_room_bundles.id"),
                             ondelete="CASCADE", name="fk_bundle_price_bundle_scope"),
        ForeignKeyConstraint(("resource_id", "tariff_id"),
                             ("resource_tariffs.resource_id", "resource_tariffs.id"),
                             deferrable=True, initially="DEFERRED", name="fk_bundle_price_tariff_scope"),
        UniqueConstraint("resource_id", "bundle_id", "tariff_id", "usage_key", "valid_from",
                         name="uq_bundle_price_rule_start"),
        CheckConstraint(
            "(state = 'fixed' AND amount_cents IS NOT NULL AND amount_cents > 0) OR "
            "(state = 'free' AND amount_cents IS NOT NULL AND amount_cents = 0) OR "
            "(state = 'manual' AND amount_cents IS NULL)", name="ck_bundle_price_state"),
        CheckConstraint("length(valid_from) = 10 AND "
                        "(valid_until = '' OR (length(valid_until) = 10 AND valid_until > valid_from))",
                        name="ck_bundle_price_interval"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    resource_id: Mapped[int]
    bundle_id: Mapped[int]
    tariff_id: Mapped[int]

    @property
    def room_key(self):
        return bundle_room_key(self.bundle_id)


@event.listens_for(ResourceBundlePriceRule.__table__, "before_create")
def _ensure_existing_tariff_scope(table, connection, **kwargs):
    _TARIFF_SCOPE_INDEX.create(connection, checkfirst=True)


class ResourceBookingRentReview(Base):
    """Append-only internal evidence; intentionally not a booking price or payment."""
    __tablename__ = "resource_booking_rent_reviews"
    __table_args__ = (UniqueConstraint("booking_id", "revision"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("resource_bookings.id", ondelete="CASCADE"))
    # Evidence remains intact after changes/deletions of the live rule or source.
    rule_id: Mapped[int]
    rule_revision: Mapped[str] = mapped_column(String(64))
    revision: Mapped[str] = mapped_column(String(64))
    tariff_id: Mapped[int]
    room_key: Mapped[str] = mapped_column(String(32))
    usage: Mapped[str] = mapped_column(String(80))
    day: Mapped[str] = mapped_column(String(10))
    amount_cents: Mapped[int]
    currency: Mapped[str] = mapped_column(String(3))
    law_id: Mapped[int]
    source_anchor: Mapped[str] = mapped_column(String(160))
    source_digest: Mapped[str] = mapped_column(String(64))
    source_locator: Mapped[str] = mapped_column(String(160))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ResourceBookingRentOffer(Base):
    """Internal immutable proposed lines; consumers still use the booking's original quote."""
    __tablename__ = "resource_booking_rent_offers"
    __table_args__ = (UniqueConstraint("review_id", "baseline_revision"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    review_id: Mapped[int] = mapped_column(ForeignKey("resource_booking_rent_reviews.id", ondelete="CASCADE"))
    baseline_revision: Mapped[str] = mapped_column(String(64))
    lines_json: Mapped[str]
    before_total_cents: Mapped[int]
    total_cents: Mapped[int]
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


def latest_request_offer(db, booking):
    return db.scalar(select(ResourceBookingRentOffer).join(ResourceBookingRentReview)
                     .where(ResourceBookingRentReview.booking_id == booking.id)
                     .order_by(ResourceBookingRentOffer.id.desc()).limit(1))


@dataclass(frozen=True)
class RequestRentCheck:
    rule_id: int
    rule_revision: str
    revision: str
    tariff_id: int
    room_key: str
    usage: str
    day: str
    amount_cents: int
    currency: str
    law_id: int
    source_anchor: str
    source_digest: str
    source_locator: str


def latest_request_check(db, booking):
    return db.scalar(select(ResourceBookingRentReview)
                     .where(ResourceBookingRentReview.booking_id == booking.id)
                     .order_by(ResourceBookingRentReview.id.desc()).limit(1))


def remember_request_check(db, booking, checked, actor_id):
    existing = db.scalar(select(ResourceBookingRentReview).where(
        ResourceBookingRentReview.booking_id == booking.id,
        ResourceBookingRentReview.revision == checked.revision,
    ))
    if existing is None:
        db.add(ResourceBookingRentReview(booking_id=booking.id, actor_id=actor_id, **vars(checked)))
    return existing is None


def list_rules(db, res):
    return list(db.scalars(select(ResourcePriceRule).where(ResourcePriceRule.resource_id == res.id)
                           .order_by(ResourcePriceRule.tariff_id, ResourcePriceRule.room_unit_id,
                                     ResourcePriceRule.usage_key, ResourcePriceRule.valid_from)))


def bundled_tariff_ids(db, res):
    """IDs of this resource's tariffs still referenced by an exact bundle price."""
    return set(db.scalars(select(ResourceBundlePriceRule.tariff_id).where(
        ResourceBundlePriceRule.resource_id == res.id
    ).distinct()))


def room_choices(res):
    return {"all": "Ganze Ressource", **{str(unit.id): unit.name for unit in res.parts}}


def participant_groups(db,res):
    rooms=native_request_rooms(db,res);tariffs={t.id:t.name for t in res.tariffs}
    groups=[]
    for row in native_rule_rows(db,res):
        try:policy=(policies.load(row.policy_json) or {}).get("participants")
        except ValueError:continue
        if not policy or not policy["categories"] or row.room_key not in rooms or row.tariff_id not in tariffs:continue
        prefix=participants.prefix(row)
        groups.append({"label":f'{rooms[row.room_key]} · {tariffs[row.tariff_id]} · {row.usage}',
          "valid_from":row.valid_from,"valid_until":row.valid_until,
          "categories":[c|{"field":prefix+c["key"]} for c in policy["categories"]]})
    return groups


def participant_fields(db,res):
    return {c["field"] for g in participant_groups(db,res) for c in g["categories"]}


def includes_periodic(rows):
    for row in rows:
        try:
            if (policies.load(row.policy_json) or {}).get("kind")=="periodic":return True
        except ValueError:pass
    return False


def includes_annual_quota(rows):
    for row in rows:
        try:
            if (policies.load(row.policy_json) or {}).get("annual_quota"):return True
        except ValueError:pass
    return False


def includes_event_choice(rows):
    for row in rows:
        try:
            policy = policies.load(row.policy_json)
        except ValueError:
            continue
        if policy and policy.get("method") == "event_choice":
            return True
    return False


def overridable_extra_ids(rows):
    ids=set()
    for row in rows:
        try:
            policy=policies.load(row.policy_json)
        except ValueError:
            continue
        if policy:
            ids.update(x["extra_id"] for x in policy.get("extra_rules",[]))
    return ids


def native_rule_rows(db, res):
    """Only rule rows associated with this resource, including valid bundle configurations."""
    return list_rules(db,res) + list(db.scalars(select(ResourceBundlePriceRule).where(
        ResourceBundlePriceRule.resource_id==res.id)))


def source_choices(db, res):
    choices = {}
    for ref in resources.legal_raw(res):
        law = db.get(LawText, ref["law_id"])
        anchor = ref.get("anchor") or ""
        if (law and law.published and not law.internal and
                (not anchor or any(section.anchor == anchor for section in law.sections))):
            choices[f"{law.id}:{anchor}"] = (law, anchor)
    return choices


def fingerprint(law):
    # Einschließlich Gliederungsmodus und Geltung, die Leser:innen an derselben URL sehen.
    fields = [getattr(law, name) or "" for name in ("body_md", "outline", "title", "issued_on", "valid_from", "valid_until")]
    attachments = sorted((item.id, item.file, item.name, item.size) for item in law.attachments if not item.internal)
    return sha256(json.dumps((fields, attachments), ensure_ascii=False).encode("utf-8")).hexdigest()


def when(raw):
    if not ISO.fullmatch(raw):
        raise ResourceInputError("Bitte ein gültiges Datum wählen.")
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        raise ResourceInputError("Bitte ein gültiges Datum wählen.") from None


def selection(res, data):
    return _selection(res, data, room_choices(res))


def _selection(res, data, available_rooms):
    tariff = next((tariff for tariff in res.tariffs if str(tariff.id) == data.get("tariff_id")), None)
    if tariff is None:
        raise ResourceInputError("Bitte eine Tarifgruppe dieser Ressource wählen.")
    room = data.get("room_key") or ""
    if room not in available_rooms:
        raise ResourceInputError("Bitte genau eine Raumoption wählen.")
    usage = " ".join(unicodedata.normalize("NFKC", data.get("usage") or "").split())
    if not usage or len(usage) > 80:
        raise ResourceInputError("Bitte die Nutzungsart kurz und eindeutig benennen (höchstens 80 Zeichen).")
    return tariff.id, room, usage, usage.casefold()


def validate(res, data, sources, existing, editing_id=None):
    selected = selection(res, data)
    room = selected[1]
    return _validated_price(data, sources, existing, selected, editing_id, res=res) | {
        "room_unit_id": None if room == "all" else int(room),
    }


def _validated_price(data, sources, existing, selected, editing_id=None, *, res=None):
    tariff_id, room, usage, usage_key = selected
    start, end = when(data.get("valid_from") or ""), (data.get("valid_until") or "")
    if end and when(end) <= start:
        raise ValueError("Das Ende muss nach dem ersten Geltungstag liegen.")
    src = sources.get(data.get("source") or "")
    if src is None:
        raise ValueError("Bitte eine veröffentlichte, an dieser Ressource verknüpfte Rechtsgrundlage wählen.")
    law, anchor = src
    if law.valid_from and start < law.valid_from:
        raise ValueError("Die Regel beginnt vor der Geltung der verknüpften Rechtsgrundlage.")
    if law.valid_until and (not end or end > law.valid_until):
        raise ValueError("Die Regel darf nicht über die Geltung der Rechtsgrundlage hinausreichen.")
    locator = " ".join((data.get("source_locator") or "").split())
    if not locator or len(locator) > 160:
        raise ValueError("Bitte die konkrete Fundstelle angeben, z. B. „Anlage 2, Zeile 4“.")
    state = data.get("state")
    raw = (data.get("amount") or "").strip()
    prior = next((r for r in existing if r.id == editing_id), None)
    if prior and prior.policy_json and data.get("policy_revision") != policies.digest(prior.policy_json):
        raise ValueError("Die komplexe Preisregel wurde inzwischen geändert. Bitte neu öffnen.")
    if prior and prior.policy_json:
        previous=policies.load(prior.policy_json)
        if previous and previous.get("event_minimum") and any(k not in data for k in participants.MINIMUM_KEYS):
            raise ValueError("Der Mindestbetrag kann mit diesem veralteten Formular nicht geändert werden.")
        if previous and previous.get("participants") and any(k not in data for k in participants.PERSON_KEYS):
            raise ValueError("Die Teilnehmerregel kann mit diesem veralteten Formular nicht geändert werden.")
        if previous and previous.get("kind")=="periodic" and any(k not in data for k in policies.PERIODIC_KEYS):
            raise ValueError("Die Periodengebühr kann mit diesem veralteten Formular nicht geändert werden.")
        if previous and previous.get("annual_quota") and any(k not in data for k in policies.QUOTA_KEYS):
            raise ValueError("Das Jahresfreikontingent kann mit diesem veralteten Formular nicht geändert werden.")
        if previous and previous.get("notice") and any(k not in data for k in policies.NOTICE_KEYS):
            raise ValueError("Die belegte Antragsfrist kann mit diesem veralteten Formular nicht geändert werden.")
        if previous and previous.get("kind")=="duration" and any(k not in data for k in policies.DURATION_KEYS):
            raise ValueError("Die Dauerpreisregel kann mit diesem veralteten Formular nicht geändert werden.")
        if previous and previous.get("cancellation") and any(k not in data for k in policies.CANCEL_KEYS):
            raise ValueError("Die Absageregel kann mit diesem veralteten Formular nicht geändert werden.")
        if previous and any(row.get("actual") for row in previous.get("extra_rules",[])):
            if any(f"rule_extra_{key}_{i}" not in data for i in range(1,policies.EXTRA_RULE_ROWS+1) for key in ("actual","rate","unit")):
                raise ValueError("Die Istkostenregel kann mit diesem veralteten Formular nicht geändert werden.")
        if previous and any(row.get("order_authority") for row in previous.get("deposit_schedule",[])):
            if any(f"deposit_authority_{i}" not in data for i in range(1,policies.DEPOSIT_ROWS+1)):
                raise ValueError("Die Kautionsanordnung kann mit diesem veralteten Formular nicht geändert werden.")
    if state != "season" and any(data.get(k) for k in policies.SEASON_KEYS):
        raise ValueError("Saisonfelder nur für jährliche Saisonpreise ausfüllen.")
    if state not in ("event_group","event_choice") and data.get("event_group_size"):
        raise ValueError("Gruppengröße nur beim Gruppen- oder Wahlpreis ausfüllen.")
    if state!="event_choice" and any(data.get(k) for k in policies.CHOICE_KEYS):
        raise ValueError("Wahlpreisfelder nur beim Wahlpreis ausfüllen.")
    if state!="periodic" and any(data.get(k) for k in policies.PERIODIC_KEYS):
        raise ValueError("Periodenfelder nur bei einer Monats- oder Jahresgebühr ausfüllen.")
    if state!="duration" and any(data.get(k) for k in policies.DURATION_KEYS):
        raise ValueError("Dauerpreisfelder nur für Stunden-/Blocktarife ausfüllen.")
    if state!="event_ticket_actual" and any(data.get(k) for k in policies.TICKET_KEYS):
        raise ValueError("Eintrittsfelder nur für die nach tatsächlichem Eintritt festzusetzende Grundmiete ausfüllen.")
    if state!="event_tier" and any(data.get(k) for k in policies.EVENT_TIER_KEYS):
        raise ValueError("Personenstaffel-Felder nur bei Veranstaltungspauschalen nach Personenzahl ausfüllen.")
    if state!="individual" and any(data.get(k) for k in policies.INDIVIDUAL_FORM_KEYS):
        raise ValueError("Einzelfallfelder nur bei einer belegten Einzelfallentscheidung ausfüllen.")
    policy_json = ""
    if state=="periodic" and not raw:
        policy_json=policies.periodic_from_form(data)
        state,amount="manual",None
    elif state=="duration" and not raw:
        policy_json=policies.duration_from_form(data)
        state,amount="manual",None
    elif state=="individual" and not raw:
        policy_json=policies.individual_from_form(data)
        state,amount="manual",None
    elif state in policies.EVENT_METHODS:
        policy_json = policies.event_from_form(data)
        state, amount = "manual", None
    elif state == "season" and not raw:
        policy_json = policies.from_form(data)
        state, amount = "manual", None
    elif state == "fixed":
        if not AMOUNT.fullmatch(raw):
            raise ValueError("Bitte einen Eurobetrag ohne Tausendertrennzeichen eingeben (z. B. 125,50).")
        euros, _, decimals = raw.replace(",", ".").partition(".")
        amount = int(euros) * 100 + int(decimals.ljust(2, "0"))
        if amount == 0:
            raise ValueError("Bitte für einen bestätigten Nullbetrag „Unentgeltlich“ wählen.")
    elif state in ("free", "manual") and not raw:
        amount = 0 if state == "free" else None
    else:
        raise ValueError("Bitte einen gültigen Preisstatus wählen und den Betrag nur bei Festbetrag eingeben.")
    schedule=policies.deposit_from_form(data,start,end)
    extra_rules=policies.extra_rules_from_form(data,res) if any(data.get(k) for k in policies.EXTRA_RULE_KEYS) else []
    cancellation=policies.cancellation_from_form(data)
    notice=policies.notice_from_form(data)
    quota=policies.quota_from_form(data)
    minimum=participants.minimum_from_form(data)
    person_policy=participants.participants_from_form(data)
    day_window=policies.day_window_from_form(data)
    payment_terms=policies.payment_terms.from_form(data)
    priority_review=policies.priority_rules.from_form(data)
    if schedule or extra_rules or cancellation or notice or quota or minimum or person_policy or day_window or payment_terms or priority_review:
        if policy_json:
            policy=policies.load(policy_json)
        elif state in ("fixed","free"):
            policy={"v":1,"kind":"daily","state":state,"amount_cents":amount}
        else:
            raise ValueError("Eine Zusatz- oder Kautionsregel benötigt eine belegte Grundmietregel.")
        if schedule: policy["deposit_schedule"]=schedule
        if extra_rules: policy["extra_rules"]=extra_rules
        if cancellation: policy["cancellation"]=cancellation
        if notice:policy["notice"]=notice
        if quota:policy["annual_quota"]=quota
        if minimum:policy["event_minimum"]=minimum
        if person_policy:policy["participants"]=person_policy
        if day_window:policy["day_window"]=day_window
        if payment_terms:policy["payment_terms"]=payment_terms
        if priority_review:policy["priority_review"]=priority_review
        policy_json=json.dumps(policies.canonical(policy),ensure_ascii=False,sort_keys=True,separators=(",",":"))
        state,amount="manual",None
    key = tariff_id, room, usage_key
    for other in existing:
        if other.id != editing_id and (other.tariff_id, other.room_key, other.usage_key) == key and (
            (not other.valid_until or start < other.valid_until) and (not end or other.valid_from < end)
        ):
            raise ValueError("Für diesen Tarif, Raum und Nutzungsart überschneidet sich die Geltung mit einer anderen Regel.")
    return dict(tariff_id=tariff_id, usage=usage, usage_key=usage_key, state=state,
                policy_json=policy_json, amount_cents=amount, valid_from=start, valid_until=end, law_id=law.id, source_anchor=anchor,
                source_locator=locator, source_digest=fingerprint(law))


def current_source(rule, choices, *, fingerprints=None):
    src = choices.get(f"{rule.law_id}:{rule.source_anchor}")
    if src:
        law, anchor = src
        if fingerprints is None:
            digest = fingerprint(law)
        else:
            if law.id not in fingerprints:
                fingerprints[law.id] = fingerprint(law)
            digest = fingerprints[law.id]
        if digest == rule.source_digest:
            return f"/recht/{law.slug}" + (f"/{anchor}" if anchor else "")
    return ""


def row_status(rule, choices, rooms, *, fingerprints=None):
    if rule.room_key not in rooms:
        return "Raumoption fehlt"
    if not current_source(rule, choices, fingerprints=fingerprints):
        return "Rechtsquelle erneut prüfen"
    if not _valid_rule_amount(rule):
        return INVALID_AMOUNT["label"]
    if rule.policy_json:
        policy = policies.load(rule.policy_json)
        label=("Jährliche Saisonpreise" if policy["kind"] == "season" else
               STATES[policy["state"]] if policy["kind"]=="daily" else
               "Belegte Einzelfallentscheidung" if policy["kind"]=="individual" else "Belegter Stunden-/Blocktarif" if policy["kind"]=="duration" else "Belegte Monats-/Jahresgebühr" if policy["kind"]=="periodic" else policies.EVENT_METHODS[policy["method"]])
        return label + (" · Kautionsregel" if policy.get("deposit_schedule") else "") + (" · Zusatzleistungen" if policy.get("extra_rules") else "") + (" · Absageregel" if policy.get("cancellation") else "") + (" · Antragsfrist" if policy.get("notice") else "") + (" · Jahresfreikontingent (Berechtigung prüfen)" if policy.get("annual_quota") else "") + (" · Mindestbetrag" if policy.get("event_minimum") else "") + (" · Teilnehmerregel" if policy.get("participants") else "")
    return STATES.get(rule.state, "Manuell prüfen")


def _valid_rule_amount(rule):
    """The persisted value must match the configured state, even in old databases."""
    amount = rule.amount_cents
    if rule.policy_json:
        try:
            return rule.state == "manual" and amount is None and policies.load(rule.policy_json) is not None
        except ValueError:
            return False
    if rule.state == "manual":
        return amount is None
    if type(amount) is not int:
        return False
    return ((rule.state == "free" and amount == 0) or
            (rule.state == "fixed" and 0 < amount <= MAX_RULE_AMOUNT_CENTS))


def _resolve(res, data, rules, sources, *, fingerprints=None):
    return _resolve_selected(res, data, rules, sources, selection(res, data), fingerprints=fingerprints)


def _resolve_selected(res, data, rules, sources, selected, *, fingerprints=None):
    tariff_id, room, _usage, usage_key = selected
    day = when(data.get("am") or "")
    hits = [rule for rule in rules if rule.resource_id == res.id
            and (rule.tariff_id, rule.room_key, rule.usage_key) == (tariff_id, room, usage_key)
            and rule.valid_from <= day and (not rule.valid_until or day < rule.valid_until)]
    if not hits:
        return MISSING, None
    if len(hits) != 1:
        return {"state": "manual", "amount_cents": None, "label": "Mehrere passende Regeln: manuell prüfen"}, None
    rule = hits[0]
    if rule.state not in STATES:
        return {"state": "manual", "amount_cents": None, "label": "Preisstatus erneut prüfen"}, None
    if not _valid_rule_amount(rule):
        return dict(INVALID_AMOUNT), None
    source_url = current_source(rule, sources, fingerprints=fingerprints)
    if not source_url:
        return STALE | {"source_locator": rule.source_locator}, None
    if rule.policy_json:
        policy = policies.load(rule.policy_json)
        modifier={key:policy[key] for key in ("deposit_schedule","extra_rules","cancellation","notice","annual_quota","participants","day_window","payment_terms","priority_review") if policy.get(key)}
        if policy["kind"]=="daily":
            if policy.get("annual_quota"):
                return dict(state="quota",amount_cents=None,label="Jahresfreikontingent – Vereinsberechtigung und verfügbaren Jahresbestand prüfen",
                            source_url=source_url,source_locator=rule.source_locator,policy_evidence=policy,**modifier),rule
            return dict(state=policy["state"], amount_cents=policy["amount_cents"], label=STATES[policy["state"]],
                        source_url=source_url,source_locator=rule.source_locator,policy_evidence=policy,**modifier),rule
        if policy["kind"]=="periodic":
            return {"state":"periodic","amount_cents":None,"label":"Monats-/Jahresgebühr – belegten Nutzungsvertrag prüfen",
                    "source_url":source_url,"source_locator":rule.source_locator,"periodic_policy":policy,**modifier},rule
        if policy["kind"]=="individual":
            return {"state":"individual","amount_cents":None,"label":"Belegte Einzelfallentscheidung erforderlich",
                    "source_url":source_url,"source_locator":rule.source_locator,
                    "individual_policy":policy,**modifier},rule
        if policy["kind"]=="duration":
            return {"state":"duration","amount_cents":None,"label":"Belegter Stunden-/Blocktarif – konkreten Zeitraum prüfen",
                    "source_url":source_url,"source_locator":rule.source_locator,"duration_policy":policy,**modifier},rule
        if policy["kind"] == "event":
            return {"state":"event","amount_cents":None,"label":policies.EVENT_METHODS[policy["method"]]
                    + " – vollständige Buchungsanfrage prüfen","source_url":source_url,"source_locator":rule.source_locator,
                    "event_policy":policy,**modifier}, rule
        row = policies.on_date(policy, date.fromisoformat(day))
        if row is None:
            return {"state":"manual","amount_cents":None,"label":"Keine Saisonregel für diesen Nutzungstag",
                    "source_url":source_url,"source_locator":rule.source_locator}, rule
        return dict(state=row["state"], amount_cents=row["amount_cents"], label=STATES[row["state"]],
                    source_url=source_url, source_locator=row["source_locator"],
                    policy_evidence={"policy":policy,"selected":row},**modifier), rule
    return dict(state=rule.state, amount_cents=rule.amount_cents, label=STATES[rule.state],
                source_url=source_url, source_locator=rule.source_locator), rule


def preview(res, data, rules, sources, *, fingerprints=None):
    result, _ = _resolve(res, data, rules, sources, fingerprints=fingerprints)
    return result


def daily_usage_profile(raw,follow_usage,days):
    """Explicit ordered uses after first day, or one uniform follow-up use."""
    raw=str(raw or "")
    if len(raw)>5000:raise ResourceInputError("Das Tagesprofil ist zu lang.")
    if not raw.strip():
        return None
    if days<2 or (follow_usage or "").strip():
        raise ResourceInputError("Tagesprofil und einheitliche Folgetagesart sind Alternativen bei mehrtägigen Anfragen.")
    uses=[x.strip() for x in raw.strip().splitlines()]
    if len(uses)!=days-1 or any(not x or len(x)>80 for x in uses):
        raise ResourceInputError(f"Bitte genau {days-1} Nutzungsarten für die Folgetage in zeitlicher Reihenfolge angeben.")
    return uses


def day_window_resource_ids(db,ids):
    if not ids:return set()
    found=set()
    for model in (ResourcePriceRule,ResourceBundlePriceRule):
        for rid,raw in db.execute(select(model.resource_id,model.policy_json).where(model.resource_id.in_(ids),model.policy_json!="")):
            try:
                policy=policies.load(raw)
                if policy and policy.get("day_window"):found.add(rid)
            except ValueError:continue
    return found


def follow_inputs(checks):
    """The existing immutable per-day checks are the authoritative day profile."""
    usages=[r.usage for r in checks[1:]]
    return {"folge_nutzung":usages[0] if usages and len(set(usages))==1 else "",
            "daily_usages":"\n".join(usages) if len(set(usages))>1 else ""}


def _daily_rule_results(res, selected, first, last, follow_usage, rules, sources, *, fingerprints=None,daily_usages=None):
    """One exact calendar-day selection path for advisory and binding quote candidates.

    Do not normalize distinct room keys into the legacy whole-resource selection.
    The calling path remains responsible for authorization, availability and whether
    its quote may be saved or paid. A failed daily match always stays unresolved.
    """
    tariff_id, room, usage, _ = selected
    rules = tuple(rules)
    if fingerprints is None:
        fingerprints = {}
    days = (last - first).days + 1
    if not 1 <= days <= MAX_PROBE_DAYS:
        raise ResourceInputError(f"Die Rechenprobe umfasst 1 bis {MAX_PROBE_DAYS} Kalendertage.")
    if daily_usages is not None:
        if type(daily_usages) is not list or days<2 or follow_usage or len(daily_usages)!=days-1 or any(not isinstance(x,str) or not x.strip() for x in daily_usages):
            raise ResourceInputError("Das Tagesprofil passt nicht zum gebuchten Zeitraum.")
    elif days > 1 and not (follow_usage or "").strip():
        raise ResourceInputError("Bitte die Nutzungsart für die Folgetage ausdrücklich wählen.")
    if days == 1 and follow_usage:
        raise ResourceInputError("Eine Nutzungsart für Folgetage braucht einen mehrtägigen Zeitraum.")
    for offset in range(days):
        day = (first + timedelta(days=offset)).isoformat()
        daily = _selection(res, {"tariff_id": str(tariff_id), "room_key": room,
                                 "usage": (daily_usages[offset-1] if daily_usages is not None else follow_usage) if offset else usage}, {room})
        result, rule = _resolve_selected(res, {"am": day}, rules, sources, daily, fingerprints=fingerprints)
        yield day, daily[2], result, rule


def _exact_bundle_selection(db, res, bundle_id, data):
    if (type(bundle_id) is not int or not 1 <= bundle_id < 2**63
            or "room_key" in data or load_bundle(db, res.id, bundle_id) is None):
        raise ValueError("Bitte genau ein vorhandenes Bündel dieser Ressource wählen.")
    key = bundle_room_key(bundle_id)
    return _selection(res, data | {"room_key": key}, {key})


def _bundle_rules(db, res, bundle_id):
    return list(db.scalars(select(ResourceBundlePriceRule).where(
        ResourceBundlePriceRule.resource_id == res.id,
        ResourceBundlePriceRule.bundle_id == bundle_id,
    ).order_by(ResourceBundlePriceRule.id)))


def store_bundle_rule(db, res, bundle_id, data):
    """For an already authorized resource. Caller commits; no booking write."""
    guard = db.execute(update(Resource).where(Resource.id == res.id).values(id=Resource.id)
                       .execution_options(synchronize_session=False))
    if guard.rowcount != 1:
        raise ValueError("Ressource nicht gefunden.")
    selected = _exact_bundle_selection(db, res, bundle_id, data)
    count = db.scalar(select(func.count()).select_from(ResourceBundlePriceRule)
                      .where(ResourceBundlePriceRule.resource_id == res.id))
    if count >= MAX_RULES:
        raise ValueError("Für diese Ressource sind bereits zu viele Bündelpreisregeln hinterlegt.")
    sources = source_choices(db, res)
    values = _validated_price(data, sources, _bundle_rules(db, res, bundle_id), selected, res=res)
    row = ResourceBundlePriceRule(resource_id=res.id, bundle_id=bundle_id, **values)
    db.add(row)
    db.flush()
    return row


def preview_bundle_rule(db, res, bundle_id, data):
    """Advisory lookup for the exact bundle only, never a native quote fallback."""
    selected = _exact_bundle_selection(db, res, bundle_id, data)
    result, _ = _resolve_selected(res, data, _bundle_rules(db, res, bundle_id),
                                  source_choices(db, res), selected)
    return result


def probe_bundle_day(db, res, bundle_id, data, sources):
    """Run the internal exact-day calculator without writing or creating an offer."""
    day = when(data.get("am") or "")
    if day == date.max.isoformat():
        raise ValueError("Bitte ein gültiges Datum wählen.")
    selected = _exact_bundle_selection(db, res, bundle_id, data)
    bundle = load_bundle(db, res.id, bundle_id)
    if bundle is None:
        raise ValueError("Bitte genau ein vorhandenes Bündel dieser Ressource wählen.")
    result, rule = _resolve_selected(res, data, _bundle_rules(db, res, bundle_id), sources, selected)
    if rule is None or result["state"] in ("manual", "event", "individual","quota","periodic"):
        return {key: value for key, value in result.items() if key != "source_locator" or result.get("source_url")}
    amount = result["amount_cents"]
    if not (type(amount) is int and ((result["state"] == "fixed" and amount > 0) or
                                    (result["state"] == "free" and amount == 0))):
        return {"label": "Preisstatus und Betrag erneut prüfen"}
    units = bundle.room_unit_ids
    quote = resources.quote(db, res, {
        "mode": "day", "date_from": day, "date_to": day, "units": list(map(str, units)), "tariff": str(rule.tariff_id),
    }, staff=True, exact_day_rent=(units, rule.tariff_id, amount))
    rents = [line for line in quote["lines"] if line["kind"] == "rent"]
    if (not quote["ok"] or quote["unit_ids"] != set(units) or len(rents) != 1
            or rents[0]["qty"] != 1 or rents[0]["cents"] != amount):
        return {"label": "Für diesen Nutzungstag ist keine eindeutige Grundmiete berechenbar."}
    return result | {"calculated": True}


def probe_bundle_days(db, res, bundle_id, data, sources):
    """Use the shared sourced-day resolver for an exact bundle, not a booking quote."""
    first, last, subsequent = _probe_calendar_range(data)
    if first == last:
        return probe_bundle_day(db, res, bundle_id, data, sources)
    selected = _exact_bundle_selection(db, res, bundle_id, data)
    rows = []
    for day, usage, result, _ in _daily_rule_results(
            res, selected, first, last, subsequent, _bundle_rules(db, res, bundle_id), sources):
        row = dict(result, day=day, usage=usage)
        if not row.get("source_url"):
            row.pop("source_locator", None)
        rows.append(row)
    return _sum_probed_days(rows)


def booking_base_preview(res, data, rules, sources, *, fingerprints=None):
    """Diagnose für genau einen Buchungstag; kein Angebot und keine Buchungsprüfung.

    Maßgeblich ist die Auswahl vor jeder Legacy-Normalisierung. Insbesondere sind
    eine explizite Gesamtbuchung und die Auswahl aller Einzelräume nicht dasselbe.
    """
    day = when(data.get("date_from") or "")
    if (data.get("mode") != "day" or
            when(data.get("date_to") or day) != day):
        raise ValueError("Die Buchungsgrundpreis-Probe gilt für genau einen ganzen Nutzungstag.")

    units = data.getlist("units") if hasattr(data, "getlist") else data.get("units", ())
    scope = data.get("room_scope")
    if scope == "whole" and isinstance(units, (list, tuple)) and not units:
        room = "all"
    elif scope == "unit" and isinstance(units, (list, tuple)) and len(units) == 1:
        room = str(units[0])
        if room == "all" or room not in room_choices(res):
            raise ValueError("Bitte einen Teilraum dieser Ressource wählen.")
    else:
        raise ValueError("Bitte ausdrücklich die ganze Ressource oder genau einen Teilraum wählen.")

    result, rule = _resolve(res, {"tariff_id": data.get("tariff"), "room_key": room,
                                  "usage": data.get("usage"), "am": day},
                            rules, sources, fingerprints=fingerprints)
    if rule is None or result["state"] in ("manual", "event", "individual","quota","periodic"):
        return result
    amount = result["amount_cents"]
    if not (type(amount) is int and ((result["state"] == "fixed" and amount > 0) or
                                    (result["state"] == "free" and amount == 0))):
        return {"state": "manual", "amount_cents": None, "label": "Preisstatus und Betrag erneut prüfen"}
    identity = (rule.id, rule.resource_id, rule.tariff_id, rule.room_key, rule.usage_key, rule.state,
                amount, rule.valid_from, rule.valid_until, rule.law_id, rule.source_anchor,
                rule.source_locator, rule.source_digest)
    if "policy_evidence" in result:
        identity += (result["policy_evidence"],)
    rule_revision = sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()
    return result | {"rule_id": rule.id, "rule_revision": rule_revision}


def quote_reviewed_day(db, res, data, rules, sources, *, fingerprints=None, exclude_id=None):
    """Berechnet einen explizit gewählten Regelsatz intern, ohne Buchung/Festsetzung."""
    rules = tuple(rules)
    exact = booking_base_preview(res, data, rules, sources, fingerprints=fingerprints)
    if "rule_revision" not in exact:
        return None
    units = data.getlist("units") if hasattr(data, "getlist") else data.get("units", ())
    room = str(units[0]) if data.get("room_scope") == "unit" else "all"
    quote = resources.quote(db, res, data, staff=True, exclude_id=exclude_id,
                            exact_day_rent=(room, int(data["tariff"]), exact["amount_cents"]))
    rule = next(row for row in rules if row.id == exact["rule_id"])
    return quote | {"rule_id": exact["rule_id"], "rule_revision": exact["rule_revision"],
                    "law_id": rule.law_id, "source_anchor": rule.source_anchor, "source_digest": rule.source_digest,
                    "source_locator": exact["source_locator"]}


def native_request_rooms(db, res):
    """Use the existing room model and only configured, consistent bundles."""
    choices = room_choices(res)
    names = {unit.id: unit.name for unit in res.parts}
    configured = select(ResourceBundlePriceRule.bundle_id).where(
        ResourceBundlePriceRule.resource_id == res.id
    ).distinct()
    for bundle in list_valid_bundles(db, res.id, configured):
        if set(bundle.room_unit_ids) <= names.keys():
            choices[bundle_room_key(bundle.id)] = "Raumbündel: " + " + ".join(names[i] for i in bundle.room_unit_ids)
    return choices


def _quote_bundle_request(db, res, bundle, selected, day, persons, *, exclude_id=None):
    result, rule = _resolve_selected(res, {"am": day}, _bundle_rules(db, res, bundle.id),
                                     source_choices(db, res), selected)
    amount = result.get("amount_cents")
    if (rule is None or type(amount) is not int or
            not ((result["state"] == "fixed" and amount > 0) or (result["state"] == "free" and amount == 0))):
        return None
    ids = bundle.room_unit_ids
    quote = resources.quote(db, res, {"mode": "day", "date_from": day, "date_to": day,
                                    "units": list(map(str, ids)), "tariff": str(rule.tariff_id), "persons": persons},
                            staff=True, exclude_id=exclude_id, exact_day_rent=(ids, rule.tariff_id, amount))
    if quote["unit_ids"] != set(ids):
        return None
    identity = ("bundle-day-v1", res.id, bundle.id, ids, rule.id, rule.tariff_id, rule.usage_key,
                rule.state, amount, rule.valid_from, rule.valid_until, rule.law_id,
                rule.source_anchor, rule.source_locator, rule.source_digest)
    if "policy_evidence" in result:
        identity += (result["policy_evidence"],)
    rule_revision = sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()
    return quote | {"rule_id": rule.id, "rule_revision": rule_revision, "law_id": rule.law_id,
                    "source_anchor": rule.source_anchor, "source_digest": rule.source_digest,
                    "source_locator": result["source_locator"]}


def resolve_dated_extra_rules(daily_rows,known_extras):
    """Combine only explicit, attributable auxiliary charges across a day profile.

    Uniform policies retain their existing event-level interpretation. Mixed policies
    must describe every day, including an explicit exclusion; otherwise there is no
    basis for assuming a charge, or its absence.
    """
    days=[day for day,_,_,_ in daily_rows]
    maps=[{x["extra_id"]:x for x in result.get("extra_rules") or []} for _,_,result,_ in daily_rows]
    out=[]
    for eid in sorted(set().union(*(set(x) for x in maps))):
        rows=[m.get(eid) for m in maps]
        ex=known_extras.get(eid)
        if ex is None:raise ResourceInputError("Eine belegte Zusatzleistung ist nicht mehr verfügbar.")
        if all(row==rows[0] for row in rows):
            out.append(rows[0]);continue
        if any(row is None for row in rows):
            raise ResourceInputError(f"Für „{ex.name}“ muss jeder Nutzungstag ausdrücklich belegt oder ausgeschlossen sein.")
        if (ex.stock is not None or ex.min_cents or ex.max_cents or ex.cancel_rule=="only" or
            any(row.get("actual") or row.get("tier_tail") for row in rows)):
            raise ResourceInputError(f"Unterschiedliche Zusatzleistungsregeln für „{ex.name}“ benötigen eine gesonderte Bestands-, Grenz- oder Istkostenprüfung.")
        active=[row for row in rows if row["mode"]!="excluded"]
        if len({row["mode"] for row in active})>1:
            raise ResourceInputError(f"Pflicht- und Wahlleistung für „{ex.name}“ dürfen nicht ohne gesonderte Tagesauswahl gemischt werden.")
        if len(active)>1 and not (ex.per=="day" or ex.per in resources.PERSON_PER and all(row.get("daily_person") for row in active)):
            raise ResourceInputError(f"„{ex.name}“ ist keine eindeutig tageweise berechnete Zusatzleistung. Mehrere unterschiedliche einmalige Regelpreise bitte gesondert prüfen.")
        if active and ex.per not in ("once","piece","day")+resources.PERSON_PER:
            raise ResourceInputError(f"„{ex.name}“ benötigt einen gesondert belegten Stundenzeitraum.")
        if any(row.get("daily_person") for row in active) and ex.per not in resources.PERSON_PER:
            raise ResourceInputError(f"„{ex.name}“ ist kein belegter Personenpreis je Nutzungstag.")
        representative=active[0] if active else rows[0]
        out.append({"extra_id":eid,"mode":representative["mode"],"unit_cents":None,
                    "source_locator":representative["source_locator"],
                    "daily_schedule":[{"day":day}|row for day,row in zip(days,rows)]})
    return out


def resolve_rule_rent_plan(db, res, bundle, selected, first, last, follow_usage, persons="0", price_choice="", *, individual_decision=None, actor_id=None, individual_pending=False, deposit_decision=None, duration_context=None,club=None,exclude_id=None,participant_data=None,daily_usages=None):
    """Exact selected daily/duration amounts and provenance, without booking or payment."""
    tariff_id, room, usage, _ = selected
    rules = _bundle_rules(db, res, bundle.id) if bundle is not None else list_rules(db, res)
    sources, fingerprints = source_choices(db, res), {}
    room_ids = bundle.room_unit_ids if bundle is not None else (() if room == "all" else (int(room),))
    if individual_pending and (individual_decision is not None or deposit_decision is not None or actor_id is not None):
        raise ResourceInputError("Unbepreiste Anfrage und Preisentscheidung müssen getrennt bleiben.")
    proof = []
    daily_rows = list(_daily_rule_results(res, selected, first, last, follow_usage, rules, sources, fingerprints=fingerprints,daily_usages=daily_usages))
    windows=[result.get("day_window") for _,_,result,_ in daily_rows]
    if any(w!=windows[0] for w in windows):
        raise ResourceInputError("Ein zusammenhängender Zeitraum braucht dasselbe belegte Tageszeitfenster für alle Nutzungstage.")
    day_window=windows[0]
    payment_terms_rows=[result.get("payment_terms") for _,_,result,_ in daily_rows]
    if any(row!=payment_terms_rows[0] for row in payment_terms_rows):
        raise ResourceInputError("Eine gemeinsame Buchung braucht dieselben belegten Fälligkeitstermine für alle Nutzungstage.")
    payment_terms=payment_terms_rows[0]
    priority_rows=[result.get("priority_review") for _,_,result,_ in daily_rows]
    if any(row!=priority_rows[0] for row in priority_rows):
        raise ResourceInputError("Eine zusammenhängende Nutzung benötigt eine einheitliche belegte Vorrangregel.")
    priority_review=priority_rows[0]
    if duration_context and day_window:raise ResourceInputError("Ein Tageszeitfenster gilt nicht für Stunden- oder Blockbuchungen.")
    from . import res_clubs
    club_billing=res_clubs.billing_proof(res,club) if club is not None else None
    participant_rules=[result.get("participants") for _,_,result,_ in daily_rows]
    participant_evidence=None
    if any(participant_rules):
        if not all(p==participant_rules[0] for p in participant_rules):
            raise ResourceInputError("Die Teilnehmerregeln müssen für den gesamten Zeitraum eindeutig übereinstimmen.")
        participant_evidence=participants.checked(participant_rules[0],daily_rows[0][3],participant_data,
                           (participant_data or {}).get("persons"),price_choice)
        persons=str(participant_evidence["total"])
    elif participants.values_from(participant_data or {}):
        raise ResourceInputError("Für diese Auswahl sind keine Teilnehmerkategorien vorgesehen.")
    quota_proof=quota_summary=periodic_proof=periodic_summary=None
    quota_rows=[result.get("annual_quota") for _,_,result,_ in daily_rows]
    periodic_rows=[(result,rule) for _,_,result,rule in daily_rows if result["state"]=="periodic"]
    if periodic_rows:
        if len(periodic_rows)!=len(daily_rows) or len({r.id for _,r in periodic_rows})!=1 or duration_context or individual_pending:
            raise ResourceInputError("Eine Vertragsnutzung muss vollständig derselben belegten Periodenregel entsprechen.")
        from . import resource_periodic_agreements as agreements
        periodic_proof,periodic_summary=agreements.checked_booking(db,res,club,periodic_rows[0][1],first,last)
    elif any(quota_rows):
        if not all(q==quota_rows[0] for q in quota_rows) or duration_context or individual_pending:
            raise ResourceInputError("Ein Jahresfreikontingent gilt nur für einen einheitlich belegten Nutzungsanlass.")
        quota_proof,quota_summary=quotas.checked(db,res,quota_rows[0],club,first,last,exclude_id=exclude_id)
    elif club is not None and club.tariff_name:
        tariff=next(t for t in res.tariffs if t.id==tariff_id)
        if tariff.name.strip().casefold()!=club.tariff_name.strip().casefold():
            raise ResourceInputError("Bitte den für dieses Vereinskonto hinterlegten Tarif ausdrücklich auswählen.")
    duration=None
    if duration_context:
        if len(daily_rows)!=1 or price_choice or individual_decision is not None:
            raise ResourceInputError("Bitte einen einzelnen belegten Stunden- oder Blocktarif wählen.")
        result,rule=daily_rows[0][2:]
        span=duration_context["span"]
        if rule is None or result["state"]!="duration" or result["duration_policy"]["mode"]!=span["mode"]:
            raise ResourceInputError("Für diese Buchungsart fehlt eine eindeutig belegte Dauerpreisregel.")
        duration=policies.duration_component(result["duration_policy"],span["minutes"],len(span["blocks"]))
    elif any(result["state"]=="duration" for _,_,result,_ in daily_rows):
        raise ResourceInputError("Diese Preisregel gilt nur für einen ausdrücklich gewählten Stunden- oder Blockzeitraum.")
    individual=None
    individuals=[(result,rule) for _,_,result,rule in daily_rows if result["state"]=="individual" and rule is not None]
    if individuals:
        if len(daily_rows)!=1 or price_choice:
            raise ResourceInputError("Einzelfallentscheidungen sind zunächst für genau einen Nutzungstag möglich.")
        result,rule=individuals[0]
        context={"policy":result["individual_policy"],"source_locator":result["source_locator"],
                 "source_url":result["source_url"],"day":first.isoformat()}
        if individual_pending:
            checked=None
        elif actor_id is None:
            raise ResourceInputError("Für diese Preisregel ist ein individuelles Preisangebot der Verwaltung erforderlich.")
        elif individual_decision is None:
            raise IndividualDecisionRequired(context)
        else:
            checked=policies.checked_individual_decision(result["individual_policy"],individual_decision,actor_id)
        individual={"rule_id":rule.id,"law_id":rule.law_id,"source_locator":result["source_locator"],
                    "source_digest":rule.source_digest,"source_anchor":rule.source_anchor,
                    "policy":result["individual_policy"],"decision":checked,"day":first.isoformat()}
        if individual_pending: individual["pending"]=True
    elif individual_decision is not None:
        raise ResourceInputError("Für diese Preisregel ist keine Einzelfallentscheidung vorgesehen.")
    events = [(result,rule) for _,_,result,rule in daily_rows if result["state"]=="event" and rule is not None]
    event = None
    if events:
        # A once-per-event rule must govern the entire explicitly selected period.
        if len(events)!=len(daily_rows) or len({rule.id for _,rule in events})!=1:
            raise ResourceInputError("Eine Veranstaltungspauschale braucht dieselbe belegte Regel für alle Nutzungstage.")
        ep=events[0][0]["event_policy"]
        event=participants.apply_minimum(ep,policies.event_component(ep,persons,price_choice,participant_evidence))
    elif price_choice:
        raise ResourceInputError("Für diese Tarifregel ist kein Wahlpreis vorgesehen.")
    for index,(day, daily_usage, result, rule) in enumerate(daily_rows):
        amount = result.get("amount_cents")
        if quota_proof is not None or periodic_proof is not None:
            amount=0
        elif duration is not None:
            amount=duration["amount_cents"]
        elif individual is not None:
            # Internal intake adapter only; discarded before any public price or proposal.
            amount=0 if individual_pending else individual["decision"]["amount_cents"]
        elif event is not None:
            amount=event["cents"] if index==0 else 0
        elif (rule is None or type(amount) is not int or
                not ((result["state"] == "fixed" and amount > 0) or (result["state"] == "free" and amount == 0))):
            raise ResourceInputError(f"Kein eindeutig belegter Buchungspreis für {day}. Die Anfrage wird nicht angelegt.")
        identity = ("span-day-v1", res.id, room, room_ids, day, rule.id, rule.tariff_id, rule.usage_key,
                    rule.state, amount, rule.valid_from, rule.valid_until, rule.law_id,
                    rule.source_anchor, rule.source_locator, rule.source_digest)
        if "policy_evidence" in result:
            identity += (result["policy_evidence"],)
        if quota_proof:identity+=(quota_proof,)
        if periodic_proof:identity+=(periodic_proof,)
        if club_billing:identity+=(club_billing,)
        if participant_evidence:identity+=(participant_evidence,)
        extra={"periodic_included":True} if periodic_proof else {}
        if duration is not None:
            identity+= (result["duration_policy"],duration,duration_context["selection"],duration_context["span"]["start"].isoformat(),duration_context["span"]["end"].isoformat())
            extra={"duration_component":duration}
        if individual is not None:
            identity += (individual,)
        if event is not None:
            identity += (result["event_policy"],event,index==0)
            extra={"event_component":event} if index==0 else {"event_included":True}
            if event.get("deferred_rent"):
                extra["deferred_rent"]=True
        proof.append({"rule_id": rule.id, "rule_revision": sha256(json.dumps(identity, ensure_ascii=False)
                                                                .encode("utf-8")).hexdigest(),
                      "law_id": rule.law_id, "source_anchor": rule.source_anchor,
                      "source_digest": rule.source_digest, "source_locator": duration["selected_tier"]["source_locator"] if duration else event["selected_tier"]["source_locator"]
                      if event and "selected_tier" in event else result["source_locator"],
                      "day": day, "usage": daily_usage, "rent_cents": amount,**extra})
    deposit=None
    first_schedule=daily_rows[0][2].get("deposit_schedule")
    if first_schedule:
        if (periodic_proof or event and event.get("deferred_rent")) and any(row["kind"]=="percent" and row["from"]<=first.isoformat() and
                (not row["until"] or first.isoformat()<row["until"]) for row in first_schedule):
            raise ResourceInputError("Eine Prozentkaution auf die separate Vertragsgebühr muss gesondert geprüft werden." if periodic_proof else "Eine Prozentkaution auf die noch unbekannte Eintrittsmiete kann nicht vorab berechnet werden.")
        deposit=policies.deposit_on_day(first_schedule,first.isoformat(),sum(row["rent_cents"] for row in proof),
                                       decision=deposit_decision, actor_id=actor_id,pending=individual_pending)
        deposit["rule_id"]=daily_rows[0][3].id
        deposit["law_id"]=daily_rows[0][3].law_id
        proof[0]["rule_revision"]=sha256(json.dumps((proof[0]["rule_revision"],deposit),ensure_ascii=False,sort_keys=True).encode("utf-8")).hexdigest()
    elif periodic_proof and res.deposit_cents:
        raise ResourceInputError("Für die Vertragsnutzung muss die Kaution ausdrücklich getrennt belegt werden.")
    elif deposit_decision is not None:
        raise ResourceInputError("Für diese Preisregel ist keine Kautionsanordnung vorgesehen.")
    elif any(result.get("deposit_schedule") for _,_,result,_ in daily_rows[1:]):
        raise ResourceInputError("Bitte die maßgebliche Kautionsregel für den ersten Nutzungstag hinterlegen.")
    known_extras={x.id:x for x in res.extras if x.active}
    extra_rules=resolve_dated_extra_rules(daily_rows,known_extras)
    ticket_extras=[row for row in extra_rules if row.get("actual",{}).get("method")=="tickets"]
    if len(ticket_extras)>1 or ticket_extras and event and event.get("deferred_rent"):
        raise ResourceInputError("Eintrittsentgelt darf nicht ohne getrennt belegte Bemessungsgrundlage mehrfach festgesetzt werden.")
    extra_evidence=[]
    for item in extra_rules:
        ex=known_extras.get(item["extra_id"])
        if ex is None:
            raise ResourceInputError("Eine belegte Zusatzleistung ist nicht mehr verfügbar.")
        if item.get("tier_tail"):resources.validate_tier_tail(ex,item["tier_tail"])
        if item.get("daily_person") and (ex.per not in resources.PERSON_PER or ex.min_cents or ex.max_cents or ex.cancel_rule=="only"):
            raise ResourceInputError("Die belegte Zusatzleistung je Nutzungstag ist nicht mehr eindeutig.")
        extra_evidence.append(item | {"extra_name":ex.name,"unit":ex.per,
             "effective_unit_cents":None if item.get("actual") or item.get("daily_schedule") else ex.price_cents if item["unit_cents"] is None else item["unit_cents"],
             "min_cents":ex.min_cents,"max_cents":ex.max_cents,"per_n":ex.per_n,"max_qty":ex.max_qty,
             "tiers":resources.tiers(ex) if ex.per=="tier" else [],"cancel_rule":ex.cancel_rule,"cancel_days":ex.cancel_days})
    if extra_evidence:
        proof[0]["rule_revision"]=sha256(json.dumps((proof[0]["rule_revision"],extra_evidence),
                                        ensure_ascii=False,sort_keys=True).encode("utf-8")).hexdigest()
    notice_rows=[]
    for d,_,result,rule in daily_rows:
        notice=result.get("notice")
        notice_rows.append({"day":d,"policy":notice,"law_id":rule.law_id,"source_anchor":rule.source_anchor,"source_digest":rule.source_digest})
    notice_proof=None
    if any(row["policy"] is not None for row in notice_rows):
        notice_proof={"rows":notice_rows,"fallback_hours":res.min_notice_hours or 0 if any(row["policy"] is None for row in notice_rows) else None}
        proof[0]["rule_revision"]=sha256(json.dumps((proof[0]["rule_revision"],notice_proof),ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    cancellation=daily_rows[0][2].get("cancellation")
    if any((result.get("cancellation") or None)!=(cancellation or None) for _,_,result,_ in daily_rows[1:]):
        raise ResourceInputError("Für die gesamte Buchung muss dieselbe belegte Absageregel gelten.")
    if cancellation:
        if periodic_proof and any(row["method"]=="percent" for row in cancellation["rows"]):
            raise ResourceInputError("Eine prozentuale Absagegebühr auf die separat abgerechnete Vertragsmiete muss fachlich getrennt geprüft werden.")
        cancellation={"policy":cancellation,"sources":[{"law_id":d["law_id"],"source_anchor":d["source_anchor"],
             "source_digest":d["source_digest"],"day":d["day"]} for d in proof],
             "payment_methods":res.pay_methods or "transfer","cost_center":res.cost_center}
        proof[0]["rule_revision"]=sha256(json.dumps((proof[0]["rule_revision"],cancellation),ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    scope = room_ids if bundle is not None else room
    return {"scope": scope, "room_key": room, "room_ids": room_ids, "tariff_id": tariff_id,
            "first": first.isoformat(), "last": last.isoformat(), "day_proof": proof, "event":event, "deposit_proof":deposit, "extra_rules":extra_rules, "extra_evidence":extra_evidence, "individual_proof":individual,"cancellation":cancellation,
            "duration":duration,"duration_context":duration_context,"notice_proof":notice_proof,"quota_proof":quota_proof,"quota_summary":quota_summary,"periodic_proof":periodic_proof,"periodic_summary":periodic_summary,"club_billing":club_billing,"person_evidence":participant_evidence,"day_window":day_window,"payment_terms":payment_terms,"priority_review":priority_review,"person_total":int(persons) if participant_evidence else None,
            "rule_revision": sha256(json.dumps(proof, ensure_ascii=False).encode("utf-8")).hexdigest()}


def check_notice(proof,reference_at,start):
    if not proof:return
    day=to_local(reference_at).date()
    for row in proof["rows"]:
        policy=row["policy"]
        if policy is not None and (date.fromisoformat(row["day"])-day).days<policy["calendar_days"]:
            raise ResourceInputError(f'Antragsfrist: mindestens {policy["calendar_days"]} Kalendertage vor {row["day"]} ({policy["source_locator"]}).')
    if proof["fallback_hours"] is not None and start < reference_at+timedelta(hours=proof["fallback_hours"]):
        raise ResourceInputError(f'Für nicht ausdrücklich belegte Fristabschnitte gelten mindestens {proof["fallback_hours"]} Stunden Vorlauf.')


def quote_rule_rent_plan(db, res, plan, persons, *, public_data=None, native_extra_data=None, exclude_id=None,request_at=None,wait_token=""):
    """Use the ordinary booking engine for availability, extras and deposit."""
    if plan.get("person_total") is not None:persons=str(plan["person_total"])
    data = {"mode": "day", "date_from": plan["first"], "date_to": plan["last"],
            "units": list(map(str, plan["room_ids"])), "tariff": str(plan["tariff_id"]), "persons": persons}
    duration_context=plan.get("duration_context")
    if duration_context:
        selection=duration_context["selection"]
        data.update(mode=selection["mode"],date=plan["first"],time_from=selection.get("time_from",""),time_to=selection.get("time_to",""),
                    blocks=json.loads(selection["block_ids"]) if selection.get("block_ids") else [])
    selection_data=public_data if public_data is not None else (native_extra_data or {})
    if selection_data:
        known = {f"extra_{extra.id}" for extra in res.extras if extra.active}
        if any(str(key).startswith("extra_") and key not in known for key in selection_data):
            raise ResourceInputError("Eine ausgewählte Zusatzleistung ist nicht mehr verfügbar.")
        for extra in res.extras:
            key = f"extra_{extra.id}"
            if key not in selection_data:
                continue
            raw = str(selection_data.get(key) or "0")
            if hasattr(selection_data, "getlist") and len(selection_data.getlist(key)) != 1:
                raise ResourceInputError("Bitte jede Zusatzleistung genau einmal auswählen.")
            if not re.fullmatch(r"[0-9]{1,6}", raw) or int(raw) > max(1, extra.max_qty or 1) or not extra.active:
                raise ResourceInputError("Bitte eine gültige verfügbare Zusatzleistung wählen.")
            data[key] = raw
    if public_data is None:
        overrides={row["extra_id"]:row["mode"] for row in plan["extra_rules"]}
        required_input={f"extra_{x.id}" for x in res.extras if x.active and overrides.get(x.id)!="excluded" and (
            overrides.get(x.id)=="optional" or x.id not in overrides and not x.mandatory and x.cancel_rule!="only"
            or x.max_qty>1 and x.per in ("piece","day","hour","hour_up"))}
        if not required_input<=set(selection_data):
            raise ResourceInputError("Optionale Regelzusatzleistungen müssen ausdrücklich in der Buchungsanfrage ausgewählt werden.")
    proof = plan["day_proof"]
    exact=(plan["scope"],plan["tariff_id"],tuple(row["rent_cents"] for row in proof))
    expected=None
    if duration_context:
        span=duration_context["span"]
        expected={"mode":span["mode"],"start":span["start"],"end":span["end"],"minutes":span["minutes"],
                  "blocks":[str(x.get("id")) for x in span["blocks"]]}
    if plan.get("notice_proof"):
        span=resources.span(res,data,checked_day_window=plan.get("day_window"))
        if span["start"] and not span["errors"]:
            check_notice(plan["notice_proof"],request_at or utcnow(),span["start"])
    quote = resources.quote(db, res, data, staff=public_data is None, exclude_id=exclude_id,
                            checked_public_rent=public_data is not None,
                            exact_deposit_cents=plan["deposit_proof"]["amount_cents"] if plan["deposit_proof"] else None,
                            checked_extra_rules=plan["extra_rules"],
                            exact_day_rent=exact if expected is None else None,
                            exact_duration_rent=exact+(expected,) if expected is not None else None,
                            notice_override=bool(plan.get("notice_proof") and plan["notice_proof"]["fallback_hours"] is None),
                            request_at=request_at,wait_token=wait_token,checked_day_window=plan.get("day_window"))
    if quote["unit_ids"] != (set(plan["room_ids"]) or None):
        raise ResourceInputError("Die Raumoption ist nicht mehr verfügbar.")
    if plan["event"] is not None and quote["lines"]:
        rents=[line for line in quote["lines"] if line["kind"]=="rent"]
        if len(rents)!=len(proof):
            raise ResourceInputError("Veranstaltungspreis kann nicht vollständig berechnet werden.")
        for i,line in enumerate(rents):
            if i==0:
                event=plan["event"]
                line.update(label=line["label"]+" · Veranstaltungspreis",qty=event["qty"],
                            unit_cents=event["unit_cents"],unit=event["unit"])
                if event.get("minimum_adjustment") or event.get("participants") and (
                    event["participants"]["category_rates_cents"] or event["cents"]!=event["qty"]*event["unit_cents"]):
                    line.update(qty=1,unit_cents=event["cents"],unit="Veranstaltung",
                          label=line["label"]+(" · belegter Mindestbetrag" if event.get("minimum_adjustment") else " · Teilnehmerkategorien"))
            else:
                line["label"] += " · Im Veranstaltungspreis enthalten"
            if plan["event"].get("deferred_rent"):
                line["deferred_rent"]=True
                line["label"]="Eintrittsabhängige Grundmiete – noch offen" if i==0 else "Im später festgesetzten Veranstaltungspreis enthalten"
    if plan.get("duration") and quote["lines"]:
        component=plan["duration"]
        rents=[line for line in quote["lines"] if line["kind"]=="rent"]
        if len(rents)!=1:
            raise ResourceInputError("Der Dauerpreis kann nicht vollständig berechnet werden.")
        label={"hour_started":f'{component["qty"]} angefangene Stunde(n)',"hour_exact":f'{component["minutes"]} Minuten',
               "block_count":f'{component["qty"]} Zeitblöcke',"flat":"Nutzungspauschale","free":"Ausdrücklich unentgeltlich"}[component["method"]]
        rents[0].update(label=rents[0]["label"]+" · "+label,qty=component["qty"],unit_cents=component["unit_cents"])
    if plan.get("quota_proof"):
        for i,line in enumerate(x for x in quote["lines"] if x["kind"]=="rent"):
            line["label"] += " · Jahresfreinutzung " + str(plan["quota_proof"]["year"]) if i==0 else " · im Jahresfreikontingent enthalten"
    if plan.get("periodic_proof"):
        for line in (x for x in quote["lines"] if x["kind"]=="rent"):
            line["label"] += " · im Nutzungsvertrag enthalten – separat abgerechnet"
    result = quote | {"day_proof": proof, "rule_revision": plan["rule_revision"]}
    if plan.get("duration"):
        result["duration_component"]=plan["duration"]
        result["duration_selection"]=duration_context["selection"]
    if plan["event"] and plan["event"].get("deferred_rent"):
        result["deferred_extras"].insert(0,{"extra_id":0,"name":"Grundmiete nach tatsächlichem Eintritt",
            "actual":plan["event"]["actual"],"source_locator":proof[0]["source_locator"]})
    if plan["event"] is not None: result["event_component"] = plan["event"]
    if plan["deposit_proof"] is not None: result["deposit_proof"] = plan["deposit_proof"]
    if plan["extra_rules"]: result["extra_rule_evidence"] = plan["extra_evidence"]
    if result.get("deferred_extras"):
        result["deferred_extras"]=[row | {"sources":[{"law_id":d["law_id"],"source_anchor":d["source_anchor"],
             "source_digest":d["source_digest"],"day":d["day"],"source_locator":row["source_locator"]} for d in proof]}
             for row in result["deferred_extras"]]
    if plan["individual_proof"]: result["individual_proof"] = plan["individual_proof"]
    if plan.get("cancellation"):result["cancellation"]=plan["cancellation"]
    if plan.get("notice_proof"):result["notice_proof"]=plan["notice_proof"]
    if plan.get("day_window"):result["day_window"]=plan["day_window"]
    if plan.get("priority_review"):result["priority_review"]=policies.priority_rules.quote_snapshot(plan["priority_review"],proof)
    if plan.get("payment_terms"):
        result["payment_terms"]=policies.payment_terms.quote_snapshot(res,result,plan["payment_terms"],proof,plan.get("club_billing"),plan.get("periodic_proof"))
        result["rule_revision"]=sha256(json.dumps((result["rule_revision"],result["payment_terms"]),ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    if plan.get("quota_proof"):result.update(quota_proof=plan["quota_proof"],quota_summary=plan["quota_summary"])
    if plan.get("periodic_proof"):result.update(periodic_proof=plan["periodic_proof"],periodic_summary=plan["periodic_summary"])
    if plan.get("club_billing"):result["club_billing"]=plan["club_billing"]
    if plan.get("person_evidence"):result["person_evidence"]=plan["person_evidence"]
    if native_extra_data: result["native_extra_values"] = dict(native_extra_data)
    return result


def _quote_span_request(db, res, bundle, selected, first, last, follow_usage, persons, *, exclude_id=None, price_choice="", native_extra_data=None, individual_decision=None, actor_id=None, deposit_decision=None,request_at=None,club=None,participant_data=None,daily_usages=None):
    return quote_rule_rent_plan(db, res, resolve_rule_rent_plan(db, res, bundle, selected, first, last, follow_usage, persons, price_choice, individual_decision=individual_decision, actor_id=actor_id,deposit_decision=deposit_decision,club=club,exclude_id=exclude_id,participant_data=participant_data,daily_usages=daily_usages), persons, exclude_id=exclude_id, native_extra_data=native_extra_data,request_at=request_at)


def rule_waitlist_candidate(q):
    """Busy alone is not a price error; closures, invalid dates and eligibility still block."""
    return bool(q.get("busy") and q.get("errors") and all(e.startswith(("Belegt:","Vorgemerkt für die Warteliste")) for e in q["errors"]))


def quote_rule_booking(db, res, values, *, exclude_id=None,request_at=None,club=None,allow_busy=False,wait_token=""):
    """Verified public candidate. The public route cannot supply a decision or pending flag."""
    return _quote_public_rule_request(db,res,values,exclude_id=exclude_id,request_at=request_at,club=club,allow_busy=allow_busy,wait_token=wait_token)


def quote_individual_rule_candidate(db,res,values,*,pending=False,decision=None,actor_id=None,exclude_id=None,deposit_decision=None,request_at=None):
    """Private intake/offer adapter, never called from a direct public quote."""
    if pending == (decision is not None or deposit_decision is not None):
        raise ResourceInputError("Anfrage und Preisentscheidung müssen ausdrücklich getrennt sein.")
    q=_quote_public_rule_request(db,res,values,exclude_id=exclude_id,individual_pending=pending,
                                 individual_decision=decision,actor_id=actor_id,deposit_decision=deposit_decision,request_at=request_at)
    individual=q.get("individual_proof") or {}
    deposit=q.get("deposit_proof") or {}
    if not individual and not deposit.get("selected",{}).get("order_authority"):
        raise ResourceInputError("Keine belegte offene Preis- oder Kautionsentscheidung für diese Auswahl.")
    if pending != bool(individual.get("pending") or deposit.get("pending")):
        raise ResourceInputError("Anfrage und Preisentscheidung müssen ausdrücklich getrennt sein.")
    return q


DURATION_INPUT_FIELDS=("mode","time_from","time_to","block_ids")


def duration_block_options(res):
    all_blocks=resources.blocks(res)
    choices=[]
    for i,first in enumerate(all_blocks):
        for j in range(i,len(all_blocks)):
            chosen=all_blocks[i:j+1]
            ids=[str(b.get("id")) for b in chosen]
            if len(set(ids))!=len(ids) or any(a["end"]!=b["start"] for a,b in zip(chosen,chosen[1:])):
                continue
            names=" + ".join(str(b.get("name") or b.get("label") or b.get("id")) for b in chosen)
            choices.append((json.dumps(ids,ensure_ascii=False,separators=(",",":")),
                            f'{first["start"]}–{chosen[-1]["end"]} · {names}'))
            if len(choices)>=500:return choices
    return choices


def _duration_context(res,values,day):
    mode=values.get("mode")
    if mode not in ("hour","block") or mode not in resources.modes(res):
        raise ResourceInputError("Bitte eine konfigurierte Stunden- oder Blockbuchung wählen.")
    if any(values.get(k) for k in ("bis","folge_nutzung","price_choice")):
        raise ResourceInputError("Stunden- und Blocktarife gelten für einen ausdrücklich gewählten Zeitraum ohne Folgetag oder Wahlpreis.")
    selection={"mode":mode}
    if mode=="hour":
        t1,t2=values.get("time_from",""),values.get("time_to","")
        if not resources.TIME_RE.fullmatch(str(t1)) or not resources.TIME_RE.fullmatch(str(t2)) or values.get("block_ids"):
            raise ResourceInputError("Bitte Beginn und Ende der Stundennutzung wählen.")
        selection|={"time_from":t1,"time_to":t2}
        data={"mode":mode,"date":day,"time_from":t1,"time_to":t2}
    else:
        raw=values.get("block_ids","")
        if values.get("time_from") or values.get("time_to") or not isinstance(raw,str) or len(raw)>5000:
            raise ResourceInputError("Bitte genau eine zusammenhängende Blockauswahl wählen.")
        try:
            chosen=json.loads(raw)
            if type(chosen) is not list or not chosen or any(type(x) is not str for x in chosen) or len(set(chosen))!=len(chosen):
                raise ValueError
        except (ValueError,TypeError):
            raise ResourceInputError("Bitte eine gültige Blockauswahl wählen.") from None
        selection["block_ids"]=json.dumps(chosen,ensure_ascii=False,separators=(",",":"))
        data={"mode":mode,"date":day,"blocks":chosen}
    span=resources.span(res,data)
    if span["errors"] or not span["start"] or not span["end"]:
        raise ResourceInputError(" ".join(span["errors"]) or "Ungültiger Zeitraum.")
    if span["minutes"]!=int((span["end"]-span["start"]).total_seconds()//60):
        raise ResourceInputError("Zeitumstellungen benötigen einen gesondert geprüften Dauerpreis.")
    start,end=to_local(span["start"]),to_local(span["end"])
    if mode=="block":
        if ([str(x.get("id")) for x in span["blocks"]]!=chosen
                or any(a["end"]!=b["start"] for a,b in zip(span["blocks"],span["blocks"][1:]))):
            raise ResourceInputError("Die Blockauswahl ist nicht vollständig, zeitlich lückenlos oder hat sich geändert.")
        t1,t2=span["blocks"][0]["start"],span["blocks"][-1]["end"]
    if start.strftime("%H:%M")!=t1 or end.strftime("%H:%M")!=t2 or any(
            x.replace(fold=0).utcoffset()!=x.replace(fold=1).utcoffset() for x in (start,end)):
        raise ResourceInputError("Der Zeitraum ist wegen einer Zeitumstellung nicht eindeutig.")
    if start.date()!=end.date() and end.strftime("%H:%M")!="00:00":
        raise ResourceInputError("Nutzung über Mitternacht benötigt eine eigene belegte Preisregel.")
    return {"selection":selection,"span":span}


def quote_duration_request(db,res,values,*,public,actor_id=None,deposit_decision=None,exclude_id=None,individual_pending=False,request_at=None,club=None,allow_busy=False,wait_token=""):
    """Reuse the ordinary source/room/extra/deposit engine for an exact time span."""
    from .payments import MAX_CENTS
    from . import res_wait
    if values.get("daily_usages"):
        raise ResourceInputError("Ein Tagesprofil gilt nur für zusammenhängende Tagesbuchungen.")
    if not res.active or res.mode!="request" or public and not res.public:
        raise ResourceInputError("Diese Ressource ist nicht für geprüfte Zeitbuchungen verfügbar.")
    if hasattr(values,"getlist") and any(len(values.getlist(k))>1 for k in (*DURATION_INPUT_FIELDS,"am","room_key","tariff_id","usage","persons")):
        raise ResourceInputError("Bitte jede Auswahl genau einmal übermitteln.")
    day=when(values.get("am") or "")
    first=date.fromisoformat(day)
    if first<to_local(utcnow()).date() or first==date.max:
        raise ResourceInputError("Bitte einen anstehenden Nutzungstag wählen.")
    context=_duration_context(res,values,day)
    room=values.get("room_key") or ""
    bundle=None
    match=re.fullmatch(r"bundle:([1-9][0-9]{0,18})",room)
    if match:
        bid=int(match[1])
        bundle=load_bundle(db,res.id,bid) if bid<2**63 else None
        if bundle is None:raise ResourceInputError("Das ausgewählte Raumbündel ist nicht verfügbar.")
        selected=_selection(res,values,{bundle_room_key(bundle.id)})
    else:
        selected=selection(res,values)
    tariff=next(t for t in res.tariffs if t.id==selected[0])
    persons=str(values.get("persons") or "0")
    if not re.fullmatch(r"[0-9]{1,6}",persons) or int(persons)>100000:
        raise ResourceInputError("Bitte eine gültige Personenzahl angeben.")
    if resources.needs_persons(res) and not int(persons) and not participants.values_from(values):
        raise ResourceInputError("Bitte die Personenzahl für die Pflichtzuschläge angeben.")
    native_extra_data={key:str(value) for key,value in values.items() if key.startswith("extra_")} if not public else None
    plan=resolve_rule_rent_plan(db,res,bundle,selected,first,first,"",persons,
                                actor_id=actor_id,deposit_decision=deposit_decision,duration_context=context,individual_pending=individual_pending,club=club,exclude_id=exclude_id,participant_data=values)
    q=quote_rule_rent_plan(db,res,plan,persons,public_data=values if public else None,
                          native_extra_data=native_extra_data,exclude_id=exclude_id,request_at=request_at,wait_token=wait_token)
    if not q["ok"] and not (public and allow_busy and rule_waitlist_candidate(q)):raise ResourceInputError(" ".join(q["errors"]) or "Der Zeitraum ist nicht verfügbar.")
    if not public and res_wait.holds(db,res,q["unit_ids"],q["start"],q["end"]):
        raise ResourceInputError("Der Zeitraum ist für die Warteliste vorgemerkt.")
    rents=[ln for ln in q["lines"] if ln["kind"]=="rent"]
    if len(rents)!=1 or not 0<=q["deposit"]<=MAX_CENTS or not 0<=q["total"]-q["deposit"]<=MAX_CENTS:
        raise ResourceInputError("Der vollständige Preis kann nicht zuverlässig gespeichert werden.")
    identity=("duration-request-v1",res.id,actor_id if not public else None,selected,q["persons"],
        q["start"].isoformat(),q["end"].isoformat(),q["rule_revision"],q["duration_selection"],q["lines"],q["extras"],q["cancel_only"],q["total"],q["deposit"])
    if native_extra_data:identity+=(tuple(sorted(native_extra_data.items())),)
    if tariff.needs_proof:identity+=(("proof-required",tariff.name,tariff.description),)
    revision=sha256(json.dumps(identity,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    if not public:
        daily=q.pop("day_proof")[0]
        q.update({k:daily[k] for k in ("rule_id","rule_revision","law_id","source_anchor","source_digest","source_locator")})
    return q|{"revision":revision,"usage":selected[2],"room_key":room,"day":day,"rent_cents":rents[0]["cents"]}


def _quote_public_rule_request(db,res,values,*,exclude_id=None,individual_pending=False,individual_decision=None,actor_id=None,deposit_decision=None,request_at=None,club=None,allow_busy=False,wait_token=""):
    """Every choice is explicit; never use legacy rent."""
    from .payments import MAX_CENTS

    if hasattr(values,"getlist") and any(len(values.getlist(k))!=1 for k in values if str(k).startswith("participant_")):
        raise ResourceInputError("Bitte jede Teilnehmerzahl genau einmal angeben.")
    if any(str(key).startswith("decision_") or key in policies.DEPOSIT_DECISION_FIELDS for key in values):
        raise ResourceInputError("Einzelfallentscheidungen sind ausschließlich der Verwaltung vorbehalten.")
    mode=values.get("mode") or "day"
    if values.get("action","") not in (("","preview","book","wait","priority") if allow_busy else ("","preview","book")):
        raise ResourceInputError("Bitte eine einzelne zusammenhängende Anfrage wählen.")
    if mode in ("hour","block"):
        if individual_decision is not None:
            raise ResourceInputError("Einzelfallmieten sind für Dauerbuchungen nicht vorgesehen.")
        raw_units=values.getlist("units") if hasattr(values,"getlist") else values.get("units",[])
        if raw_units:raise ResourceInputError("Bitte eine ausdrücklich konfigurierte Raumoption wählen.")
        return quote_duration_request(db,res,values,public=True,exclude_id=exclude_id,actor_id=actor_id,
                                      deposit_decision=deposit_decision,individual_pending=individual_pending,request_at=request_at,club=club,allow_busy=allow_busy,wait_token=wait_token)
    if not (res.active and res.public and res.mode == "request" and "day" in resources.modes(res)):
        raise ResourceInputError("Diese Ressource ist nicht für geprüfte Tagesanfragen verfügbar.")
    if mode != "day" or values.get("action", "") not in ("", "preview", "book", "wait", "priority") or any(values.get(k) for k in ("time_from","time_to","block_ids")):
        raise ResourceInputError("Bitte eine einzelne zusammenhängende Tagesanfrage wählen.")
    raw_units = values.getlist("units") if hasattr(values, "getlist") else values.get("units", [])
    if raw_units:
        raise ResourceInputError("Bitte eine ausdrücklich konfigurierte Raumoption wählen.")
    day = when(values.get("am") or "")
    first, last = date.fromisoformat(day), date.fromisoformat(when(values.get("bis") or day))
    if first < to_local(utcnow()).date() or last == date.max or not 1 <= (last-first).days+1 <= min(MAX_PROBE_DAYS, max(1, res.max_days)):
        raise ResourceInputError("Bitte einen anstehenden, gültigen Buchungszeitraum wählen.")
    room = values.get("room_key") or ""
    bundle = None
    match = re.fullmatch(r"bundle:([1-9][0-9]{0,18})", room)
    if match:
        bid = int(match[1])
        bundle = load_bundle(db, res.id, bid) if bid < 2**63 else None
        if bundle is None:
            raise ResourceInputError("Das ausgewählte Raumbündel ist nicht verfügbar.")
        selected = _selection(res, values, {bundle_room_key(bundle.id)})
    else:
        selected = selection(res, values)
    tariff = next(t for t in res.tariffs if t.id == selected[0])
    persons = str(values.get("persons") or "0")
    if not re.fullmatch(r"[0-9]{1,6}", persons) or int(persons) > 100000:
        raise ResourceInputError("Bitte eine gültige Personenzahl angeben.")
    follow = (values.get("folge_nutzung") or "").strip()
    if hasattr(values,"getlist") and len(values.getlist("daily_usages"))>1:raise ResourceInputError("Bitte das Tagesprofil genau einmal angeben.")
    daily=daily_usage_profile(values.get("daily_usages"),follow,(last-first).days+1)
    plan = resolve_rule_rent_plan(db, res, bundle, selected, first, last, follow, persons, values.get("price_choice") or "",
                                  individual_pending=individual_pending,individual_decision=individual_decision,actor_id=actor_id,deposit_decision=deposit_decision,club=club,exclude_id=exclude_id,participant_data=values,daily_usages=daily)
    q = quote_rule_rent_plan(db, res, plan, persons, public_data=values, exclude_id=exclude_id,request_at=request_at,wait_token=wait_token)
    if not q["ok"] and not (allow_busy and rule_waitlist_candidate(q)):
        raise ResourceInputError(" ".join(q["errors"]) or "Der Zeitraum ist nicht verfügbar.")
    lines = q["lines"]
    if (len([ln for ln in lines if ln["kind"] == "rent"]) != len(plan["day_proof"])
            or any(type(ln["cents"]) is not int or ln["cents"] <  0 for ln in lines)
            or not 0 <= q["deposit"] <= MAX_CENTS or not 0 <= q["total"] - q["deposit"] <= MAX_CENTS):
        raise ResourceInputError("Der vollständige Preis kann nicht zuverlässig gespeichert werden.")
    revision = sha256(json.dumps(("public-rule-v1", res.id, selected, q["persons"],
        q["start"].isoformat(), q["end"].isoformat(), q["rule_revision"], lines,
        q["extras"], q["cancel_only"], q["total"], q["deposit"]), ensure_ascii=False).encode("utf-8")).hexdigest()
    return q | {"revision": revision, "usage": selected[2], "room_key": room, "day": day,
                "rent_cents": sum(x["rent_cents"] for x in plan["day_proof"])}



def special_event_evidence(q):
    component=q.get("event_component") or {}
    return component if component.get("minimum_rule") or component.get("participants") else {}


def remember_booking_inputs(booking, q):
    component=q.get("event_component") or {}
    choice=component.get("price_choice")
    inputs={"price_choice":choice} if choice else {}
    if q.get("native_extra_values"): inputs["native_extras"]=q["native_extra_values"]
    if q.get("deferred_extras"): inputs["deferred_ack_digest"]=deferred_digest(q["deferred_extras"])
    if q.get("cancellation"):inputs["cancel_policy_digest"]=deferred_digest(q["cancellation"])
    if q.get("duration_selection"):inputs["duration_selection"]=q["duration_selection"]
    if q.get("periodic_proof"):inputs["periodic_ack_digest"]=deferred_digest(q["periodic_proof"])
    if q.get("day_window"):inputs["day_window"]=q["day_window"]
    if q.get("payment_terms"):inputs["payment_terms"]=q["payment_terms"]
    if q.get("priority_review"):inputs["priority_review"]=q["priority_review"]
    if q.get("person_evidence"):
        inputs["participant_values"]=q["person_evidence"]["values"]
    if q.get("club_billing"):
        inputs["club_billing"]=q["club_billing"]
        inputs["club_billing_digest"]=deferred_digest(q["club_billing"])
    booking.rule_inputs_json=json.dumps(inputs,ensure_ascii=False,sort_keys=True)
    booking.deposit_evidence_json=json.dumps(q.get("deposit_proof") or {},ensure_ascii=False,sort_keys=True)
    booking.extra_rule_evidence_json=json.dumps(q.get("extra_rule_evidence") or [],ensure_ascii=False,sort_keys=True)
    booking.individual_evidence_json=json.dumps(q.get("individual_proof") or {},ensure_ascii=False,sort_keys=True)
    booking.deferred_extra_json=json.dumps(q.get("deferred_extras") or [],ensure_ascii=False,sort_keys=True)
    booking.cancel_policy_json=json.dumps(q.get("cancellation") or {},ensure_ascii=False,sort_keys=True)
    booking.notice_proof_json=json.dumps(q.get("notice_proof") or {},ensure_ascii=False,sort_keys=True)
    booking.person_evidence_json=json.dumps(q.get("person_evidence") or {},ensure_ascii=False,sort_keys=True)
    booking.event_price_evidence_json=json.dumps(special_event_evidence(q),ensure_ascii=False,sort_keys=True)
    booking.periodic_agreement_id=(q.get("periodic_proof") or {}).get("agreement_id")
    booking.periodic_proof_json=json.dumps(q.get("periodic_proof") or {},ensure_ascii=False,sort_keys=True)
    booking.annual_quota_id=(q.get("quota_proof") or {}).get("grant_id")
    booking.annual_quota_proof_json=json.dumps(q.get("quota_proof") or {},ensure_ascii=False,sort_keys=True)


def deferred_digest(items):
    return sha256(json.dumps(items,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def deferred_ack_current(booking,q):
    inputs=json.loads(booking.rule_inputs_json or "{}")
    items=q.get("deferred_extras") or []
    ack=inputs.get("deferred_ack_digest")==deferred_digest(items) if items else "deferred_ack_digest" not in inputs
    policy=q.get("cancellation")
    periodic=q.get("periodic_proof")
    club=q.get("club_billing")
    club_ok=((inputs.get("club_billing")==club and inputs.get("club_billing_digest")==deferred_digest(club)
              and booking.club_id==club["club_id"] and booking.billing==club["billing"]) if club else
             "club_billing" not in inputs and "club_billing_digest" not in inputs and booking.club_id is None)
    window=q.get("day_window")
    window_ok=inputs.get("day_window")==window if window else "day_window" not in inputs
    terms=q.get("payment_terms")
    terms_ok=inputs.get("payment_terms")==terms if terms else "payment_terms" not in inputs
    priority=q.get("priority_review")
    priority_ok=inputs.get("priority_review")==priority if priority else "priority_review" not in inputs
    return ack and club_ok and window_ok and terms_ok and priority_ok and (inputs.get("cancel_policy_digest")==deferred_digest(policy) if policy else "cancel_policy_digest" not in inputs) and (inputs.get("periodic_ack_digest")==deferred_digest(periodic) if periodic else "periodic_ack_digest" not in inputs)


def load_booking_inputs(booking):
    inputs=json.loads(booking.rule_inputs_json or "{}")
    if type(inputs) is not dict or set(inputs)-{"price_choice","native_extras","deferred_ack_digest","cancel_policy_digest","duration_selection","periodic_ack_digest","club_billing","club_billing_digest","participant_values","series_proof","day_window","payment_terms","priority_review","priority_wait"} or ("price_choice" in inputs and inputs["price_choice"] not in ("flat","person")):
        raise ValueError("Gespeicherte Wahlpreiseingabe erneut prüfen.")
    if bool(booking.series_id)!=("series_proof" in inputs):
        raise ValueError("Die Serienzuordnung ist nicht eindeutig belegt.")
    extras=inputs.get("native_extras",{})
    if (type(extras) is not dict or extras and not booking.internal or any(not re.fullmatch(r"extra_[1-9][0-9]{0,18}",key)
            or not isinstance(value,str) or not re.fullmatch(r"[0-9]{1,6}",value) for key,value in extras.items())):
        raise ValueError("Gespeicherte Zusatzleistungsauswahl erneut prüfen.")
    people=inputs.get("participant_values",{})
    if type(people) is not dict or any(not re.fullmatch(r"participant_(?:rule|bundle)_[1-9][0-9]{0,18}_[a-z0-9][a-z0-9_-]{0,29}",k) or type(v) is not str or not re.fullmatch(r"[0-9]{1,6}",v) for k,v in people.items()):
        raise ValueError("Gespeicherte Teilnahmeangaben erneut prüfen.")
    duration=inputs.get("duration_selection")
    if duration is not None:
        if type(duration) is not dict or duration.get("mode")!=booking.mode or (
            set(duration)!={"mode","time_from","time_to"} if booking.mode=="hour" else
            set(duration)!={"mode","block_ids"} if booking.mode=="block" else True
        ) or any(type(v) is not str for v in duration.values()):
            raise ValueError("Gespeicherte Zeitbuchung erneut prüfen.")
        duration=duration|{"bis":"","folge_nutzung":""}
    elif booking.mode in ("hour","block"):
        raise ValueError("Gespeicherte Zeitbuchung fehlt.")
    return ({"price_choice":inputs["price_choice"]} if "price_choice" in inputs else {}) | extras | people | (duration or {})


def public_form_revision(db, res):
    """Bind the consent and approval configuration separately from the price."""
    sources = source_choices(db, res)
    source_ids = sorted((key, fingerprint(law)) for key, (law, _) in sources.items())
    identity = ("public-form-v1", res.id, res.online_price_review_revision, res.price_rule_mode,
                res.online_price_review, res.mode, res.fields_json, res.terms_text, res.terms_file, res.legal_json,
                source_ids, res.self_cancel, res.cancel_free_days, res.cancel_fee_percent,
                res.pay_methods, res.pay_days, res.deposit_methods, res.deposit_guest_choice,
                res.deposit_release, res.cost_center, [(t.id, t.name, t.needs_proof) for t in res.tariffs])
    proof_conditions = [(t.id, t.description) for t in res.tariffs if t.needs_proof]
    if proof_conditions:
        identity += (proof_conditions,)
    return sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()


def public_rule_checks(booking, quote, form_revision):
    for daily in quote["day_proof"]:
        revision = "public:" + sha256(f'{quote["revision"]}:{form_revision}:{daily["day"]}'.encode("ascii")).hexdigest()[:57]
        yield RequestRentCheck(daily["rule_id"], daily["rule_revision"], revision,
                               booking.tariff_id, quote["room_key"], daily["usage"], daily["day"],
                               daily["rent_cents"], "EUR", daily["law_id"], daily["source_anchor"],
                               daily["source_digest"], daily["source_locator"])


def public_rule_evidence_current(db, booking):
    """Rebuild the pending request from its immutable evidence before settlement."""
    from .main import enabled_modules

    res = booking.resource
    if not ("laws" in enabled_modules() and booking.pricing_basis == "rules" and booking.status == "requested"
            and not booking.internal and not booking.group_ref and not booking.series_id
            and not booking.payment_id and not booking.deposit_payment_id and not booking.billed_payment_id and booking.mode in ("day","hour","block")
            and res.price_rule_mode == "rules" and res.online_price_review):
        return False
    from . import resource_tariff_proof
    if resource_tariff_proof.current_receipt(booking) is None:
        return False
    checks = native_request_saved_checks(db, booking)
    if not checks or any(not row.revision.startswith("public:") for row in checks):
        return False
    values = {"am": checks[0].day, "bis": checks[-1].day,
              "tariff_id": str(booking.tariff_id), "room_key": checks[0].room_key,
              "usage": checks[0].usage,"persons":str(booking.persons or 0)}|follow_inputs(checks)
    try:
        values.update(load_booking_inputs(booking))
        for extra in json.loads(booking.extras_json):
            values[f'extra_{extra["id"]}'] = str(extra["qty"])
        stored_individual=json.loads(booking.individual_evidence_json or "{}")
        stored_deposit=json.loads(booking.deposit_evidence_json or "{}")
        if stored_individual or stored_deposit.get("decision"):
            from . import resource_individual_requests
            q=resource_individual_requests.accepted_quote(db,booking)
        else:
            q = quote_rule_booking(db, res, values, exclude_id=booking.id,request_at=booking.created_at,club=booking.club)
        expected = list(public_rule_checks(booking, q, public_form_revision(db, res)))
        return (len(checks) == len(expected)
                and all(row.actor_id is None and all(getattr(row, k) == v for k, v in vars(check).items())
                        for row, check in zip(checks, expected))
                and q["mode"]==booking.mode and q["start"] == booking.starts_at and q["end"] == booking.ends_at
                and q["unit_ids"] == resources.unit_ids(booking)
                and q["tariff"].name == booking.tariff_name
                and q["lines"] == json.loads(booking.lines_json)
                and q["extras"] == json.loads(booking.extras_json)
                and q["cancel_only"] == json.loads(booking.cancel_json)
                and q["total"] == booking.total_cents and q["deposit"] == booking.deposit_cents
                and (q.get("deposit_proof") or {})==json.loads(booking.deposit_evidence_json or "{}")
                and (q.get("extra_rule_evidence") or [])==json.loads(booking.extra_rule_evidence_json or "[]")
                and (q.get("individual_proof") or {})==stored_individual
                and (q.get("deferred_extras") or [])==json.loads(booking.deferred_extra_json or "[]")
                and deferred_ack_current(booking,q)
                and policies.priority_rules.booking_proof_current(db,booking,q)
                and (q.get("cancellation") or {})==json.loads(booking.cancel_policy_json or "{}")
                and (q.get("notice_proof") or {})==json.loads(booking.notice_proof_json or "{}")
                and (q.get("quota_proof") or {})==json.loads(booking.annual_quota_proof_json or "{}")
                and (q.get("quota_proof") or {}).get("grant_id")==booking.annual_quota_id
                and (not q.get("quota_proof") or q["quota_proof"]["billing"]==booking.billing)
                and (q.get("periodic_proof") or {})==json.loads(booking.periodic_proof_json or "{}")
                and (q.get("periodic_proof") or {}).get("agreement_id")==booking.periodic_agreement_id
                and (not q.get("periodic_proof") or q["periodic_proof"]["billing"]==booking.billing)
                and (q.get("person_evidence") or {})==json.loads(booking.person_evidence_json or "{}")
                and special_event_evidence(q)==json.loads(booking.event_price_evidence_json or "{}"))
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def quote_native_request(db, res, values, actor_id, *, exclude_id=None, individual_decision=None, deposit_decision=None,request_at=None):
    """Price a new staff request with a canonical exact rent quote, never a fallback."""
    from . import res_wait
    club=quotas.club_by_value(db,values.get("quota_club_id"))
    mode=values.get("mode") or "day"
    if mode in ("hour","block"):
        if individual_decision is not None:
            raise ValueError("Einzelfallentscheidungen für Daueranfragen sind nicht vorgesehen.")
        return quote_duration_request(db,res,values,public=False,actor_id=actor_id,deposit_decision=deposit_decision,exclude_id=exclude_id,request_at=request_at,club=club)
    if mode!="day" or any(values.get(k) for k in ("time_from","time_to","block_ids")):
        raise ValueError("Bitte Tages- oder ausdrücklich gewählte Daueranfrage verwenden.")

    day = when(values["am"])
    if day < to_local(utcnow()).date().isoformat() or day == date.max.isoformat():
        raise ValueError("Bitte einen anstehenden Nutzungstag wählen.")
    first = date.fromisoformat(day)
    last = date.fromisoformat(when(values.get("bis") or day))
    count = (last - first).days + 1
    max_days = min(MAX_PROBE_DAYS, max(1, res.max_days))
    if last == date.max or not 1 <= count <= max_days:
        raise ValueError(f"Bitte einen gültigen Zeitraum mit höchstens {max_days} Nutzungstagen wählen.")
    follow_usage = (values.get("folge_nutzung") or "").strip()
    daily=daily_usage_profile(values.get("daily_usages"),follow_usage,count)
    if count > 1 and not follow_usage and daily is None:
        raise ValueError("Bitte die Nutzungsart für die Folgetage ausdrücklich wählen.")
    if count == 1 and follow_usage:
        raise ValueError("Eine Nutzungsart für Folgetage braucht einen mehrtägigen Zeitraum.")
    room_option = values.get("room_key", "")
    match = re.fullmatch(r"bundle:([1-9][0-9]{0,18})", room_option)
    bundle = None
    if match:
        bundle_id = int(match[1])
        bundle = load_bundle(db, res.id, bundle_id) if bundle_id < 2**63 else None
        if bundle is None:
            raise ValueError("Das ausgewählte Raumbündel ist nicht verfügbar.")
        selected = _selection(res, values, {bundle_room_key(bundle.id)})
    else:
        selected = selection(res, values)
    tariff_id, room, usage, usage_key = selected
    tariff = next(row for row in res.tariffs if row.id == tariff_id)
    persons = values["persons"]
    if persons and (not re.fullmatch(r"[0-9]{1,6}", persons) or int(persons) > 100000):
        raise ValueError("Bitte eine gültige Personenzahl angeben.")
    if resources.needs_persons(res) and not int(persons or 0) and not participants.values_from(values):
        raise ValueError("Bitte die Personenzahl für die Pflichtzuschläge angeben.")
    data = {"mode": "day", "date_from": day, "room_scope": "whole" if room == "all" else "unit",
            "units": [] if room == "all" else [room], "tariff": str(tariff_id), "usage": usage, "persons": persons}
    price_choice=values.get("price_choice") or ""
    native_extra_data={key:str(value) for key,value in values.items() if key.startswith("extra_")}
    if any(not re.fullmatch(r"[0-9]{1,6}",value) for value in native_extra_data.values()):
        raise ValueError("Bitte jede Zusatzleistungsmenge ausdrücklich als Zahl angeben.")
    has_optional=any(x.active and (not x.mandatory and x.cancel_rule!="only"
                                   or x.max_qty>1 and x.per in ("piece","day","hour","hour_up")) for x in res.extras)
    if count > 1:
        quote = _quote_span_request(db, res, bundle, selected, first, last, follow_usage, persons, exclude_id=exclude_id, price_choice=price_choice,native_extra_data=native_extra_data, individual_decision=individual_decision, actor_id=actor_id,deposit_decision=deposit_decision,request_at=request_at,club=club,participant_data=values,daily_usages=daily)
    else:
        available = _bundle_rules(db,res,bundle.id) if bundle is not None else list_rules(db,res)
        candidate,_ = _resolve_selected(res,{"am":day},available,source_choices(db,res),selected)
        if candidate["state"] in ("event","individual") or candidate.get("deposit_schedule") or candidate.get("extra_rules") or candidate.get("cancellation") or candidate.get("notice") or candidate.get("day_window") or candidate.get("payment_terms") or candidate.get("priority_review") or candidate.get("annual_quota") or candidate.get("participants") or participants.values_from(values) or club is not None or native_extra_data or has_optional:
            quote = _quote_span_request(db,res,bundle,selected,first,last,"",persons,exclude_id=exclude_id,price_choice=price_choice,native_extra_data=native_extra_data, individual_decision=individual_decision, actor_id=actor_id,deposit_decision=deposit_decision,request_at=request_at,club=club,participant_data=values)
            daily = quote.pop("day_proof")[0]
            quote.update({k:daily[k] for k in ("rule_id","law_id","source_anchor","source_digest","source_locator")})
            if not quote.get("payment_terms"):quote["rule_revision"]=daily["rule_revision"]
        else:
            if individual_decision is not None or deposit_decision is not None:
                raise ValueError("Für diese Tarifregel ist keine Einzelfall- oder Kautionsentscheidung vorgesehen.")
            if price_choice:
                raise ValueError("Für diese Tarifregel ist kein Wahlpreis vorgesehen.")
            quote = (_quote_bundle_request(db, res, bundle, selected, day, persons, exclude_id=exclude_id) if bundle is not None
                     else quote_reviewed_day(db, res, data, list_rules(db, res), source_choices(db, res), exclude_id=exclude_id))
    if not quote:
        raise ValueError("Kein eindeutig belegter Buchungspreis für diese Auswahl. Die Anfrage wird nicht angelegt.")
    if not quote["ok"]:
        raise ValueError(" ".join(quote["errors"]) or "Der Nutzungstag ist nicht verfügbar.")
    if res_wait.holds(db, res, quote["unit_ids"], quote["start"], quote["end"]):
        raise ValueError("Der Zeitraum ist für die Warteliste vorgemerkt.")
    lines = quote["lines"]
    rents = [line for line in lines if line["kind"] == "rent"]
    if (len(rents) != count or (not quote.get("event_component") and any(line["qty"] != 1 for line in rents)) or any(line["cents"] < 0 for line in lines)
            or not 0 <= quote["total"] <= 2_147_483_647):
        raise ValueError("Der vollständige Preis kann für diese Auswahl nicht zuverlässig gespeichert werden.")
    identity = ("native-request-v1", res.id, actor_id, tariff_id, room, usage_key, quote["persons"],
                quote["start"].isoformat(), quote["end"].isoformat(), quote["rule_revision"],
                lines, quote["extras"], quote["cancel_only"], quote["total"], quote["deposit"])
    if native_extra_data:
        identity += (tuple(sorted(native_extra_data.items())),)
    if tariff.needs_proof:
        identity += (("proof-required", tariff.name, tariff.description),)
    revision = sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()
    return quote | {"revision": revision, "usage": usage, "room_key": room, "day": day,
                    "rent_cents": sum(line["cents"] for line in rents)}


def native_rule_evidence_quote(db, booking):
    """Rebuild the immutable quote for an internal request or nonholding draft."""
    from .main import enabled_modules
    from .payments import MAX_CENTS
    from . import resource_tariff_proof,resource_rule_series

    if not ("laws" in enabled_modules() and booking.internal and booking.pricing_basis == "native_rules"
            and booking.status in ("requested",resources.PRICE_DRAFT) and booking.mode in ("day","hour","block")
            and booking.resource.mode == "request" and booking.resource.active
            and not (booking.group_ref or booking.payment_id or booking.deposit_payment_id or booking.billed_payment_id)
            and resource_rule_series.verified(booking)):
        return None
    if resource_tariff_proof.current_receipt(booking) is None:
        return None
    saved=native_request_saved_checks(db,booking)
    if not saved or len(saved)>MAX_PROBE_DAYS or saved[0].actor_id is None or any(x.actor_id!=saved[0].actor_id for x in saved):
        return None
    row=saved[0]
    try:
        values={"am":row.day,"bis":saved[-1].day if len(saved)>1 else "","room_key":row.room_key,
                "tariff_id":str(booking.tariff_id),"usage":row.usage,"persons":str(booking.persons or 0)}|follow_inputs(saved)
        values.update(load_booking_inputs(booking))
        if booking.club_id:values["quota_club_id"]=str(booking.club_id)
        stored_individual=json.loads(booking.individual_evidence_json or "{}")
        stored_deposit=json.loads(booking.deposit_evidence_json or "{}")
        q=quote_native_request(db,booking.resource,values,row.actor_id,exclude_id=booking.id,
                                individual_decision=stored_individual.get("decision") if stored_individual else None,
                                deposit_decision=stored_deposit.get("decision"),request_at=booking.created_at)
        expected=list(native_request_checks(booking,q))
        if (len(expected)==len(saved) and resource_rule_series.verified(booking,row.actor_id,q["revision"]) and 0<=q["deposit"]<=MAX_CENTS
                and 0<=q["total"]-q["deposit"]<=MAX_CENTS
                and all(all(getattr(actual,k)==v for k,v in vars(check).items()) for actual,check in zip(saved,expected))
                and q["mode"]==booking.mode and q["start"]==booking.starts_at and q["end"]==booking.ends_at
                and q["unit_ids"]==resources.unit_ids(booking) and q["tariff"].name==booking.tariff_name
                and q["lines"]==json.loads(booking.lines_json) and q["extras"]==json.loads(booking.extras_json)
                and q["cancel_only"]==json.loads(booking.cancel_json)
                and q["deposit"]==booking.deposit_cents and q["total"]==booking.total_cents
                and (q.get("deposit_proof") or {})==stored_deposit
                and (q.get("extra_rule_evidence") or [])==json.loads(booking.extra_rule_evidence_json or "[]")
                and (q.get("individual_proof") or {})==stored_individual
                and (q.get("deferred_extras") or [])==json.loads(booking.deferred_extra_json or "[]")
                and deferred_ack_current(booking,q)
                and (q.get("cancellation") or {})==json.loads(booking.cancel_policy_json or "{}")
                and (q.get("notice_proof") or {})==json.loads(booking.notice_proof_json or "{}")
                and (q.get("quota_proof") or {})==json.loads(booking.annual_quota_proof_json or "{}")
                and (q.get("quota_proof") or {}).get("grant_id")==booking.annual_quota_id
                and (not q.get("quota_proof") or q["quota_proof"]["billing"]==booking.billing)
                and (q.get("periodic_proof") or {})==json.loads(booking.periodic_proof_json or "{}")
                and (q.get("periodic_proof") or {}).get("agreement_id")==booking.periodic_agreement_id
                and (not q.get("periodic_proof") or q["periodic_proof"]["billing"]==booking.billing)
                and (q.get("person_evidence") or {})==json.loads(booking.person_evidence_json or "{}")
                and special_event_evidence(q)==json.loads(booking.event_price_evidence_json or "{}")):
            return q
    except (ValueError,TypeError,KeyError,AttributeError):
        pass
    return None


def native_rule_evidence_current(db,booking):
    if booking.status!="requested":
        return False
    q=native_rule_evidence_quote(db,booking)
    if q is None:
        return False
    if not q.get("day_proof"):
        return booking.period_promotion_json in ("","{}")
    from . import resource_period_promotion
    return resource_period_promotion.valid_promotion(db,booking,q)


def native_request_evidence(booking, quote):
    # Distinct internal evidence kind in the existing 64-character revision
    # column; the complete probe digest was already checked under the writer lock.
    revision = "native:" + quote["revision"][:57]
    return RequestRentCheck(quote["rule_id"], quote["rule_revision"], revision, booking.tariff_id,
                            quote["room_key"], quote["usage"], quote["day"], quote["rent_cents"], "EUR",
                            quote["law_id"], quote["source_anchor"], quote["source_digest"], quote["source_locator"])


def native_request_checks(booking, quote):
    if not quote.get("day_proof"):
        yield native_request_evidence(booking, quote)
        return
    for daily in quote["day_proof"]:
        yield RequestRentCheck(daily["rule_id"], daily["rule_revision"], _period_review_revision(quote, daily["day"]),
                               booking.tariff_id, quote["room_key"], daily["usage"], daily["day"],
                               daily["rent_cents"], "EUR", daily["law_id"], daily["source_anchor"],
                               daily["source_digest"], daily["source_locator"])


def native_request_saved_checks(db, booking):
    if not booking.internal and booking.pricing_basis != "rules":
        return []
    prefix = "native:%" if booking.internal else "public:%"
    return db.scalars(select(ResourceBookingRentReview).where(
        ResourceBookingRentReview.booking_id == booking.id,
        ResourceBookingRentReview.revision.like(prefix),
    ).order_by(ResourceBookingRentReview.day)).all()


def has_native_request_price(db, booking):
    return booking.pricing_basis in ("rules", "native_rules", "individual") or booking.internal and db.scalar(select(ResourceBookingRentReview.id).where(
        ResourceBookingRentReview.booking_id == booking.id,
        ResourceBookingRentReview.revision.like("native:%"),
    ).limit(1)) is not None


def _period_review_revision(quote, day):
    return "native:" + sha256(f'{quote["revision"]}:{day}'.encode("ascii")).hexdigest()[:57]


def existing_period_draft(db, resource_id, quote, actor_id):
    return db.scalar(select(ResourceBookingRentReview.id).join(ResourceBooking).where(
        ResourceBooking.resource_id == resource_id, ResourceBooking.status == resources.PRICE_DRAFT,
        ResourceBookingRentReview.actor_id == actor_id,
        ResourceBookingRentReview.revision == _period_review_revision(quote, quote["day_proof"][0]["day"]),
    ).limit(1))


def can_review_request(booking):
    """The pilot cannot reinterpret grouped, settled, or non-day requests."""
    return (booking.pricing_basis not in ("rules", "native_rules", "individual") and booking.status == "requested" and booking.mode == "day" and booking.tariff_id is not None
            and to_local(booking.ends_at - timedelta(seconds=1)).date() == to_local(booking.starts_at).date()
            and "," not in (booking.unit_ids or "")
            and not (booking.group_ref or booking.series_id or booking.club_id or booking.billing
                     or booking.payment_id or booking.deposit_payment_id or booking.billed_payment_id))


def check_request_rent(db, booking, usage, sources):
    """Check a concrete pending request against exact current rules, without writing anything."""
    if not can_review_request(booking):
        raise ValueError("Nur einzeln vorliegende Tagesanfragen mit Tarif und ohne Abrechnung sind prüfbar.")
    res = booking.resource
    room = booking.unit_ids or ""
    if (room and (room == "all" or room not in room_choices(res))) or (not room and res.parts):
        raise ValueError("Die gespeicherte Raumauswahl ist nicht als eindeutige Nutzungsoption prüfbar.")
    day = to_local(booking.starts_at).date().isoformat()
    data = {"mode": "day", "date_from": day, "room_scope": "unit" if room else "whole",
            "units": [room] if room else [], "tariff": str(booking.tariff_id), "usage": usage}
    sp = resources.span(res, data)
    if sp["errors"] or (sp["start"], sp["end"]) != (booking.starts_at, booking.ends_at):
        raise ValueError("Die Anfrage entspricht nicht genau einem ganzen Nutzungstag.")
    prepared = quote_reviewed_day(db, res, data, list_rules(db, res), sources, exclude_id=booking.id)
    if not prepared or not prepared["ok"]:
        raise ValueError("Kein eindeutig belegter und aktuell prüfbarer Grundpreis für diese Anfrage.")
    rent = [line for line in prepared["lines"] if line["kind"] == "rent"]
    if len(rent) != 1 or rent[0]["qty"] != 1:
        raise ValueError("Kein einzeln prüfbarer Grundpreis für diese Anfrage.")
    _, room_key, display_usage, usage_key = selection(res, {
        "tariff_id": str(booking.tariff_id), "room_key": room or "all", "usage": usage,
    })
    cents = rent[0]["cents"]
    # v1 binds evidence to the exact persisted request selection and rule revision;
    # neither request count, contact data nor total is part of this rent-only check.
    currency = "EUR"
    identity = ("v1", booking.id, res.id, booking.status, booking.mode, booking.starts_at.isoformat(),
                booking.ends_at.isoformat(), booking.tariff_id, room_key, usage_key, currency,
                cents, prepared["rule_revision"])
    revision = sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()
    return RequestRentCheck(prepared["rule_id"], prepared["rule_revision"], revision,
                            booking.tariff_id, room_key, display_usage, day, cents, currency,
                            prepared["law_id"], prepared["source_anchor"], prepared["source_digest"],
                            prepared["source_locator"])


@dataclass(frozen=True)
class RequestRentProposal:
    old_rent_cents: int
    new_rent_cents: int
    old_total_cents: int
    new_total_cents: int
    extras_cents: int
    deposit_cents: int


def _request_rent_base(booking, checked):
    """Read the recorded quote, not today's extras or deposit."""
    try:
        lines = json.loads(booking.lines_json)
    except (TypeError, ValueError):
        return None
    if not isinstance(lines, list) or not lines:
        return None
    if any(not isinstance(line, dict) or line.get("kind") not in ("rent", "extra", "deposit")
           or type(line.get("cents")) is not int or line["cents"] < 0 for line in lines):
        return None
    rents = [line for line in lines if line["kind"] == "rent"]
    deposits = [line for line in lines if line["kind"] == "deposit"]
    if (len(rents) != 1 or type(rents[0].get("qty")) is not int or rents[0]["qty"] != 1
            or len(deposits) > 1 or type(checked.amount_cents) is not int or checked.amount_cents < 0):
        return None
    deposit = sum(line["cents"] for line in deposits)
    extras = sum(line["cents"] for line in lines if line["kind"] == "extra")
    old_rent = rents[0]["cents"]
    if deposit != booking.deposit_cents or old_rent + extras + deposit != booking.total_cents:
        return None
    proposal = RequestRentProposal(old_rent, checked.amount_cents, booking.total_cents,
                                   checked.amount_cents + extras + deposit, extras, deposit)
    return proposal, lines, rents[0]


def propose_request_rent(booking, checked):
    base = _request_rent_base(booking, checked)
    return base[0] if base else None


@dataclass(frozen=True)
class RequestRentOffer:
    baseline_revision: str
    lines_json: str
    before_total_cents: int
    total_cents: int


def request_rent_offer(booking, checked):
    """Compose the candidate lines without modifying the booking or price configuration."""
    base = _request_rent_base(booking, checked)
    if base is None:
        return None
    proposal, lines, rent = base
    if (proposal.old_rent_cents == proposal.new_rent_cents or proposal.new_total_cents > 2_147_483_647
            or type(rent.get("unit_cents")) is not int or rent["unit_cents"] != rent["cents"]):
        return None
    identity = ("offer-v1", checked.revision, booking.lines_json, booking.extras_json, booking.cancel_json,
                booking.total_cents, booking.deposit_cents, booking.persons)
    revision = sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()
    rent["cents"] = rent["unit_cents"] = proposal.new_rent_cents
    return RequestRentOffer(revision, json.dumps(lines, ensure_ascii=False),
                            proposal.old_total_cents, proposal.new_total_cents)


def remember_request_offer(db, review, offer, actor_id):
    existing = db.scalar(select(ResourceBookingRentOffer).where(
        ResourceBookingRentOffer.review_id == review.id,
        ResourceBookingRentOffer.baseline_revision == offer.baseline_revision,
    ))
    if existing is None:
        db.add(ResourceBookingRentOffer(review_id=review.id, actor_id=actor_id, **vars(offer)))
    return existing is None


def _probe_calendar_range(data):
    first = date.fromisoformat(when(data.get("am") or ""))
    last = date.fromisoformat(when(data.get("bis") or first.isoformat()))
    days = (last - first).days + 1
    if not 1 <= days <= MAX_PROBE_DAYS:
        raise ValueError(f"Die Rechenprobe umfasst 1 bis {MAX_PROBE_DAYS} Kalendertage.")
    subsequent = (data.get("folge_nutzung") or "").strip()
    if days > 1 and not subsequent:
        raise ValueError("Bitte die Nutzungsart für die Folgetage ausdrücklich wählen.")
    if days == 1 and subsequent:
        raise ValueError("Eine Nutzungsart für Folgetage braucht einen mehrtägigen Zeitraum.")
    return first, last, subsequent


def _sum_probed_days(rows):
    amounts = [row.get("amount_cents") for row in rows]
    complete = bool(rows) and all(type(value) is int and value >= 0 for value in amounts)
    return {
        "state": "summary" if complete else "manual",
        "label": "Summe der geprüften Tagessätze" if complete else "Keine Summe: Mindestens ein Tag ist offen",
        "amount_cents": sum(amounts) if complete else None,
        "rows": rows,
    }


def preview_days(res, data, rules, sources, *, fingerprints=None):
    """Check each calendar day explicitly; an incomplete probe has no total."""
    if fingerprints is None:
        fingerprints = {}
    first, last, subsequent = _probe_calendar_range(data)
    if first == last:
        return preview(res, data, rules, sources, fingerprints=fingerprints)
    return _sum_probed_days([result | {"day": day, "usage": usage} for day, usage, result, _ in _daily_rule_results(
        res, selection(res, data), first, last, subsequent, rules, sources, fingerprints=fingerprints)])
