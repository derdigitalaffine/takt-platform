"""Belegte Festbeträge, interne Preisprüfung und explizite Anfrageerfassung."""

import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from hashlib import sha256

from sqlalchemy import (
    CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, String, UniqueConstraint, event, func, select, update,
)
from sqlalchemy.orm import Mapped, mapped_column

from . import resources
from .resource_room_bundles import list_valid_bundles, load_bundle
from .db import Base, LawText, Resource, ResourceBooking, ResourceTariff, to_local, utcnow

STATES = {"fixed": "Festbetrag", "free": "Unentgeltlich", "manual": "Manuell prüfen"}
MAX_RULES = 250
MAX_PROBE_DAYS = 31
MISSING = {"state": "missing", "amount_cents": None, "label": "Keine passende Regel erfasst"}
STALE = {"state": "manual", "amount_cents": None, "label": "Rechtsquelle erneut prüfen"}
AMOUNT = re.compile(r"[0-9]{1,7}(?:[,.][0-9]{1,2})?")
ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
MAX_RULE_AMOUNT_CENTS = 999_999_999
INVALID_AMOUNT = {"state": "manual", "amount_cents": None, "label": "Preisstatus und Betrag erneut prüfen"}


class _PriceRuleData:
    usage: Mapped[str] = mapped_column(String(80))
    usage_key: Mapped[str] = mapped_column(String(160))
    state: Mapped[str] = mapped_column(String(8))
    amount_cents: Mapped[int | None]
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
        raise ValueError("Bitte ein gültiges Datum wählen.")
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        raise ValueError("Bitte ein gültiges Datum wählen.") from None


def selection(res, data):
    return _selection(res, data, room_choices(res))


def _selection(res, data, available_rooms):
    tariff = next((tariff for tariff in res.tariffs if str(tariff.id) == data.get("tariff_id")), None)
    if tariff is None:
        raise ValueError("Bitte eine Tarifgruppe dieser Ressource wählen.")
    room = data.get("room_key") or ""
    if room not in available_rooms:
        raise ValueError("Bitte genau eine Raumoption wählen.")
    usage = " ".join(unicodedata.normalize("NFKC", data.get("usage") or "").split())
    if not usage or len(usage) > 80:
        raise ValueError("Bitte die Nutzungsart kurz und eindeutig benennen (höchstens 80 Zeichen).")
    return tariff.id, room, usage, usage.casefold()


def validate(res, data, sources, existing, editing_id=None):
    selected = selection(res, data)
    room = selected[1]
    return _validated_price(data, sources, existing, selected, editing_id) | {
        "room_unit_id": None if room == "all" else int(room),
    }


