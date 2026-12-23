"""Constrained, versioned pricing policy on the existing sourced rule.

No expressions or implicit prices. Complex rows are persisted as manual/null
for older binaries. Currency amounts are integer cents.
"""

import json
import re
from datetime import date
from hashlib import sha256
from .resource_input_errors import ResourceInputError
from . import resource_participant_pricing as participant_pricing, resource_payment_terms as payment_terms, resource_priority as priority_rules

MAX_CENTS = 999_999_999
SEASON_ROWS = 6
SEASON_KEYS = {
    f"season_{name}_{i}"
    for name in ("from", "until", "state", "amount", "locator")
    for i in range(1, SEASON_ROWS + 1)
}
EVENT_METHODS = {
    "event_fixed": "Veranstaltungspauschale",
    "event_person": "Veranstaltung je Person",
    "event_group": "Veranstaltung je angefangene Gruppe",
    "event_choice": "Wahlpreis · Pauschale oder Personen-/Gruppenpreis",
    "event_tier": "Veranstaltungspauschale nach Personenzahl",
    "event_ticket_actual":"Grundmiete nach tatsächlichem Eintritt",
}
CHOICE_KEYS = {
    "choice_person_amount",
    "choice_flat_min",
    "choice_flat_max",
    "choice_person_min",
    "choice_person_max",
}
DEPOSIT_ROWS = 4
DEPOSIT_KEYS = {
    f"deposit_{k}_{i}"
    for k in ("from", "until", "kind", "value", "locator", "authority")
    for i in range(1, DEPOSIT_ROWS + 1)
}
EXTRA_RULE_ROWS = 6
EXTRA_RULE_KEYS = {
    f"rule_extra_{key}_{i}"
    for key in ("id", "mode", "amount", "locator", "actual", "rate", "unit","daily","ticket_percent","ticket_min","ticket_free_counts","tail_from","tail_until","tail_amount","tail_size","tail_increment")
    for i in range(1, EXTRA_RULE_ROWS + 1)
}
EVENT_TIER_ROWS = 6
EVENT_TIER_KEYS = {
    f"event_tier_{k}_{i}"
    for k in ("upto", "amount", "locator")
    for i in range(1, EVENT_TIER_ROWS + 1)
}
INDIVIDUAL_FORM_KEYS = {
    "individual_authority",
    "individual_terms",
    "individual_allow_free",
}
DECISION_FIELDS = (
    "decision_state",
    "decision_amount",
    "decision_reference",
    "decision_authority",
    "decision_reason",
)
DEPOSIT_DECISION_FIELDS = ("deposit_order", "deposit_authority", "deposit_reference", "deposit_reason")


class DepositDecisionRequired(ValueError):
    def __init__(self, context):
        super().__init__("Für die Kaution ist eine dokumentierte Anordnung der Verwaltung erforderlich.")
        self.context = context


CANCEL_ROWS=6
CANCEL_CORRECTION_ROWS=3
CANCEL_CORRECTION_KEYS={f"cancel_correction_{k}_{i}" for i in range(1,CANCEL_CORRECTION_ROWS+1) for k in ("kind","locator","authority","terms")}
CANCEL_KEYS={"cancel_self","cancel_extras","cancel_due_days","cancel_due_locator"}|{
    f"cancel_{key}_{i}" for i in range(1,CANCEL_ROWS+1) for key in ("until","method","value","basis","locator")
} | CANCEL_CORRECTION_KEYS
NOTICE_KEYS={"notice_days","notice_locator"}
DAY_WINDOW_KEYS={"day_window_start","day_window_end","day_window_end_mode","day_window_locator"}
QUOTA_KEYS={"quota_key","quota_allowance","quota_locator"}
PERIODIC_KEYS={"periodic_unit","periodic_amount","periodic_locator","periodic_credit","periodic_credit_locator","periodic_due_basis","periodic_due_days","periodic_due_locator","periodic_report_days","periodic_report_locator"}
DURATION_ROWS=6
DURATION_KEYS={"duration_mode"}|{f"duration_{key}_{i}" for i in range(1,DURATION_ROWS+1) for key in ("upto","method","amount","locator")}
TICKET_KEYS={"ticket_percent","ticket_min","ticket_free_counts"}
POLICY_FORM_KEYS = (
    SEASON_KEYS | TICKET_KEYS | CANCEL_KEYS | DURATION_KEYS | NOTICE_KEYS | DAY_WINDOW_KEYS | payment_terms.FORM_KEYS | priority_rules.FORM_KEYS | QUOTA_KEYS | PERIODIC_KEYS
    | {"policy_revision", "event_group_size"}
    | CHOICE_KEYS
    | DEPOSIT_KEYS
    | EXTRA_RULE_KEYS
    | EVENT_TIER_KEYS
    | INDIVIDUAL_FORM_KEYS
    | participant_pricing.MINIMUM_KEYS | participant_pricing.PERSON_KEYS
)
_AMOUNT = re.compile(r"[0-9]{1,7}(?:[,.][0-9]{1,2})?")


def digest(raw):
    return sha256((raw or "").encode("utf-8")).hexdigest()


def month_day(value):
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[0-9]{2}-[0-9]{2}", value)
        or value == "02-29"
    ):
        raise ValueError("Saisongrenzen bitte als MM-TT ohne den 29. Februar angeben.")
    try:
        return date.fromisoformat("2000-" + value).timetuple().tm_yday
    except ValueError:
        raise ValueError("Bitte gültige Saisongrenzen angeben.") from None


def cents(raw):
    if not isinstance(raw, str) or not _AMOUNT.fullmatch(raw.strip()):
        raise ValueError("Bitte einen Eurobetrag ohne Tausendertrennzeichen eingeben.")
    eu, _, dec = raw.strip().replace(",", ".").partition(".")
    return int(eu) * 100 + int(dec.ljust(2, "0"))


def locator(raw):
    if not isinstance(raw, str) or not 1 <= len(" ".join(raw.split())) <= 160:
        raise ValueError("Bitte je Saison eine konkrete Fundstelle angeben.")
    return " ".join(raw.split())


def season_days(first, until):
    a, b = month_day(first), month_day(until)
    if a == b:
        raise ValueError("Saisonbeginn und Saisonende dürfen nicht gleich sein.")
    return set(range(a, b)) if a < b else set(range(a, 367)) | set(range(1, b))


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value
    ):
        raise ValueError("Bitte ein gültiges Kautionsdatum wählen.")
    return date.fromisoformat(value).isoformat()


def canonical_deposits(rows):
    if type(rows) is not list or not 1 <= len(rows) <= DEPOSIT_ROWS:
        raise ValueError("Bitte ein bis vier Kautionszeiträume erfassen.")
    out = []
    for row in rows:
        keys = {"from", "until", "kind", "value", "source_locator"}
        if type(row) is not dict or not keys <= set(row) <= keys | {"order_authority"}:
            raise ValueError("Unvollständige Kautionsregel.")
        first = _date(row["from"])
        end = _date(row["until"]) if row["until"] else ""
        if end and end <= first:
            raise ValueError("Kautionsende muss nach dem Beginn liegen.")
        kind, value = row["kind"], row["value"]
        if not (
            (kind == "fixed" and type(value) is int and 0 < value <= MAX_CENTS)
            or (kind == "percent" and type(value) is int and 1 <= value <= 1000)
            or (kind == "free" and type(value) is int and value == 0)
            or (kind == "manual" and value is None)
        ):
            raise ValueError("Kautionsart und Betrag passen nicht zusammen.")
        if any(
            (not other["until"] or first < other["until"])
            and (not end or other["from"] < end)
            for other in out
        ):
            raise ValueError("Kautionszeiträume überschneiden sich.")
        item = {"from": first, "until": end, "kind": kind, "value": value,
                "source_locator": locator(row["source_locator"])}
        if "order_authority" in row:
            if kind not in ("fixed","percent"):
                raise ValueError("Eine Anordnung benötigt einen konkret belegten Kautionsbetrag oder Prozentsatz.")
            item["order_authority"] = decision_text(row["order_authority"],160,"Zuständige Stelle")
        out.append(item)
    return sorted(out, key=lambda r: r["from"])


