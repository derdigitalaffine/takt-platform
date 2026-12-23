"""Price inquiries, source-backed individual offers and voluntary acceptance.

The existing booking row owns the whole lifecycle. Before acceptance it is
not an availability hold, booking, free quote or payment. Context and offer
are immutable snapshots, not another tariff catalogue.
"""

import json
import re
import secrets
from datetime import datetime, timedelta
from hashlib import sha256

from sqlalchemy import select

from .resource_input_errors import ResourceInputError
from . import (
    links,
    notify,
    resource_price_rules as rules,
    resource_rule_policies as policies,
    resources as rs,
)
from .db import ResourceBooking, User, utcnow

OFFER_DAYS = 14
VERIFY_HOURS = 24


def _dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value):
    return sha256(_dump(value).encode("utf-8")).hexdigest()


def configured_rules(db, res):
    sources = rules.source_choices(db, res)
    rooms = rules.native_request_rooms(db, res)
    tariffs = {t.id for t in res.tariffs}
    configured = []
    for row in rules.native_rule_rows(db, res):
        if (
            row.room_key not in rooms
            or row.tariff_id not in tariffs
            or not rules.current_source(row, sources)
        ):
            continue
        try:
            policy = policies.load(row.policy_json)
        except ValueError:
            continue
        if policy and (policy["kind"] == "individual" or any(d.get("order_authority") for d in policy.get("deposit_schedule",[]))) and rules._valid_rule_amount(row):
            mode=policy["mode"] if policy["kind"]=="duration" else "day"
            if mode in rs.modes(res):configured.append(row)
    return configured


def selection_values(data):
    """Only public pricing facts; never a decision, proof or amount."""
    values = {
        "am": str(data.get("am") or ""),
        "room_key": str(data.get("room_key") or ""),
        "tariff_id": str(data.get("tariff_id") or ""),
        "usage": str(data.get("usage") or ""),
        "persons": str(data.get("persons") or "0"),
    }
    if data.get("bis") or data.get("folge_nutzung"):
        raise ResourceInputError(
            "Einzelfallanfragen sind zunächst für genau einen Nutzungstag möglich."
        )
    mode=data.get("mode") or "day"
    if mode in ("hour","block"):
        values["mode"]=mode
        if mode=="hour":
            values["time_from"]=str(data.get("time_from") or "")
            values["time_to"]=str(data.get("time_to") or "")
            if data.get("block_ids"):raise ResourceInputError("Bitte entweder Stunden oder Zeitblöcke wählen.")
        else:
            values["block_ids"]=str(data.get("block_ids") or "")
            if data.get("time_from") or data.get("time_to"):raise ResourceInputError("Bitte entweder Stunden oder Zeitblöcke wählen.")
    elif mode!="day" or any(data.get(k) for k in ("time_from","time_to","block_ids")):
        raise ResourceInputError("Bitte eine gültige Buchungsart wählen.")
    if data.get("price_choice"):
        if data.get("price_choice") not in ("flat","person"):
            raise ResourceInputError("Bitte eine gültige Preisvariante wählen.")
        values["price_choice"]=data["price_choice"]
    for key in data:
        if str(key).startswith("decision_") or key in policies.DEPOSIT_DECISION_FIELDS:
            raise ResourceInputError("Preisentscheidungen sind der Verwaltung vorbehalten.")
        if str(key).startswith("extra_"):
            raw = str(data.get(key) or "0")
            if not re.fullmatch(
                r"extra_[1-9][0-9]{0,18}", str(key)
            ) or not re.fullmatch(r"[0-9]{1,6}", raw):
                raise ResourceInputError("Ungültige Zusatzleistungsmenge.")
            if hasattr(data, "getlist") and len(data.getlist(key)) != 1:
                raise ResourceInputError("Bitte jede Zusatzleistung genau einmal auswählen.")
            values[key] = str(int(raw))
    return values


def available(res):
    from .main import enabled_modules

    return (
        res.active
        and res.public
        and res.mode == "request"
        and res.price_rule_mode == "rules"
        and res.online_price_review
        and bool(rs.modes(res))
        and "laws" in enabled_modules()
    )