def _validated_price(data, sources, existing, selected, editing_id=None):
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
    if state == "fixed":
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
    key = tariff_id, room, usage_key
    for other in existing:
        if other.id != editing_id and (other.tariff_id, other.room_key, other.usage_key) == key and (
            (not other.valid_until or start < other.valid_until) and (not end or other.valid_from < end)
        ):
            raise ValueError("Für diesen Tarif, Raum und Nutzungsart überschneidet sich die Geltung mit einer anderen Regel.")
    return dict(tariff_id=tariff_id, usage=usage, usage_key=usage_key, state=state,
                amount_cents=amount, valid_from=start, valid_until=end, law_id=law.id, source_anchor=anchor,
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
    return STATES.get(rule.state, "Manuell prüfen")


def _valid_rule_amount(rule):
    """The persisted value must match the configured state, even in old databases."""
    amount = rule.amount_cents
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
    return dict(state=rule.state, amount_cents=rule.amount_cents, label=STATES[rule.state],
                source_url=source_url, source_locator=rule.source_locator), rule


def preview(res, data, rules, sources, *, fingerprints=None):
    result, _ = _resolve(res, data, rules, sources, fingerprints=fingerprints)
    return result


def _daily_rule_results(res, selected, first, last, follow_usage, rules, sources, *, fingerprints=None):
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
        raise ValueError(f"Die Rechenprobe umfasst 1 bis {MAX_PROBE_DAYS} Kalendertage.")
    if days > 1 and not (follow_usage or "").strip():
        raise ValueError("Bitte die Nutzungsart für die Folgetage ausdrücklich wählen.")
    if days == 1 and follow_usage:
        raise ValueError("Eine Nutzungsart für Folgetage braucht einen mehrtägigen Zeitraum.")
    for offset in range(days):
        day = (first + timedelta(days=offset)).isoformat()
        daily = _selection(res, {"tariff_id": str(tariff_id), "room_key": room,
                                 "usage": follow_usage if offset else usage}, {room})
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
    values = _validated_price(data, sources, _bundle_rules(db, res, bundle_id), selected)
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
    if rule is None or rule.state == "manual":
        return {key: value for key, value in result.items() if key != "source_locator" or result.get("source_url")}
    amount = result["amount_cents"]
    if not (type(amount) is int and ((rule.state == "fixed" and amount > 0) or
                                    (rule.state == "free" and amount == 0))):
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
    if rule is None or rule.state == "manual":
        return result
    amount = result["amount_cents"]
    if not (type(amount) is int and ((rule.state == "fixed" and amount > 0) or
                                    (rule.state == "free" and amount == 0))):
        return {"state": "manual", "amount_cents": None, "label": "Preisstatus und Betrag erneut prüfen"}
    identity = (rule.id, rule.resource_id, rule.tariff_id, rule.room_key, rule.usage_key, rule.state,
                amount, rule.valid_from, rule.valid_until, rule.law_id, rule.source_anchor,
                rule.source_locator, rule.source_digest)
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


def _quote_bundle_request(db, res, bundle, selected, day, persons):
    result, rule = _resolve_selected(res, {"am": day}, _bundle_rules(db, res, bundle.id),
                                     source_choices(db, res), selected)
    amount = result.get("amount_cents")
    if (rule is None or type(amount) is not int or
            not ((rule.state == "fixed" and amount > 0) or (rule.state == "free" and amount == 0))):
        return None
    ids = bundle.room_unit_ids
    quote = resources.quote(db, res, {"mode": "day", "date_from": day, "date_to": day,
                                    "units": list(map(str, ids)), "tariff": str(rule.tariff_id), "persons": persons},
                            staff=True, exact_day_rent=(ids, rule.tariff_id, amount))
    if quote["unit_ids"] != set(ids):
        return None
    identity = ("bundle-day-v1", res.id, bundle.id, ids, rule.id, rule.tariff_id, rule.usage_key,
                rule.state, amount, rule.valid_from, rule.valid_until, rule.law_id,
                rule.source_anchor, rule.source_locator, rule.source_digest)
    rule_revision = sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()
    return quote | {"rule_id": rule.id, "rule_revision": rule_revision, "law_id": rule.law_id,
                    "source_anchor": rule.source_anchor, "source_digest": rule.source_digest,
                    "source_locator": rule.source_locator}


def _quote_span_request(db, res, bundle, selected, first, last, follow_usage, persons):
    tariff_id, room, usage, _ = selected
    rules = _bundle_rules(db, res, bundle.id) if bundle is not None else list_rules(db, res)
    sources, fingerprints = source_choices(db, res), {}
    room_ids = bundle.room_unit_ids if bundle is not None else (() if room == "all" else (int(room),))
    proof = []
    for day, daily_usage, result, rule in _daily_rule_results(
            res, selected, first, last, follow_usage, rules, sources, fingerprints=fingerprints):
        amount = result.get("amount_cents")
        if (rule is None or type(amount) is not int or
                not ((rule.state == "fixed" and amount > 0) or (rule.state == "free" and amount == 0))):
            raise ValueError(f"Kein eindeutig belegter Buchungspreis für {day}. Die Anfrage wird nicht angelegt.")
        identity = ("span-day-v1", res.id, room, room_ids, day, rule.id, rule.tariff_id, rule.usage_key,
                    rule.state, amount, rule.valid_from, rule.valid_until, rule.law_id,
                    rule.source_anchor, rule.source_locator, rule.source_digest)
        proof.append({"rule_id": rule.id, "rule_revision": sha256(json.dumps(identity, ensure_ascii=False)
                                                                .encode("utf-8")).hexdigest(),
                      "law_id": rule.law_id, "source_anchor": rule.source_anchor,
                      "source_digest": rule.source_digest, "source_locator": rule.source_locator,
                      "day": day, "usage": daily_usage, "rent_cents": amount})
    scope = room_ids if bundle is not None else room
    quote = resources.quote(db, res, {"mode": "day", "date_from": first.isoformat(), "date_to": last.isoformat(),
                                    "units": list(map(str, room_ids)), "tariff": str(tariff_id), "persons": persons},
                            staff=True, exact_day_rent=(scope, tariff_id, tuple(row["rent_cents"] for row in proof)))
    if quote["unit_ids"] != (set(room_ids) or None):
        return None
    return quote | {"day_proof": proof, "rule_revision": sha256(
        json.dumps(proof, ensure_ascii=False).encode("utf-8")).hexdigest()}


def quote_native_request(db, res, values, actor_id):
    """Price a new staff request with a canonical exact rent quote, never a fallback."""
    from . import res_wait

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
    if count > 1 and not follow_usage:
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
    if tariff.needs_proof:
        raise ValueError("Tarife mit Nachweispflicht können in diesem Ablauf noch nicht verwendet werden.")
    persons = values["persons"]
    if persons and (not re.fullmatch(r"[0-9]{1,6}", persons) or int(persons) > 100000):
        raise ValueError("Bitte eine gültige Personenzahl angeben.")
    if resources.needs_persons(res) and not int(persons or 0):
        raise ValueError("Bitte die Personenzahl für die Pflichtzuschläge angeben.")
    data = {"mode": "day", "date_from": day, "room_scope": "whole" if room == "all" else "unit",
            "units": [] if room == "all" else [room], "tariff": str(tariff_id), "usage": usage, "persons": persons}
    if count > 1:
        quote = _quote_span_request(db, res, bundle, selected, first, last, follow_usage, persons)
    else:
        quote = (_quote_bundle_request(db, res, bundle, selected, day, persons) if bundle is not None
                 else quote_reviewed_day(db, res, data, list_rules(db, res), source_choices(db, res)))
    if not quote:
        raise ValueError("Kein eindeutig belegter Buchungspreis für diese Auswahl. Die Anfrage wird nicht angelegt.")
    if not quote["ok"]:
        raise ValueError(" ".join(quote["errors"]) or "Der Nutzungstag ist nicht verfügbar.")
    if res_wait.holds(db, res, quote["unit_ids"], quote["start"], quote["end"]):
        raise ValueError("Der Zeitraum ist für die Warteliste vorgemerkt.")
    lines = quote["lines"]
    rents = [line for line in lines if line["kind"] == "rent"]
    if (len(rents) != count or any(line["qty"] != 1 for line in rents) or any(line["cents"] < 0 for line in lines)
            or not 0 <= quote["total"] <= 2_147_483_647):
        raise ValueError("Der vollständige Preis kann für diese Auswahl nicht zuverlässig gespeichert werden.")
    identity = ("native-request-v1", res.id, actor_id, tariff_id, room, usage_key, quote["persons"],
                quote["start"].isoformat(), quote["end"].isoformat(), quote["rule_revision"],
                lines, quote["extras"], quote["cancel_only"], quote["total"], quote["deposit"])
    revision = sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()
    return quote | {"revision": revision, "usage": usage, "room_key": room, "day": day,
                    "rent_cents": sum(line["cents"] for line in rents)}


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
    if not booking.internal:
        return []
    return db.scalars(select(ResourceBookingRentReview).where(
        ResourceBookingRentReview.booking_id == booking.id,
        ResourceBookingRentReview.revision.like("native:%"),
    ).order_by(ResourceBookingRentReview.day)).all()


def has_native_request_price(db, booking):
    return booking.internal and db.scalar(select(ResourceBookingRentReview.id).where(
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
    return (booking.status == "requested" and booking.mode == "day" and booking.tariff_id is not None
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