def deposit_from_form(data, rule_start, rule_end):
    rows = []
    for i in range(1, DEPOSIT_ROWS + 1):
        first, end, kind, raw, where = (
            data.get(f"deposit_{key}_{i}", "").strip()
            for key in ("from", "until", "kind", "value", "locator")
        )
        authority = data.get(f"deposit_authority_{i}","").strip()
        if not any((first, end, kind, raw, where, authority)):
            continue
        if kind == "fixed":
            value = cents(raw)
        elif kind == "percent":
            if not re.fullmatch(r"[0-9]{1,4}", raw):
                raise ValueError(
                    "Bitte den Kautionsprozentsatz als ganze Zahl angeben."
                )
            value = int(raw)
        elif kind in ("free", "manual") and not raw:
            value = 0 if kind == "free" else None
        else:
            raise ValueError("Kautionsart und Betrag passen nicht zusammen.")
        rows.append(
            {
                "from": first,
                "until": end,
                "kind": kind,
                "value": value,
                "source_locator": where,
                **({"order_authority": authority} if authority else {}),
            }
        )
    if not rows:
        return []
    rows = canonical_deposits(rows)
    if any(
        row["from"] < rule_start
        or rule_end
        and (not row["until"] or row["until"] > rule_end)
        for row in rows
    ):
        raise ValueError(
            "Die Kautionsregel muss innerhalb der Geltung der Preisregel liegen."
        )
    return rows


def deposit_on_day(rows, day, rent_cents, *, decision=None, actor_id=None, pending=False):
    selected = next(
        (
            row
            for row in rows
            if row["from"] <= day and (not row["until"] or day < row["until"])
        ),
        None,
    )
    if not selected or selected["kind"] == "manual":
        raise ResourceInputError(
            "Für den ersten Nutzungstag fehlt eine eindeutig belegte Kaution."
        )
    kind, value = selected["kind"], selected["value"]
    amount = (rent_cents * value + 50) // 100 if kind == "percent" else value
    if type(amount) is not int or not 0 <= amount <= MAX_CENTS:
        raise ResourceInputError("Die Kaution überschreitet den darstellbaren Betrag.")
    evidence = {"selected": selected, "day": day, "amount_cents": amount,
                "rent_basis_cents": rent_cents if kind == "percent" else None}
    if selected.get("order_authority"):
        if pending:
            if actor_id is not None or decision is not None:
                raise ResourceInputError("Offene Kautionsanfrage und Anordnung müssen getrennt bleiben.")
            return evidence | {"amount_cents":0,"pending":True}
        if decision is None:
            raise DepositDecisionRequired({"selected":selected,"day":day,"amount_cents":amount})
        checked=checked_deposit_decision(selected,decision,actor_id)
        evidence["decision"]=checked
        evidence["amount_cents"]=amount if checked["state"]=="ordered" else 0
    elif decision is not None:
        raise ResourceInputError("Für diese Kaution ist keine Anordnung vorgesehen.")
    return evidence


def deposit_decision_from_form(data, actor_id):
    return {"state":data.get("deposit_order"),"actor_id":actor_id,
            "authority":decision_text(data.get("deposit_authority"),160,"Entscheidende Stelle"),
            "reference":decision_text(data.get("deposit_reference"),200,"Entscheidungsnachweis"),
            "reason":decision_text(data.get("deposit_reason"),500,"Begründung")}


def checked_deposit_decision(selected, decision, actor_id):
    if (type(decision) is not dict or set(decision)!={"state","actor_id","authority","reference","reason"}
            or type(actor_id) is not int or actor_id<=0 or type(decision["actor_id"]) is not int
            or decision["actor_id"]!=actor_id or decision["state"] not in ("ordered","not_ordered")):
        raise ResourceInputError("Bitte eine dokumentierte Kautionsentscheidung erfassen.")
    canonical=deposit_decision_from_form({"deposit_order":decision["state"],"deposit_authority":decision["authority"],
        "deposit_reference":decision["reference"],"deposit_reason":decision["reason"]},actor_id)
    if canonical["authority"]!=selected["order_authority"]:
        raise ResourceInputError("Die dokumentierte Entscheidungsstelle stimmt nicht mit der Kautionsregel überein.")
    return canonical


def canonical_tier_tail(row):
    keys={"from","until","amount_cents","group_size","increment_cents"}
    if type(row) is not dict or set(row)!=keys or any(type(row[k]) is not int for k in keys):
        raise ValueError("Unvollständige fortlaufende Personenstaffel.")
    if not (1<=row["from"]<=row["until"]<=100000 and 1<=row["group_size"]<=100000
            and 0<=row["amount_cents"]<=MAX_CENTS and 0<row["increment_cents"]<=MAX_CENTS):
        raise ValueError("Bitte Anfangsbereich und Betrag sowie Größe und Zuschlag je weiterer angefangener Gruppe ausdrücklich angeben.")
    return dict(row)


def tier_tail_from_form(data,index):
    first,last,amount,size,increment=(data.get(f"rule_extra_tail_{key}_{index}","").strip()
        for key in ("from","until","amount","size","increment"))
    if not any((first,last,amount,size,increment)):return None
    if not all(re.fullmatch(r"[1-9][0-9]{0,5}",x) for x in (first,last,size)) or not amount or not increment:
        raise ValueError("Bitte die fortlaufende Staffel vollständig erfassen; keine automatische Ergänzung.")
    return canonical_tier_tail({"from":int(first),"until":int(last),"amount_cents":cents(amount),
                                "group_size":int(size),"increment_cents":cents(increment)})


def canonical_extra_rules(rows):
    if type(rows) is not list or not 1 <= len(rows) <= EXTRA_RULE_ROWS:
        raise ValueError("Bitte ein bis sechs belegte Zusatzleistungsregeln erfassen.")
    out = []
    seen = set()
    for row in rows:
        keys={"extra_id","mode","unit_cents","source_locator"}
        if type(row) is not dict or not keys<=set(row)<=keys|{"actual","daily_person","tier_tail"}:
            raise ValueError("Unvollständige Zusatzleistungsregel.")
        eid, mode, amount = row["extra_id"], row["mode"], row["unit_cents"]
        if (
            type(eid) is not int
            or not 1 <= eid < 2**63
            or eid in seen
            or mode not in ("required", "optional", "excluded")
            or amount is not None
            and (type(amount) is not int or not 0 <= amount <= MAX_CENTS)
            or mode == "excluded"
            and amount is not None
        ):
            raise ValueError("Ungültige oder doppelte Zusatzleistungsregel.")
        canonical=dict(row, source_locator=locator(row["source_locator"]))
        if "daily_person" in row and (row["daily_person"] is not True or mode=="excluded" or "actual" in row):
            raise ValueError("Tagesmultiplikator nur für ausdrücklich belegte Personen-Zusatzleistungen.")
        if "tier_tail" in row:
            if mode=="excluded" or amount is not None or "actual" in row:
                raise ValueError("Fortlaufende Personenstaffel nur für eine bepreiste Pflicht- oder Wahlleistung.")
            canonical["tier_tail"]=canonical_tier_tail(row["tier_tail"])
        if "actual" in row:
            if amount is not None or mode=="excluded":
                raise ValueError("Eine Istkostenregel braucht eine Pflicht- oder Wahlleistung ohne vorab festgesetzten Betrag.")
            canonical["actual"]=canonical_actual(row["actual"])
            if canonical["actual"]["method"]=="tickets" and mode!="required":
                raise ValueError("Ein belegtes zusätzliches Eintrittsentgelt muss für die gewählte Nutzungsart verbindlich sein.")
        seen.add(eid)
        out.append(canonical)
    return sorted(out, key=lambda item: item["extra_id"])


def canonical_actual(raw):
    if type(raw) is dict and raw.get("method")=="tickets":
        if (set(raw)!={"method","percent","minimum_cents","count_free"} or type(raw["percent"]) is not int
                or not 1<=raw["percent"]<=100 or type(raw["minimum_cents"]) is not int
                or not 0<=raw["minimum_cents"]<=MAX_CENTS or type(raw["count_free"]) is not bool):
            raise ValueError("Bitte Prozentsatz, Mindestbetrag und Behandlung der Freikarten ausdrücklich festlegen.")
        return dict(raw)
    if type(raw) is not dict or set(raw)!={"method","rate_cents","unit"}:
        raise ValueError("Unvollständige Istkostenregel.")
    method,rate,unit=raw["method"],raw["rate_cents"],raw["unit"]
    if method=="invoice" and rate is None and unit=="":
        return {"method":method,"rate_cents":None,"unit":""}
    if method=="meter" and type(rate) is int and 0<rate<=MAX_CENTS:
        return {"method":method,"rate_cents":rate,"unit":decision_text(unit,40,"Messeinheit")}
    raise ValueError("Bitte Rechnungsaufwand oder belegten Messsatz je Einheit erfassen.")