def build_intent(db, res, data):
    if not available(res):
        raise ResourceInputError(
            "Preisangebote sind für diese Ressource derzeit nicht verfügbar."
        )
    values = selection_values(data)
    q = rules.quote_individual_rule_candidate(db, res, values, pending=True)
    # Use canonical display/selection values, not the caller's formatting.
    values.update(
        usage=q["usage"], persons=str(q["persons"]), tariff_id=str(q["tariff"].id)
    )
    if q.get("duration_selection"):values.update(q["duration_selection"])
    q = rules.quote_individual_rule_candidate(db, res, values, pending=True)
    intent = {
        "v": 1,
        "values": values,
        "pending_revision": q["revision"],
        "form_revision": rules.public_form_revision(db, res),
    }
    return intent | {"digest": _digest(intent)}, q


def base_intent_digest(intent):
    try:
        if intent["v"] not in (1,2):return ""
        base={k:intent[k] for k in ("v","values","pending_revision","form_revision")}
        base["v"]=1
        return _digest(base)
    except (TypeError,KeyError,AttributeError):return ""


def seal_tariff_evidence(b):
    from . import resource_tariff_proof
    if not resource_tariff_proof.required(b):return
    receipt=resource_tariff_proof.current_receipt(b)
    if not receipt:raise ValueError("Der Tarifnachweis fehlt.")
    intent=json.loads(b.individual_intent_json)
    if b.status!=rs.INDIVIDUAL_UNVERIFIED or intent.get("v")!=1 or intent.get("digest")!=base_intent_digest(intent):
        raise ValueError("Der Nachweis einer bereits versiegelten Preisanfrage kann nicht ersetzt werden.")
    intent.pop("digest")
    intent["v"]=2;intent["proof_digest"]=receipt["digest"]
    b.individual_intent_json=_dump(intent|{"digest":_digest(intent)})