def extra_rules_from_form(data, res):
    rows = []
    known = {x.id: x for x in res.extras if x.active}
    for i in range(1, EXTRA_RULE_ROWS + 1):
        raw_id, mode, amount, ref = (
            data.get(f"rule_extra_{key}_{i}", "").strip()
            for key in ("id", "mode", "amount", "locator")
        )
        method,rate,unit=(data.get(f"rule_extra_{key}_{i}","").strip() for key in ("actual","rate","unit"))
        daily=data.get(f"rule_extra_daily_{i}","").strip()
        ticket_pct,ticket_min,ticket_free=(data.get(f"rule_extra_ticket_{key}_{i}","").strip() for key in ("percent","min","free_counts"))
        tail=tier_tail_from_form(data,i)
        if not any((raw_id, mode, amount, ref,method,rate,unit,daily,ticket_pct,ticket_min,ticket_free,tail)):
            continue
        if not re.fullmatch(r"[1-9][0-9]{0,18}", raw_id) or int(raw_id) not in known:
            raise ValueError(
                "Bitte eine aktive Zusatzleistung dieser Ressource auswählen."
            )
        eid = int(raw_id)
        ex = known[eid]
        if mode == "optional" and ex.cancel_rule == "only":
            raise ValueError(
                "Reine Absagekosten können nur ausdrücklich gelten oder entfallen."
            )
        if amount and ex.per == "tier":
            raise ValueError(
                "Eine Personenstaffel braucht eine eigene Staffeldefinition, keinen Einzelbetrag."
            )
        item={"extra_id":eid,"mode":mode,"unit_cents":cents(amount) if amount else None,"source_locator":ref}
        if tail:
            if ex.per!="tier":
                raise ValueError("Eine fortlaufende Staffel muss an eine vorhandene Personenstaffel angeknüpft werden.")
            from . import resources
            resources.validate_tier_tail(ex,tail)
            item["tier_tail"]=tail
        if daily:
            if daily!="1" or ex.per not in ("person","persons","tier") or ex.min_cents or ex.max_cents or ex.cancel_rule=="only" or method or rate or unit:
                raise ValueError("Je Nutzungstag nur für belegte Personenpreise ohne unklare Mindest-/Höchstgrenzen oder Ist-/Absagekosten.")
            item["daily_person"]=True
        if method or rate or unit or ticket_pct or ticket_min or ticket_free:
            if mode=="excluded" or amount or ex.per!="once" or ex.max_qty!=1 or ex.min_cents or ex.max_cents or ex.cancel_rule in ("keep","only"):
                raise ValueError("Istkosten benötigen eine einmalige Pflicht- oder Wahlleistung ohne vorab festgesetzten Preis oder Absagekosten.")
            if method=="tickets":
                if rate or unit or not re.fullmatch(r"[1-9][0-9]{0,2}",ticket_pct) or not ticket_min or ticket_free not in ("yes","no"):
                    raise ValueError("Bitte den Eintrittsprozentsatz, den Mindestbetrag pro Besucher und die Behandlung der Freikarten ausdrücklich angeben.")
                item["actual"]=canonical_actual({"method":"tickets","percent":int(ticket_pct),"minimum_cents":cents(ticket_min),"count_free":ticket_free=="yes"})
            else:
                if ticket_pct or ticket_min or ticket_free:
                    raise ValueError("Eintrittsparameter gelten nur bei einem belegten Eintrittsentgelt.")
                item["actual"]=canonical_actual({"method":method,"rate_cents":cents(rate) if rate else None,"unit":unit})
        rows.append(item)
    return canonical_extra_rules(rows) if rows else []


def event_tier_rows(rows):
    if type(rows) is not list or not 1 <= len(rows) <= EVENT_TIER_ROWS:
        raise ValueError("Bitte eine bis sechs belegte Personenstaffeln angeben.")
    out = []
    seen = set()
    for row in rows:
        if type(row) is not dict or set(row) != {"upto", "cents", "source_locator"}:
            raise ValueError("Unvollständige Personenstaffel.")
        bound, amount = row["upto"], row["cents"]
        if (
            type(bound) is not int
            or not 0 <= bound <= 100000
            or bound in seen
            or type(amount) is not int
            or not 0 <= amount <= MAX_CENTS
        ):
            raise ValueError("Ungültige oder doppelte Personenstaffel.")
        seen.add(bound)
        out.append(dict(row, source_locator=locator(row["source_locator"])))
    return sorted(out, key=lambda item: item["upto"] or 10**9)


def event_tiers_from_form(data):
    rows = []
    for i in range(1, EVENT_TIER_ROWS + 1):
        bound, amount, ref = (
            data.get(f"event_tier_{k}_{i}", "").strip()
            for k in ("upto", "amount", "locator")
        )
        if not any((bound, amount, ref)):
            continue
        if not re.fullmatch(r"[0-9]{1,6}", bound):
            raise ValueError(
                "Bitte die Obergrenze oder ausdrücklich 0 für alle größeren Gruppen angeben."
            )
        rows.append({"upto": int(bound), "cents": cents(amount), "source_locator": ref})
    return event_tier_rows(rows)


def decision_text(raw, limit, label):
    value = " ".join(raw.split()) if isinstance(raw, str) else ""
    if not 1 <= len(value) <= limit:
        raise ValueError(
            f"{label} bitte vollständig angeben (höchstens {limit} Zeichen)."
        )
    return value


def individual_from_form(data):
    policy = {
        "v": 1,
        "kind": "individual",
        "authority": decision_text(
            data.get("individual_authority"), 160, "Zuständige Stelle"
        ),
        "terms": decision_text(
            data.get("individual_terms"), 500, "Entscheidungsvoraussetzungen"
        ),
        "allow_free": data.get("individual_allow_free") == "1",
    }
    return json.dumps(
        canonical(policy), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )


def decision_from_form(data, actor_id):
    state = data.get("decision_state")
    raw = str(data.get("decision_amount") or "").strip()
    if state == "fixed":
        amount = cents(raw)
        if amount <= 0:
            raise ValueError(
                "Für eine ausdrücklich unentgeltliche Entscheidung bitte diesen Status wählen."
            )
    elif state == "free" and not raw:
        amount = 0
    else:
        raise ValueError(
            "Bitte einen gültigen Einzelfallpreis oder ausdrücklich unentgeltlich auswählen."
        )
    return {
        "state": state,
        "amount_cents": amount,
        "actor_id": actor_id,
        "reference": decision_text(
            data.get("decision_reference"), 200, "Entscheidungsnachweis"
        ),
        "authority": decision_text(
            data.get("decision_authority"), 160, "Entscheidende Stelle"
        ),
        "reason": decision_text(data.get("decision_reason"), 500, "Begründung"),
    }


def checked_individual_decision(policy, decision, actor_id):
    keys = {"state", "amount_cents", "actor_id", "reference", "authority", "reason"}
    if (
        type(decision) is not dict
        or set(decision) != keys
        or type(actor_id) is not int
        or actor_id <= 0
        or type(decision["actor_id"]) is not int
        or decision["actor_id"] != actor_id
    ):
        raise ValueError(
            "Bitte eine belegte Entscheidung der verwaltenden Person erfassen."
        )
    canonical = {
        "state": decision["state"],
        "amount_cents": decision["amount_cents"],
        "actor_id": actor_id,
        "reference": decision_text(decision["reference"], 200, "Entscheidungsnachweis"),
        "authority": decision_text(decision["authority"], 160, "Entscheidende Stelle"),
        "reason": decision_text(decision["reason"], 500, "Begründung"),
    }
    if canonical["authority"] != policy["authority"]:
        raise ValueError(
            "Die dokumentierte Entscheidungsstelle stimmt nicht mit der Preisregel überein."
        )
    state, amount = canonical["state"], canonical["amount_cents"]
    if not (
        type(amount) is int
        and (
            state == "fixed"
            and 0 < amount <= MAX_CENTS
            or state == "free"
            and amount == 0
            and policy["allow_free"]
        )
    ):
        raise ValueError(
            "Diese Einzelfallentscheidung ist nach der Preisregel nicht zulässig."
        )
    return canonical


def canonical_cancellation(policy):
    keys={"self_cancel","additional_terms","due_days","due_locator","rows"}
    if (type(policy) is not dict or set(policy) not in (keys,keys|{"corrections"}) or type(policy["self_cancel"]) is not bool
            or policy["additional_terms"] not in ("include","exclude") or type(policy["rows"]) is not list
            or not 1<=len(policy["rows"])<=CANCEL_ROWS):
        raise ValueError("Unvollständige Absageregel.")
    rows=[]
    seen=set()
    for row in policy["rows"]:
        if type(row) is not dict or set(row)!={"until","method","value","basis","source_locator"}:
            raise ValueError("Unvollständige Absagestufe.")
        end,method,value,basis=row["until"],row["method"],row["value"],row["basis"]
        if end is not None and (type(end) is not int or not 1<=end<=3650) or end in seen:
            raise ValueError("Absagefristen müssen eindeutig und positiv sein.")
        seen.add(end)
        if not ((method=="fixed" and type(value) is int and 0<value<=MAX_CENTS and not basis)
            or (method=="percent" and type(value) is int and 1<=value<=100 and basis in ("rent","known_total"))
            or (method=="free" and type(value) is int and value==0 and not basis)
            or (method=="manual" and value is None and not basis)):
            raise ValueError("Absagebetrag und Bemessungsgrundlage passen nicht zusammen.")
        rows.append(dict(row,source_locator=locator(row["source_locator"])))
    if None not in seen:
        raise ValueError("Bitte eine abschließende offene Absagestufe erfassen, auch wenn sie manuell geprüft werden muss.")
    due=policy["due_days"]
    if due is None:
        if policy["due_locator"]:
            raise ValueError("Fälligkeit und Fundstelle gemeinsam erfassen.")
    elif type(due) is not int or not 0<=due<=3650:
        raise ValueError("Ungültige Zahlungsfrist.")
    result=dict(policy,rows=sorted(rows,key=lambda r:r["until"] or 10**9),
                due_locator=locator(policy["due_locator"]) if due is not None else "")
    if "corrections" in policy:
        corrections=policy["corrections"];seen=set()
        if type(corrections) is not list or not 1<=len(corrections)<=CANCEL_CORRECTION_ROWS:
            raise ValueError("Bitte ausdrücklich belegte Berichtigungsgründe erfassen.")
        checked=[]
        for row in corrections:
            if type(row) is not dict or set(row)!={"kind","source_locator","authority","terms"} or row["kind"] not in ("relet","hardship","discretion") or row["kind"] in seen:
                raise ValueError("Bitte eindeutige Gründe für eine spätere Absageberichtigung wählen.")
            seen.add(row["kind"])
            checked.append(dict(row,source_locator=locator(row["source_locator"]),
                          authority=decision_text(row["authority"],160,"Zuständige Stelle"),
                          terms=decision_text(row["terms"],500,"Belegte Voraussetzungen")))
        result["corrections"]=checked
    return result


def cancellation_from_form(data):
    raw_self=data.get("cancel_self","")
    raw_extras=data.get("cancel_extras","")
    raw_due=data.get("cancel_due_days","").strip()
    raw_locator=data.get("cancel_due_locator","").strip()
    rows=[]
    for i in range(1,CANCEL_ROWS+1):
        end,method,raw,basis,ref=(data.get(f"cancel_{key}_{i}","").strip() for key in ("until","method","value","basis","locator"))
        if not any((end,method,raw,basis,ref)):
            continue
        if end and not re.fullmatch(r"[0-9]{1,4}",end):
            raise ValueError("Bitte eine Absagefrist in Kalendertagen angeben.")
        if method=="fixed":
            value=cents(raw)
        elif method=="percent" and re.fullmatch(r"[0-9]{1,3}",raw):
            value=int(raw)
        elif method in ("free","manual") and not raw:
            value=0 if method=="free" else None
        else:
            raise ValueError("Ungültiger Absagepreis.")
        rows.append({"until":int(end) if end else None,"method":method,"value":value,"basis":basis,"source_locator":ref})
    corrections=[]
    for i in range(1,CANCEL_CORRECTION_ROWS+1):
        kind,ref,authority,terms=(data.get(f"cancel_correction_{k}_{i}","").strip() for k in ("kind","locator","authority","terms"))
        if any((kind,ref,authority,terms)):
            corrections.append({"kind":kind,"source_locator":ref,"authority":authority,"terms":terms})
    if not any((raw_self,raw_extras,raw_due,raw_locator,rows,corrections)):
        return None
    if raw_self not in ("yes","no") or raw_extras not in ("include","exclude") or raw_due and not re.fullmatch(r"[0-9]{1,4}",raw_due):
        raise ValueError("Bitte Selbststornierung, Zusatzkostenbehandlung und ggf. Fälligkeit ausdrücklich festlegen.")
    return canonical_cancellation({"self_cancel":raw_self=="yes","additional_terms":raw_extras,
          "due_days":int(raw_due) if raw_due else None,"due_locator":raw_locator,"rows":rows}|({"corrections":corrections} if corrections else {}))


def canonical_duration(policy):
    if (type(policy) is not dict or set(policy)!={"v","kind","mode","rows"}
            or type(policy["v"]) is not int or policy["v"]!=1 or policy["kind"]!="duration" or policy["mode"] not in ("hour","block")
            or type(policy["rows"]) is not list or not 1<=len(policy["rows"])<=6):
        raise ValueError("Unvollständige Dauerpreisregel.")
    rows=[]
    seen=set()
    for row in policy["rows"]:
        if type(row) is not dict or set(row)!={"upto_minutes","method","cents","source_locator"}:
            raise ValueError("Unvollständige Dauerpreisstufe.")
        end,method,amount=row["upto_minutes"],row["method"],row["cents"]
        if end is not None and (type(end) is not int or not 1<=end<=1440) or end in seen:
            raise ValueError("Die Dauergrenzen müssen eindeutig sein.")
        seen.add(end)
        if not ((method in ("hour_started","hour_exact","flat","block_count") and type(amount) is int and 0<amount<=MAX_CENTS)
                or (method=="free" and type(amount) is int and amount==0)
                or (method=="manual" and amount is None)):
            raise ValueError("Dauerpreis und Betrag passen nicht zusammen.")
        if method=="block_count" and policy["mode"]!="block":
            raise ValueError("Blockpreise benötigen die Buchungsart Zeitblock.")
        ref=row["source_locator"]
        if not isinstance(ref,str) or not ref.strip() or len(ref)>160:
            raise ValueError("Eine eindeutige Fundstelle ist erforderlich.")
        rows.append(dict(row,source_locator=" ".join(ref.split())))
    if None not in seen:
        raise ValueError("Eine abschließende offene Dauerstufe ist erforderlich.")
    return dict(policy,rows=sorted(rows,key=lambda x:x["upto_minutes"] or 10**9))


def duration_component(policy,minutes,blocks=0):
    if type(minutes) is not int or not 1<=minutes<=1440 or type(blocks) is not int or blocks<0:
        raise ResourceInputError("Die Nutzungsdauer ist nicht eindeutig.")
    row=next((x for x in policy["rows"] if x["upto_minutes"] is None or minutes<=x["upto_minutes"]),None)
    if row is None or row["method"]=="manual":
        raise ResourceInputError("Für diese Dauer ist kein eindeutig belegter Preis festgesetzt.")
    method=row["method"]
    rate=row["cents"]
    if method=="hour_started":qty=(minutes+59)//60; amount=qty*rate
    elif method=="hour_exact":qty=1; amount=(minutes*rate+30)//60
    elif method=="block_count":
        if blocks<1:raise ResourceInputError("Kein eindeutig ausgewählter Zeitblock.")
        qty=blocks; amount=qty*rate
    else:qty=1; amount=rate
    if not 0<=amount<=MAX_CENTS:raise ResourceInputError("Dauerpreis überschreitet den darstellbaren Betrag.")
    return {"method":method,"minutes":minutes,"blocks":blocks,"qty":qty,"unit_cents":rate,"amount_cents":amount,"selected_tier":row}