def verify_intent(db, booking, *, request_at=None):
    if booking.pricing_basis not in ("individual", "rules") or not available(
        booking.resource
    ):
        raise ResourceInputError("Die Preisregel ist derzeit nicht für Anfragen verfügbar.")
    from . import resource_tariff_proof
    receipt=resource_tariff_proof.current_receipt(booking)
    if receipt is None:
        raise ResourceInputError("Die Tarifnachweise fehlen oder wurden verändert.")
    empty_lines = False
    try:
        empty_lines = json.loads(booking.lines_json or "[]") == []
    except (ValueError, TypeError):
        pass
    if booking.pricing_basis == "individual" and (
        booking.status not in rs.INDIVIDUAL_STATES
        or booking.total_cents != 0
        or booking.deposit_cents != 0
        or not empty_lines
        or booking.payment_id
        or booking.deposit_payment_id
        or booking.group_ref
        or booking.club_id
    ):
        raise ResourceInputError("Der unbepreiste Anfragezustand ist nicht mehr eindeutig.")
    try:
        intent = json.loads(booking.individual_intent_json)
        keys = {"v", "values", "pending_revision", "form_revision", "digest"}
        if type(intent) is not dict or intent.get("v") not in (1,2):
            raise ValueError
        if intent["v"]==2:
            if set(intent)!=keys|{"proof_digest"} or not receipt or intent["proof_digest"]!=receipt["digest"]:
                raise ValueError
        elif set(intent)!=keys or receipt:
            raise ValueError
        if intent["digest"] != _digest(
            {k: v for k, v in intent.items() if k != "digest"}
        ):
            raise ValueError
        if selection_values(intent["values"]) != intent["values"]:
            raise ValueError
        q = rules.quote_individual_rule_candidate(
            db, booking.resource, intent["values"], pending=True, exclude_id=booking.id,request_at=request_at
        )
        if (
            intent["pending_revision"] != q["revision"]
            or intent["form_revision"]
            != rules.public_form_revision(db, booking.resource)
            or q["start"] != booking.starts_at
            or q["end"] != booking.ends_at
            or q["unit_ids"] != rs.unit_ids(booking)
            or q["tariff"].id != booking.tariff_id
            or q["persons"] != booking.persons
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ResourceInputError(
            "Die Anfrage oder ihre Preisgrundlage wurde geändert. Bitte eine neue Preisanfrage stellen."
        ) from None
    return intent, q


def request_link(booking):
    return f"{links.base('resources')}/r/i/{booking.token}"


def create_inquiry(db, res, values, contact, answers):
    intent, q = build_intent(db, res, values)
    contact = dict(contact, persons=q["persons"])
    # The pending calculator's provisional numeric values validate conditions
    # only. None of those amounts constitutes a quote.
    draft = q | {"lines": [], "extras": [], "cancel_only": [], "total": 0, "deposit": 0}
    b = rs.create(db, res, draft, contact, answers)
    b.status = rs.INDIVIDUAL_UNVERIFIED
    b.pricing_basis = "individual"
    b.individual_intent_json = _dump(intent)
    b.individual_verify_link_digest = verification_digest(b.token, b.confirm_code)
    return b


def send_verification(db, b):
    url = f"{request_link(b)}/confirm/{b.confirm_code}"
    return notify.enqueue(
        db,
        b.email,
        f"Preisanfrage bestätigen: {b.resource.name}",
        f"Bitte bestätigen Sie Ihre E-Mail-Adresse, damit die Verwaltung Ihr Preisangebot bearbeiten kann. "
        f"Es ist noch keine Buchung oder Zahlung erfolgt.\n\n{url}",
        "res_individual_verify",
        per_hour=3,
    )


def verification_digest(token, code):
    return sha256(f"{token}:{code}".encode("utf-8")).hexdigest()


def verification_booking(db, token, code):
    # A requester who entered somebody else's address knows the initial
    # status token. Only the email recipient sees the verification code.
    digest = verification_digest(token, code)
    return db.scalar(
        select(ResourceBooking).where(
            ResourceBooking.individual_verify_link_digest == digest,
            ResourceBooking.pricing_basis.in_(("individual", "rules")),
            ResourceBooking.internal.is_(False),
        )
    )


def verify_email(b, code):
    if not b.confirm_code or not secrets.compare_digest(b.confirm_code, code):
        return False
    if b.status == rs.INDIVIDUAL_UNVERIFIED:
        now = utcnow()
        if now >= min(b.created_at + timedelta(hours=VERIFY_HOURS), b.starts_at):
            return False
        b.status = rs.INDIVIDUAL_INQUIRY
        b.individual_verified_at = utcnow()
        b.token = secrets.token_urlsafe(24)
    return b.individual_verified_at is not None


def decision_quote(db, b, decision, actor_id, *, deposit_decision=None,request_at=None):
    intent, _ = verify_intent(db, b,request_at=request_at)
    if b.individual_verified_at is None or b.status not in (
        rs.INDIVIDUAL_INQUIRY,
        rs.INDIVIDUAL_OFFERED,
        "requested",
    ):
        raise ValueError("Die Anfrage muss zunächst per E-Mail bestätigt werden.")
    actor = db.get(User, actor_id)
    if actor is None:
        raise ValueError("Die entscheidende Person ist nicht mehr nachvollziehbar.")
    q = rules.quote_individual_rule_candidate(
        db,
        b.resource,
        intent["values"],
        decision=decision,
        actor_id=actor_id,
        exclude_id=b.id,
        deposit_decision=deposit_decision,
        request_at=request_at,
    )
    return intent, q


def snapshot(q):
    result = {
        "revision": q["revision"],
        "when": q["when"],
        "lines": q["lines"],
        "total": q["total"],
        "deposit": q["deposit"],
        "cancel_only": q["cancel_only"],
        "extras": q["extras"],
        "source_locator": (q.get("individual_proof") or {}).get("source_locator") or q["day_proof"][0]["source_locator"],
        "deposit_proof": q.get("deposit_proof"),
        "extra_rule_evidence": q.get("extra_rule_evidence", []),
    }
    if q.get("deferred_extras"):
        result["deferred_extras"]=q["deferred_extras"]
    if q.get("cancellation"):result["cancellation"]=q["cancellation"]
    if q.get("notice_proof"):result["notice_proof"]=q["notice_proof"]
    return result


def prepare_offer(db, b, decision, actor_id, *, deposit_decision=None):
    intent, q = decision_quote(db, b, decision, actor_id,deposit_decision=deposit_decision)
    if b.status not in (rs.INDIVIDUAL_INQUIRY, rs.INDIVIDUAL_OFFERED):
        raise ValueError(
            "Diese Anfrage ist nicht mehr für ein neues Preisangebot offen."
        )
    return offer_draft(b, intent, q), q


def offer_draft(b, intent, q):
    from . import resource_tariff_proof
    draft = {
        "intent_digest": intent["digest"],
        "form_revision": intent["form_revision"],
        "decision": (q.get("individual_proof") or {}).get("decision"),
        "snapshot": snapshot(q),
    }
    deposit=(q.get("deposit_proof") or {}).get("decision")
    if deposit:
        draft["deposit_decision"]=deposit
    receipt = resource_tariff_proof.current_receipt(b)
    if receipt is None:
        raise ValueError("Die Tarifnachweise fehlen oder wurden verändert.")
    if receipt:
        draft["proof_digest"] = receipt["digest"]
        draft["snapshot"]["tariff_proof_required"] = True
    return draft


def draft_revision(draft):
    return _digest(draft)


def record_offer(db, b, decision, actor_id, expected_revision, *, deposit_decision=None):
    draft, q = prepare_offer(db, b, decision, actor_id,deposit_decision=deposit_decision)
    if not secrets.compare_digest(draft_revision(draft), expected_revision):
        raise ValueError(
            "Der Preisstand des Angebots wurde geändert. Bitte erneut prüfen."
        )
    now = utcnow()
    if b.starts_at <= now:
        raise ValueError("Der Nutzungstag ist bereits erreicht.")
    try:
        old = json.loads(b.individual_offer_json or "{}")
        if (
            b.status == rs.INDIVIDUAL_OFFERED
            and old.get("draft") == draft
            and datetime.fromisoformat(old["expires_at"]) > now
            and old.get("digest")
            == _digest({k: v for k, v in old.items() if k != "digest"})
        ):
            return old, False
    except (ValueError, TypeError, KeyError, AttributeError):
        pass
    offer = {
        "v": 1,
        "draft": draft,
        "issued_at": now.isoformat(),
        "expires_at": min(now + timedelta(days=OFFER_DAYS), b.starts_at).isoformat(),
        "nonce": secrets.token_hex(16),
    }
    offer["digest"] = _digest(offer)
    b.individual_offer_json = _dump(offer)
    b.status = rs.INDIVIDUAL_OFFERED
    return offer, True


def send_offer(db, b):
    return notify.enqueue(
        db,
        b.email,
        f"Preisangebot: {b.resource.name}",
        f"Ihr Preisangebot liegt zur Prüfung bereit. Sie können es ansehen und ausdrücklich annehmen. "
        f"Es wurde noch keine Reservierung oder Zahlungsanforderung ausgelöst.\n\n{request_link(b)}",
        "res_individual_offer",
    )


def verify_offer(db, b, *, allow_accepted=False,request_at=None):
    if b.status != rs.INDIVIDUAL_OFFERED and not (
        allow_accepted and b.status == "requested"
    ):
        raise ResourceInputError("Es liegt kein aktuelles Preisangebot vor.")
    try:
        offer = json.loads(b.individual_offer_json)
        if (
            type(offer) is not dict
            or set(offer)
            != {"v", "draft", "issued_at", "expires_at", "nonce", "digest"}
            or offer["v"] != 1
        ):
            raise ValueError
        if offer["digest"] != _digest(
            {k: v for k, v in offer.items() if k != "digest"}
        ):
            raise ValueError
        issued, expires = (
            datetime.fromisoformat(offer["issued_at"]),
            datetime.fromisoformat(offer["expires_at"]),
        )
        if issued > expires or expires > b.starts_at:
            raise ValueError
        if not allow_accepted and utcnow() >= expires:
            raise ValueError
        draft = offer["draft"]
        decision = draft["decision"]
        deposit=draft.get("deposit_decision")
        actor_id=(decision or deposit)["actor_id"]
        intent, q = decision_quote(db, b, decision, actor_id,deposit_decision=deposit,request_at=request_at)
        reconstructed = offer_draft(b, intent, q)
        if reconstructed != draft:
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ResourceInputError(
            "Das Preisangebot ist nicht mehr aktuell oder der Zeitraum ist nicht verfügbar."
        ) from None
    return offer, q


def accept_offer(db, b, expected_digest, *, accept_deferred=False):
    accepted_at = utcnow()
    offer, q = verify_offer(db, b, request_at=accepted_at)
    if q.get("deferred_extras") and not accept_deferred:
        raise ResourceInputError("Bitte die spätere Istkostenfestsetzung ausdrücklich zur Kenntnis nehmen.")
    if not secrets.compare_digest(offer["digest"], expected_digest):
        raise ResourceInputError(
            "Bitte das aktuelle Preisangebot prüfen und ausdrücklich annehmen."
        )
    acceptance={"offer_digest": offer["digest"],"accepted_at":accepted_at.isoformat()}
    if q.get("deferred_extras"):
        acceptance["deferred_ack_digest"]=rules.deferred_digest(q["deferred_extras"])
    b.individual_acceptance_json=_dump(acceptance)
    b.pricing_basis = "rules"
    b.status = "requested"
    # Same row; no second booking, no payment, no automatic approval.
    b.lines_json = json.dumps(q["lines"], ensure_ascii=False)
    b.extras_json = json.dumps(q["extras"], ensure_ascii=False)
    b.cancel_json = json.dumps(q["cancel_only"], ensure_ascii=False)
    b.total_cents, b.deposit_cents = q["total"], q["deposit"]
    b.tariff_name = q["tariff"].name
    rules.remember_booking_inputs(b, q)
    for check in rules.public_rule_checks(b, q, offer["draft"]["form_revision"]):
        rules.remember_request_check(db, b, check, None)
    return q


def accepted_quote(db, b):
    try:
        acceptance = json.loads(b.individual_acceptance_json)
        accepted_at=datetime.fromisoformat(acceptance["accepted_at"])
        if accepted_at.tzinfo is not None or accepted_at>utcnow():
            raise ValueError
        offer,q=verify_offer(db,b,allow_accepted=True,request_at=accepted_at)
        keys={"offer_digest","accepted_at"}
        if q.get("deferred_extras"):
            keys.add("deferred_ack_digest")
        if (
            type(acceptance) is not dict or set(acceptance)!=keys
            or acceptance["offer_digest"] != offer["digest"]
            or q.get("deferred_extras") and acceptance["deferred_ack_digest"]!=rules.deferred_digest(q["deferred_extras"])
        ):
            raise ValueError
        if (
            not datetime.fromisoformat(offer["issued_at"])
            <= accepted_at
            < datetime.fromisoformat(offer["expires_at"])
        ):
            raise ValueError
        if b.individual_verified_at is None or b.individual_verified_at > accepted_at:
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ResourceInputError(
            "Eine eindeutige Annahme des individuellen Preisangebots fehlt."
        ) from None
    return q


def expire_inquiries(db, now):
    """Expire unconfirmed or elapsed inquiries without touching availability."""
    rows = db.scalars(select(ResourceBooking).where(
        ResourceBooking.pricing_basis == "individual",
        ResourceBooking.status.in_((rs.INDIVIDUAL_UNVERIFIED, rs.INDIVIDUAL_INQUIRY, rs.INDIVIDUAL_OFFERED)),
    ))
    count = 0
    for b in rows:
        if b.starts_at <= now or (
            b.status == rs.INDIVIDUAL_UNVERIFIED
            and b.created_at + timedelta(hours=VERIFY_HOURS) <= now
        ):
            b.status = rs.INDIVIDUAL_WITHDRAWN
            rs._note(b, "Preisanfrage abgelaufen; keine Buchung oder Zahlung.")
            count += 1
        elif b.status == rs.INDIVIDUAL_OFFERED:
            try:
                expired = datetime.fromisoformat(json.loads(b.individual_offer_json)["expires_at"]) <= now
            except (TypeError, ValueError, KeyError):
                expired = True
            if expired:
                b.status = rs.INDIVIDUAL_INQUIRY
                rs._note(b, "Preisangebot abgelaufen; erneutes Angebot möglich.")
                count += 1
    return count