def duration_from_form(data):
    mode=data.get("duration_mode")
    rows=[]
    for i in range(1,DURATION_ROWS+1):
        end,method,raw,ref=(data.get(f"duration_{key}_{i}","").strip() for key in ("upto","method","amount","locator"))
        if not any((end,method,raw,ref)):
            continue
        if end and not re.fullmatch(r"[0-9]{1,4}",end):
            raise ValueError("Bitte die Dauergrenze in ganzen Minuten angeben.")
        if method in ("hour_started","hour_exact","flat","block_count"):
            amount=cents(raw)
        elif method in ("free","manual") and not raw:
            amount=0 if method=="free" else None
        else:
            raise ValueError("Ungültige Dauerpreisart.")
        rows.append({"upto_minutes":int(end) if end else None,"method":method,"cents":amount,"source_locator":ref})
    return json.dumps(canonical_duration({"v":1,"kind":"duration","mode":mode,"rows":rows}),
                      ensure_ascii=False,sort_keys=True,separators=(",",":"))


def canonical_notice(policy):
    if type(policy) is not dict or set(policy)!={"calendar_days","source_locator"} or type(policy["calendar_days"]) is not int or not 0<=policy["calendar_days"]<=3650:
        raise ValueError("Bitte eine ausdrücklich belegte Antragsfrist in Kalendertagen angeben.")
    return dict(policy,source_locator=locator(policy["source_locator"]))


def notice_from_form(data):
    raw=data.get("notice_days","").strip()
    ref=data.get("notice_locator","").strip()
    if not raw and not ref:return None
    if not re.fullmatch(r"[0-9]{1,4}",raw):
        raise ValueError("Bitte die Antragsfrist in Kalendertagen angeben, 0 nur bei belegter Ausnahme.")
    return canonical_notice({"calendar_days":int(raw),"source_locator":ref})


def canonical_quota(policy):
    if (type(policy) is not dict or set(policy)!={"key","allowance","source_locator"}
        or type(policy["key"]) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}",policy["key"])
        or type(policy["allowance"]) is not int or not 1<=policy["allowance"]<=366):
        raise ValueError("Bitte einen gemeinsamen Kontingentschlüssel und die belegte Anzahl je Kalenderjahr angeben.")
    return dict(policy,source_locator=locator(policy["source_locator"]))


def quota_from_form(data):
    key,amount,ref=(str(data.get(k) or "").strip() for k in ("quota_key","quota_allowance","quota_locator"))
    if not any((key,amount,ref)):return None
    if not re.fullmatch(r"[0-9]{1,3}",amount):
        raise ValueError("Bitte die ausdrücklich belegte Anzahl jährlicher Freinutzungen angeben.")
    return canonical_quota({"key":key,"allowance":int(amount),"source_locator":ref})


def canonical_periodic(policy):
    keys={"v","kind","unit","amount_cents","source_locator","credit_cents","credit_locator",
          "due_basis","due_days","due_locator"}
    report_keys={"report_days","report_locator"}
    if (type(policy) is not dict or set(policy) not in (keys,keys|report_keys) or type(policy.get("v")) is not int or policy.get("v")!=1 or policy.get("kind")!="periodic"
        or policy["unit"] not in ("month","year") or type(policy["amount_cents"]) is not int
        or not 1<=policy["amount_cents"]<=MAX_CENTS):
        raise ValueError("Eine eindeutig belegte Monats- oder Jahresgebühr ist erforderlich.")
    credit=policy["credit_cents"];credit_ref=policy["credit_locator"]
    if credit is not None and (type(credit) is not int or not 1<=credit<=policy["amount_cents"]):
        raise ValueError("Der nachgewiesene Tagesabzug muss positiv und höchstens die Periodengebühr sein.")
    if (credit is None)!=(credit_ref==""):
        raise ValueError("Tagesabzug und dessen Fundstelle müssen gemeinsam angegeben werden.")
    basis=policy["due_basis"];days=policy["due_days"];ref=policy["due_locator"]
    if (basis not in ("","start","end") or basis and (type(days) is not int or not 0<=days<=3650)
        or not basis and (days is not None or ref!="")):
        raise ValueError("Bitte die belegte Fälligkeit vollständig angeben oder offen lassen.")
    if credit is not None and basis=="start":
        raise ValueError("Eine Gebühr mit nachträglichem Tagesabzug benötigt eine Fälligkeit nach der Abrechnungsperiode oder eine gesonderte belegte Entscheidung.")
    result=dict(policy,source_locator=locator(policy["source_locator"]),
          credit_locator=locator(credit_ref) if credit is not None else "",
          due_locator=locator(ref) if basis else "")
    if "report_days" in policy:
        if credit is None or type(policy["report_days"]) is not int or not 1<=policy["report_days"]<=366:
            raise ValueError("Eine gesonderte Meldefrist benötigt einen belegten Tagesabzug und 1 bis 366 Kalendertage nach Periodenende.")
        result["report_locator"]=locator(policy["report_locator"])
    return result


def periodic_from_form(data):
    raw=data.get("periodic_credit","").strip()
    due_raw=data.get("periodic_due_days","").strip()
    if due_raw and not re.fullmatch(r"[0-9]{1,4}",due_raw):
        raise ValueError("Die Fälligkeitsfrist ist in Kalendertagen anzugeben.")
    report_raw=data.get("periodic_report_days","").strip()
    report_ref=data.get("periodic_report_locator","").strip()
    if bool(report_raw)!=bool(report_ref) or report_raw and not re.fullmatch(r"[0-9]{1,3}",report_raw):
        raise ValueError("Bitte Meldefrist und Fundstelle gemeinsam angeben.")
    policy=canonical_periodic({"v":1,"kind":"periodic","unit":data.get("periodic_unit"),
        "amount_cents":cents(data.get("periodic_amount","")),"source_locator":data.get("periodic_locator",""),
        "credit_cents":cents(raw) if raw else None,"credit_locator":data.get("periodic_credit_locator",""),
        "due_basis":data.get("periodic_due_basis",""),"due_days":int(due_raw) if due_raw else None,
        "due_locator":data.get("periodic_due_locator","")} | ({"report_days":int(report_raw),"report_locator":report_ref} if report_raw else {}))
    return json.dumps(policy,ensure_ascii=False,sort_keys=True,separators=(",",":"))


def canonical_day_window(window):
    if type(window) is not dict or set(window)!={"start","end","next_day","source_locator"}:
        raise ValueError("Unvollständiges belegtes Nutzungszeitfenster.")
    start,end=window["start"],window["end"]
    if (not isinstance(start,str) or not isinstance(end,str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]",start)
        or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]",end)
        or type(window["next_day"]) is not bool or not window["next_day"] and end<=start):
        raise ValueError("Bitte Beginn, Ende und ausdrücklich den selben oder folgenden Tag angeben.")
    return dict(window,source_locator=locator(window["source_locator"]))


def day_window_from_form(data):
    start,end,mode,ref=(data.get(key,"").strip() for key in ("day_window_start","day_window_end","day_window_end_mode","day_window_locator"))
    if not any((start,end,mode,ref)):return None
    if mode not in ("same","next"):raise ValueError("Bitte den Rückgabetag ausdrücklich wählen.")
    return canonical_day_window({"start":start,"end":end,"next_day":mode=="next","source_locator":ref})


def canonical(policy):
    if type(policy) is dict and "priority_review" in policy:
        base=canonical({k:v for k,v in policy.items() if k!="priority_review"})
        return base|{"priority_review":priority_rules.canonical(policy["priority_review"])}
    if type(policy) is dict and "payment_terms" in policy:
        base=canonical({k:v for k,v in policy.items() if k!="payment_terms"})
        return base|{"payment_terms":payment_terms.canonical(policy["payment_terms"])}
    if type(policy) is dict and "day_window" in policy:
        base=canonical({k:v for k,v in policy.items() if k!="day_window"})
        if base.get("kind")=="duration":raise ValueError("Ein Tageszeitfenster kann nicht mit einem Stunden-/Blocktarif kombiniert werden.")
        return base|{"day_window":canonical_day_window(policy["day_window"])}
    if type(policy) is dict and "event_minimum" in policy:
        base=canonical({k:v for k,v in policy.items() if k!="event_minimum"})
        return base|{"event_minimum":participant_pricing.canonical_minimum(base,policy["event_minimum"])}
    if type(policy) is dict and "participants" in policy:
        base=canonical({k:v for k,v in policy.items() if k!="participants"})
        return base|{"participants":participant_pricing.canonical_participants(base,policy["participants"])}
    if type(policy) is dict and "annual_quota" in policy:
        base=canonical({k:v for k,v in policy.items() if k!="annual_quota"})
        if base.get("kind")!="daily" or base.get("state")!="free":
            raise ValueError("Eine Freinutzungsregel benötigt ausdrücklich unentgeltliche Grundmiete.")
        return base|{"annual_quota":canonical_quota(policy["annual_quota"])}

    if type(policy) is dict and "notice" in policy:
        base=canonical({k:v for k,v in policy.items() if k!="notice"})
        return base|{"notice":canonical_notice(policy["notice"])}
    if type(policy) is dict and "cancellation" in policy:
        base=canonical({k:v for k,v in policy.items() if k!="cancellation"})
        return base|{"cancellation":canonical_cancellation(policy["cancellation"])}
    if type(policy) is dict and "extra_rules" in policy:
        base = canonical({k: v for k, v in policy.items() if k != "extra_rules"})
        extras=canonical_extra_rules(policy["extra_rules"])
        tickets=[row for row in extras if row.get("actual",{}).get("method")=="tickets"]
        if len(tickets)>1 or tickets and base.get("method")=="event_ticket_actual":
            raise ValueError("Eintrittsentgelt darf nicht ohne getrennt belegte Bemessungsgrundlage mehrfach festgesetzt werden.")
        return base | {"extra_rules": extras}
    if type(policy) is dict and "deposit_schedule" in policy:
        base = canonical({k: v for k, v in policy.items() if k != "deposit_schedule"})
        return base | {
            "deposit_schedule": canonical_deposits(policy["deposit_schedule"])
        }
    if type(policy) is dict and policy.get("kind")=="periodic":
        return canonical_periodic(policy)
    if type(policy) is dict and policy.get("kind")=="duration":
        return canonical_duration(policy)
    if type(policy) is dict and policy.get("kind") == "individual":
        if (
            set(policy) != {"v", "kind", "authority", "terms", "allow_free"}
            or type(policy["v"]) is not int
            or policy["v"] != 1
            or type(policy["allow_free"]) is not bool
        ):
            raise ValueError("Unvollständige Einzelfallregel.")
        return dict(
            policy,
            authority=decision_text(policy["authority"], 160, "Zuständige Stelle"),
            terms=decision_text(policy["terms"], 500, "Entscheidungsvoraussetzungen"),
        )
    if type(policy) is dict and policy.get("kind") == "daily":
        if (
            set(policy) != {"v", "kind", "state", "amount_cents"}
            or type(policy["v"]) is not int
            or policy["v"] != 1
            or not (
                (
                    policy["state"] == "fixed"
                    and type(policy["amount_cents"]) is int
                    and 0 < policy["amount_cents"] <= MAX_CENTS
                )
                or (
                    policy["state"] == "free"
                    and type(policy["amount_cents"]) is int
                    and policy["amount_cents"] == 0
                )
            )
        ):
            raise ValueError("Ungültige belegte Tagesmiete.")
        return dict(policy)
    if type(policy) is dict and policy.get("kind") == "event":
        if policy.get("method")=="event_ticket_actual":
            if set(policy)!={"v","kind","method","actual"} or type(policy["v"]) is not int or policy["v"]!=1:
                raise ValueError("Ungültige Eintrittspreisregel.")
            actual=canonical_actual(policy["actual"])
            if actual["method"]!="tickets":
                raise ValueError("Ungültige Eintrittspreisregel.")
            return dict(policy,actual=actual)
        if policy.get("method") == "event_tier":
            if (
                set(policy) != {"v", "kind", "method", "rows"}
                or type(policy["v"]) is not int
                or policy["v"] != 1
            ):
                raise ValueError("Ungültige Personenstaffel.")
            return dict(policy, rows=event_tier_rows(policy["rows"]))
        if policy.get("method") == "event_choice":
            keys = {
                "v",
                "kind",
                "method",
                "unit_cents",
                "person_cents",
                "group_size",
                "flat_min",
                "flat_max",
                "person_min",
                "person_max",
            }
            if (
                set(policy) != keys
                or type(policy["v"]) is not int
                or policy["v"] != 1
                or any(
                    type(policy[k]) is not int or not 1 <= policy[k] <= MAX_CENTS
                    for k in ("unit_cents", "person_cents")
                )
                or any(
                    type(policy[k]) is not int or not 0 <= policy[k] <= 100000
                    for k in (
                        "group_size",
                        "flat_min",
                        "flat_max",
                        "person_min",
                        "person_max",
                    )
                )
                or any(
                    policy[f"{k}_max"] and policy[f"{k}_min"] > policy[f"{k}_max"]
                    for k in ("flat", "person")
                )
            ):
                raise ValueError(
                    "Bitte gültige Wahlpreise und Teilnehmergrenzen eingeben."
                )
            return dict(policy)
        if (
            set(policy) != {"v", "kind", "method", "unit_cents", "group_size"}
            or type(policy["v"]) is not int
            or policy["v"] != 1
            or policy["method"] not in EVENT_METHODS
            or type(policy["unit_cents"]) is not int
            or not 1 <= policy["unit_cents"] <= MAX_CENTS
            or type(policy["group_size"]) is not int
            or (
                not 1 <= policy["group_size"] <= 100000
                if policy["method"] == "event_group"
                else policy["group_size"] != 0
            )
        ):
            raise ValueError(
                "Bitte einen gültigen Veranstaltungspreis mit passender Bezugsgröße angeben."
            )
        return dict(policy)
    if (
        type(policy) is not dict
        or set(policy) != {"v", "kind", "rows"}
        or type(policy["v"]) is not int
        or policy["v"] != 1
        or policy["kind"] != "season"
    ):
        raise ValueError("Unbekannte Preisregelversion.")
    rows = policy["rows"]
    if type(rows) is not list or not 1 <= len(rows) <= SEASON_ROWS:
        raise ValueError("Bitte mindestens eine und höchstens sechs Saisons erfassen.")
    seen = set()
    out = []
    for row in rows:
        if type(row) is not dict or set(row) != {
            "from",
            "until",
            "state",
            "amount_cents",
            "source_locator",
        }:
            raise ValueError("Unvollständige Saisonpreisregel.")
        days = season_days(row["from"], row["until"])
        if seen & days:
            raise ValueError("Saisonzeiträume überschneiden sich.")
        seen |= days
        state, amount = row["state"], row["amount_cents"]
        if not (
            (state == "fixed" and type(amount) is int and 0 < amount <= MAX_CENTS)
            or (state == "free" and type(amount) is int and amount == 0)
            or (state == "manual" and amount is None)
        ):
            raise ValueError("Saisonpreisstatus und Betrag passen nicht zusammen.")
        out.append(dict(row, source_locator=locator(row["source_locator"])))
    return {"v": 1, "kind": "season", "rows": sorted(out, key=lambda r: r["from"])}


def load(raw):
    if not raw:
        return None
    if not isinstance(raw, str) or len(raw) > 20_000:
        raise ValueError("Ungültige Preisregel.")
    try:
        return canonical(json.loads(raw))
    except (ValueError, TypeError, KeyError):
        raise ValueError("Komplexe Preisregel erneut prüfen.") from None


def from_form(data):
    rows = []
    for i in range(1, SEASON_ROWS + 1):
        first, end, state, amount, ref = (
            data.get(f"season_{k}_{i}", "").strip()
            for k in ("from", "until", "state", "amount", "locator")
        )
        if not any((first, end, state, amount, ref)):
            continue
        if state == "fixed":
            value = cents(amount)
        elif state in ("free", "manual") and not amount:
            value = 0 if state == "free" else None
        else:
            raise ValueError("Bitte den Saisonbetrag nur bei Festbetrag angeben.")
        rows.append(
            {
                "from": first,
                "until": end,
                "state": state,
                "amount_cents": value,
                "source_locator": ref,
            }
        )
    return json.dumps(
        canonical({"v": 1, "kind": "season", "rows": rows}),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def event_from_form(data):
    state = data.get("state")
    raw = str(data.get("event_group_size") or "").strip()
    if state=="event_ticket_actual":
        percent=str(data.get("ticket_percent") or "").strip()
        count_free=data.get("ticket_free_counts")
        if raw or data.get("amount") or not re.fullmatch(r"[0-9]{1,3}",percent) or count_free not in ("yes","no"):
            raise ValueError("Eintrittspreisregel ohne Festbetrag: Prozentsatz, Mindestbetrag und Freikartenbehandlung angeben.")
        item={"v":1,"kind":"event","method":state,"actual":{"method":"tickets","percent":int(percent),
              "minimum_cents":cents(str(data.get("ticket_min") or "")),"count_free":count_free=="yes"}}
        return json.dumps(canonical(item),ensure_ascii=False,sort_keys=True,separators=(",",":"))
    if state == "event_tier":
        if raw or data.get("amount"):
            raise ValueError(
                "Bei Veranstaltungspauschalen nach Personenzahl nur die Staffelzeilen ausfüllen."
            )
        item = {
            "v": 1,
            "kind": "event",
            "method": state,
            "rows": event_tiers_from_form(data),
        }
        return json.dumps(
            canonical(item), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
    if state == "event_choice":

        def count(key):
            text = str(data.get(key) or "0").strip()
            if not re.fullmatch(r"[0-9]{1,6}", text) or int(text) > 100000:
                raise ValueError("Bitte eine gültige Personengrenze angeben.")
            return int(text)

        item = {
            "v": 1,
            "kind": "event",
            "method": state,
            "unit_cents": cents(data.get("amount") or ""),
            "person_cents": cents(data.get("choice_person_amount") or ""),
            "group_size": count("event_group_size"),
        }
        item.update(
            {
                k: count("choice_" + k)
                for k in ("flat_min", "flat_max", "person_min", "person_max")
            }
        )
        return json.dumps(
            canonical(item), ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
    if state == "event_group":
        if not re.fullmatch(r"[0-9]{1,6}", raw):
            raise ValueError("Bitte die Größe einer angefangenen Gruppe angeben.")
        size = int(raw)
    else:
        if raw:
            raise ValueError("Gruppengröße nur beim Gruppenpreis ausfüllen.")
        size = 0
    policy = canonical(
        {
            "v": 1,
            "kind": "event",
            "method": state,
            "unit_cents": cents(data.get("amount") or ""),
            "group_size": size,
        }
    )
    return json.dumps(policy, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def event_component(policy, persons, price_choice="",participants=None):
    number = int(persons or 0)
    priced=participants["counted"] if participants else number
    rates=participants["category_rates_cents"] if participants else 0
    minimum=policy.get("event_minimum") or {}
    free=bool(participants and participants["all_exempt"] and (participants["policy"]["all_exempt_free"] or (minimum.get("apply_zero") and minimum.get("variant") in ("all",price_choice))))
    method = policy["method"]
    if method=="event_ticket_actual":
        if price_choice or not 1<=number<=100000:
            raise ResourceInputError("Bitte die erwartete Personenzahl für die Belegung angeben; keine Preiswahl.")
        return {"method":method,"qty":1,"unit":"Veranstaltung","unit_cents":0,"cents":0,
                "persons":number,"actual":policy["actual"],"deferred_rent":True}
    if method == "event_tier":
        if price_choice:
            raise ResourceInputError("Für diese Staffel ist kein Wahlpreis vorgesehen.")
        if not 1 <= priced <= 100000:
            if free and priced==0:return {"method":method,"qty":1,"unit":"Veranstaltung","unit_cents":0,"cents":0,"persons":number,"participants":participants}
            raise ResourceInputError("Bitte die gebührenpflichtige Personenzahl für die Staffel angeben.")
        row = next(
            (r for r in policy["rows"] if not r["upto"] or priced <= r["upto"]), None
        )
        if row is None:
            raise ResourceInputError("Keine belegte Preisstufe für diese Personenzahl.")
        return {
            "method": method,
            "qty": 1,
            "unit": "Veranstaltung",
            "unit_cents": row["cents"],
            "cents": row["cents"],
            "persons": number,
            "selected_tier": row,
        } | ({"participants":participants} if participants else {})
    unit_cents = policy["unit_cents"]
    if method == "event_choice":
        if price_choice not in ("flat", "person"):
            raise ResourceInputError(
                "Bitte Pauschale oder Personen-/Gruppenpreis ausdrücklich wählen."
            )
        low, high = policy[f"{price_choice}_min"], policy[f"{price_choice}_max"]
        if (low or high) and not 1 <= number <= 100000:
            raise ResourceInputError(
                "Bitte die Personenzahl für die ausgewählte Preisvariante angeben."
            )
        if low and number < low or high and number > high:
            raise ResourceInputError(
                "Die Personengrenze der gewählten Preisvariante wird nicht eingehalten."
            )
        if price_choice == "flat":
            method = "event_fixed"
        else:
            method = "event_group" if policy["group_size"] else "event_person"
            unit_cents = policy["person_cents"]
    elif price_choice:
        raise ResourceInputError("Für diesen Tarif ist kein Wahlpreis vorgesehen.")
    if method == "event_fixed":
        qty = 1
        unit = "Veranstaltung"
    else:
        if not 1 <= priced <= 100000 and not (priced==0 and (free or rates>0)):
            raise ResourceInputError("Bitte die gebührenpflichtige Personenzahl für den Veranstaltungspreis angeben.")
        if method == "event_person":
            qty = priced
            unit = "Person"
        else:
            qty = (priced + policy["group_size"] - 1) // policy["group_size"]
            unit = f"angefangene Gruppe à {policy['group_size']}"
    amount = qty * unit_cents + (rates if method=="event_person" else 0)
    if not 0 <= amount <= MAX_CENTS or amount==0 and not free:
        raise ResourceInputError(
            "Der Veranstaltungspreis überschreitet den darstellbaren Betrag."
        )
    result = {
        "method": method,
        "qty": qty,
        "unit": unit,
        "unit_cents": unit_cents,
        "cents": amount,
        "persons": number,
    }
    if price_choice:
        result["price_choice"] = price_choice
    if participants:result["participants"]=participants
    return result


def form_values(raw):
    try:
        policy = load(raw)
    except ValueError:
        return {"policy_revision": digest(raw)}
    if policy is None:
        return {"policy_revision": digest(raw)}
    deposit_values = payment_terms.form_values(policy.get("payment_terms"))|priority_rules.form_values(policy.get("priority_review"))
    if policy.get("day_window"):
        w=policy["day_window"]
        deposit_values.update(day_window_start=w["start"],day_window_end=w["end"],day_window_end_mode="next" if w["next_day"] else "same",day_window_locator=w["source_locator"])
    if policy.get("event_minimum"):
        m=policy["event_minimum"];a=m["amount_cents"]
        deposit_values.update(event_minimum_amount=f"{a//100},{a%100:02d}",event_minimum_variant=m["variant"],
             event_minimum_locator=m["source_locator"],event_minimum_zero="yes" if m["apply_zero"] else "no")
    if policy.get("participants"):
        p=policy["participants"]
        if p["categories"]:deposit_values["person_all_exempt_free"]="yes" if p["all_exempt_free"] else "no"
        for i,row in enumerate(p["categories"],1):
            amount=row["amount_cents"]
            deposit_values.update({f"participant_rule_{k}_{i}":v for k,v in (
              ("key",row["key"]),("label",row["label"]),("mode",row["mode"]),("amount",f"{amount//100},{amount%100:02d}" if amount is not None else ""),("locator",row["source_locator"]))})
        for i,row in enumerate(p["bounds"],1):
            deposit_values.update({f"person_bound_{k}_{i}":v for k,v in (
              ("variant",row["variant"]),("basis",row["basis"]),("min",str(row["min"]) if row["min"] is not None else ""),
              ("max",str(row["max"]) if row["max"] is not None else ""),("locator",row["source_locator"]))})
        sup=p["supervision"]
        if sup:deposit_values.update(supervised_category=sup["supervised"],supervisor_category=sup["supervisor"],
           supervision_ratio=str(sup["max_per_supervisor"]),supervision_locator=sup["source_locator"])
    if policy.get("annual_quota"):
        q=policy["annual_quota"]
        deposit_values.update(quota_key=q["key"],quota_allowance=str(q["allowance"]),quota_locator=q["source_locator"])
    if policy.get("notice"):
        deposit_values.update(notice_days=str(policy["notice"]["calendar_days"]),notice_locator=policy["notice"]["source_locator"])
    cancellation=policy.get("cancellation")
    if cancellation:
        for i,row in enumerate(cancellation.get("corrections",[]),1):
            deposit_values.update({f"cancel_correction_{k}_{i}":v for k,v in (
                ("kind",row["kind"]),("locator",row["source_locator"]),("authority",row["authority"]),("terms",row["terms"]))})
        deposit_values.update(cancel_self="yes" if cancellation["self_cancel"] else "no",
                              cancel_extras=cancellation["additional_terms"],cancel_due_days=str(cancellation["due_days"]) if cancellation["due_days"] is not None else "",
                              cancel_due_locator=cancellation["due_locator"])
        for i,row in enumerate(cancellation["rows"],1):
            value=row["value"]
            shown=f"{value//100},{value%100:02d}" if row["method"]=="fixed" else str(value) if row["method"]=="percent" else ""
            deposit_values.update({f"cancel_until_{i}":str(row["until"]) if row["until"] is not None else "",
                                   f"cancel_method_{i}":row["method"],f"cancel_value_{i}":shown,
                                   f"cancel_basis_{i}":row["basis"],f"cancel_locator_{i}":row["source_locator"]})
    for i, row in enumerate(policy.get("extra_rules", []), 1):
        amount = row["unit_cents"]
        deposit_values.update(
            {
                f"rule_extra_{key}_{i}": value
                for key, value in (
                    ("id", str(row["extra_id"])),
                    ("mode", row["mode"]),
                    (
                        "amount",
                        f"{amount // 100},{amount % 100:02d}"
                        if amount is not None
                        else "",
                    ),
                    ("locator", row["source_locator"]),
                    ("actual",row.get("actual",{}).get("method","")),
                    ("rate", "" if row.get("actual",{}).get("rate_cents") is None else f'{row["actual"]["rate_cents"]//100},{row["actual"]["rate_cents"]%100:02d}'),
                    ("unit",row.get("actual",{}).get("unit","")),
                    ("daily","1" if row.get("daily_person") else ""),
                    ("ticket_percent",str(row["actual"]["percent"]) if row.get("actual",{}).get("method")=="tickets" else ""),
                    ("ticket_min",f'{row["actual"]["minimum_cents"]//100},{row["actual"]["minimum_cents"]%100:02d}' if row.get("actual",{}).get("method")=="tickets" else ""),
                    ("ticket_free_counts",("yes" if row["actual"]["count_free"] else "no") if row.get("actual",{}).get("method")=="tickets" else ""),
                    ("tail_from",str(row["tier_tail"]["from"]) if row.get("tier_tail") else ""),
                    ("tail_until",str(row["tier_tail"]["until"]) if row.get("tier_tail") else ""),
                    ("tail_amount",f'{row["tier_tail"]["amount_cents"]//100},{row["tier_tail"]["amount_cents"]%100:02d}' if row.get("tier_tail") else ""),
                    ("tail_size",str(row["tier_tail"]["group_size"]) if row.get("tier_tail") else ""),
                    ("tail_increment",f'{row["tier_tail"]["increment_cents"]//100},{row["tier_tail"]["increment_cents"]%100:02d}' if row.get("tier_tail") else ""),
                )
            }
        )
    for i, row in enumerate(policy.get("deposit_schedule", []), 1):
        amount = row["value"]
        displayed = (
            f"{amount // 100},{amount % 100:02d}"
            if row["kind"] == "fixed"
            else str(amount)
            if row["kind"] == "percent"
            else ""
        )
        deposit_values.update(
            {
                f"deposit_{k}_{i}": v
                for k, v in (
                    ("from", row["from"]),
                    ("until", row["until"]),
                    ("kind", row["kind"]),
                    ("value", displayed),
                    ("locator", row["source_locator"]),
                    ("authority", row.get("order_authority","")),
                )
            }
        )
    if policy["kind"]=="duration":
        values=deposit_values|{"policy_revision":digest(raw),"state":"duration","amount":"","duration_mode":policy["mode"]}
        for i,row in enumerate(policy["rows"],1):
            amount=row["cents"]
            values.update({f"duration_upto_{i}":str(row["upto_minutes"]) if row["upto_minutes"] is not None else "",
                           f"duration_method_{i}":row["method"],f"duration_amount_{i}":f"{amount//100},{amount%100:02d}" if row["method"] not in ("manual","free") else "",
                           f"duration_locator_{i}":row["source_locator"]})
        return values
    if policy["kind"] == "periodic":
        amount=policy["amount_cents"];credit=policy["credit_cents"]
        return deposit_values|{"policy_revision":digest(raw),"state":"periodic","amount":"",
             "periodic_unit":policy["unit"],"periodic_amount":f"{amount//100},{amount%100:02d}",
             "periodic_locator":policy["source_locator"],"periodic_credit":f"{credit//100},{credit%100:02d}" if credit is not None else "",
             "periodic_credit_locator":policy["credit_locator"],"periodic_due_basis":policy["due_basis"],
             "periodic_due_days":str(policy["due_days"]) if policy["due_days"] is not None else "",
             "periodic_due_locator":policy["due_locator"],
             "periodic_report_days":str(policy["report_days"]) if "report_days" in policy else "",
             "periodic_report_locator":policy.get("report_locator","")}
    if policy["kind"] == "individual":
        return deposit_values | {
            "policy_revision": digest(raw),
            "state": "individual",
            "amount": "",
            "individual_authority": policy["authority"],
            "individual_terms": policy["terms"],
            "individual_allow_free": "1" if policy["allow_free"] else "",
        }
    if policy["kind"] == "daily":
        amount = policy["amount_cents"]
        return deposit_values | {
            "policy_revision": digest(raw),
            "state": policy["state"],
            "amount": f"{amount // 100},{amount % 100:02d}"
            if policy["state"] == "fixed"
            else "",
        }
    if policy["kind"] == "event":
        if policy["method"]=="event_ticket_actual":
            actual=policy["actual"]
            minimum=actual["minimum_cents"]
            return deposit_values|{"policy_revision":digest(raw),"state":"event_ticket_actual","amount":"",
                "ticket_percent":str(actual["percent"]),"ticket_min":f"{minimum//100},{minimum%100:02d}",
                "ticket_free_counts":"yes" if actual["count_free"] else "no"}
        if policy["method"] == "event_tier":
            values = deposit_values | {
                "policy_revision": digest(raw),
                "state": "event_tier",
                "amount": "",
            }
            for i, row in enumerate(policy["rows"], 1):
                amount = row["cents"]
                values.update(
                    {
                        f"event_tier_{k}_{i}": v
                        for k, v in (
                            ("upto", str(row["upto"])),
                            ("amount", f"{amount // 100},{amount % 100:02d}"),
                            ("locator", row["source_locator"]),
                        )
                    }
                )
            return values
        amount = policy["unit_cents"]
        values = {
            "policy_revision": digest(raw),
            "state": policy["method"],
            "amount": f"{amount // 100},{amount % 100:02d}",
            "event_group_size": str(policy["group_size"])
            if policy["group_size"]
            else "",
        }
        if policy["method"] == "event_choice":
            amount = policy["person_cents"]
            values["choice_person_amount"] = f"{amount // 100},{amount % 100:02d}"
            values.update(
                {
                    "choice_" + k: str(policy[k]) if policy[k] else ""
                    for k in ("flat_min", "flat_max", "person_min", "person_max")
                }
            )
        return deposit_values | values
    values = deposit_values | {
        "policy_revision": digest(raw),
        "state": "season",
        "amount": "",
    }
    for i, row in enumerate(policy["rows"], 1):
        amount = row["amount_cents"]
        values.update(
            {
                f"season_{k}_{i}": v
                for k, v in (
                    ("from", row["from"]),
                    ("until", row["until"]),
                    ("state", row["state"]),
                    (
                        "amount",
                        f"{amount // 100},{amount % 100:02d}"
                        if row["state"] == "fixed"
                        else "",
                    ),
                    ("locator", row["source_locator"]),
                )
            }
        )
    return values


def on_date(policy, day):
    n = date(2000, day.month, day.day).timetuple().tm_yday
    return next(
        (row for row in policy["rows"] if n in season_days(row["from"], row["until"])),
        None,
    )
