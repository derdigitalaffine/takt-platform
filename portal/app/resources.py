"""Ressourcenbuchung: Bürgerhäuser, Räume, Grillplätze, Spülmobile …

Gebucht wird tageweise (auch mehrere Tage), in festen Zeitblöcken oder stundenweise – je Ressource einstellbar.
Teilräume lassen sich einzeln buchen; die ganze Ressource belegt alle Teilräume. Preise je Ressource bzw.
Teilraum, mit eigenen Preisen für Wochenende und Feiertage (siehe holidays.py), Tarifgruppen in Prozent,
Zusatzleistungen (pauschal, je Tag/Stunde/Stück, mit Bestand, auch Pflicht) und Kaution. Ablauf: Buchende
bestätigen ihre E-Mail-Adresse (Double-Opt-in), dann ist die Buchung je nach Ressource sofort fest oder wartet
auf die Freigabe der Verwaltung; bezahlt wird danach mit Frist (sonst verfällt die Reservierung).
"""

from .resource_input_errors import ResourceInputError, public_message
import io
import json
import math
import re
import secrets
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import func, or_, select

from . import holidays, links, mailtpl, notify, payments as pay, shares as sh
from .config import settings
from .db import (
    LOCAL_TZ, Group, GroupMember, Resource, ResourceBooking, ResourceClosure, ResourceExtra, SessionLocal, User,
    get_settings, to_local, utcnow,
)

MODES = {"day": ("Ganze Tage", "fa-calendar-day"), "block": ("Zeitblöcke", "fa-clock"), "hour": ("Stundenweise", "fa-hourglass-half")}
PRICE_DRAFT = "price_draft"
PRICE_DISCARDED = "price_discarded"
PRICE_DRAFT_STATES = (PRICE_DRAFT, PRICE_DISCARDED)
INDIVIDUAL_UNVERIFIED = "price_unverified"
INDIVIDUAL_INQUIRY = "price_inquiry"
INDIVIDUAL_OFFERED = "price_offered"
INDIVIDUAL_WITHDRAWN = "price_withdrawn"
INDIVIDUAL_STATES = (INDIVIDUAL_UNVERIFIED, INDIVIDUAL_INQUIRY, INDIVIDUAL_OFFERED, INDIVIDUAL_WITHDRAWN)
NO_SETTLEMENT_STATES = PRICE_DRAFT_STATES + INDIVIDUAL_STATES
STATUSES = {
    INDIVIDUAL_UNVERIFIED: ("Preisangebot · E-Mail unbestätigt", "secondary", "fa-envelope"),
    INDIVIDUAL_INQUIRY: ("Preisangebot angefragt", "warning", "fa-file-lines"),
    INDIVIDUAL_OFFERED: ("Preisangebot vorgelegt", "info", "fa-file-invoice"),
    INDIVIDUAL_WITHDRAWN: ("Preisanfrage geschlossen", "secondary", "fa-box-archive"),
    PRICE_DRAFT: ("Interner Preisentwurf", "secondary", "fa-file-lines"),
    PRICE_DISCARDED: ("Preisentwurf verworfen", "secondary", "fa-box-archive"),
    "unconfirmed": ("E-Mail unbestätigt", "secondary", "fa-envelope"),
    "requested": ("Anfrage", "warning", "fa-hourglass-half"),
    "confirmed": ("bestätigt", "success", "fa-circle-check"),
    "rejected": ("abgelehnt", "danger", "fa-circle-xmark"),
    "cancelled": ("storniert", "dark", "fa-ban"),
    "expired": ("verfallen", "secondary", "fa-clock-rotate-left"),
}
ACTIVE = ("unconfirmed", "requested", "confirmed")
EXTRA_PER = {"once": "pauschal", "day": "je Tag", "hour": "je Stunde", "hour_up": "je angefangene Stunde", "piece": "je Stück", "person": "je Person",
             "persons": "je angefangene N Personen", "tier": "Staffel nach Personenzahl"}
PERSON_PER = ("person", "persons", "tier")
CANCEL_RULES = {"": "wie Storno-Regel", "refund": "bei Absage immer erstattet", "keep": "bleibt bei Absage fällig",
                "only": "nur bei Absage (z. B. Nachvermietung)"}
UNCONFIRMED_HOURS = 24
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


# --- Grundlagen -------------------------------------------------------------------------------

def _json(text, default):
    try:
        data = json.loads(text or "")
    except (TypeError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default


def blocks(res: Resource) -> list[dict]:
    return [b for b in _json(res.blocks_json, []) if isinstance(b, dict) and TIME_RE.match(str(b.get("start", "")))
            and TIME_RE.match(str(b.get("end", "")))]


def hours(res: Resource) -> dict:
    return _json(res.hours_json, {})


def modes(res: Resource) -> list[str]:
    return [m for m in (res.units or "").split(",") if m in MODES] or ["day"]


def fields(res: Resource) -> list[dict]:
    return _json(res.fields_json, [])


def unit_ids(b: ResourceBooking) -> set[int] | None:
    """None = ganze Ressource."""
    ids = {int(x) for x in (b.unit_ids or "").split(",") if x.isdigit()}
    return ids or None


def unit_label(res: Resource, ids: set[int] | None) -> str:
    if not res.parts or ids is None:
        return "gesamte Ressource" if res.parts else ""
    return ", ".join(u.name for u in res.parts if u.id in ids)


def extras_of(b: ResourceBooking) -> list[dict]:
    return _json(b.extras_json, [])


def valid_rule_club_billing(b):
    if b.club_id is None:
        return not b.billing and "club_billing" not in _json(b.rule_inputs_json,{})
    try:
        from . import resource_price_rules as rules
        inputs=json.loads(b.rule_inputs_json)
        proof=inputs["club_billing"]
        return (inputs["club_billing_digest"]==rules.deferred_digest(proof)
                and proof["club_id"]==b.club_id and proof["billing"]==b.billing)
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def lines_of(b: ResourceBooking) -> list[dict]:
    return _json(b.lines_json, [])


def deferred_extras_of(b: ResourceBooking) -> list[dict]:
    value=_json(b.deferred_extra_json,[])
    return value if isinstance(value,list) else []


def open_actual_extras(b):
    from . import resource_actual_costs
    return resource_actual_costs.open_extras(b)


def deferred_extra_text(row):
    actual=row["actual"]
    if actual["method"]=="tickets":
        basis=f'{actual["percent"]} % des tatsächlichen Eintrittspreises, mindestens {pay.money(actual["minimum_cents"])} je Person; Freikarten ' + ("zählen" if actual["count_free"] else "sind ausgenommen")
    else:
        basis=(f'{pay.money(actual["rate_cents"])} je {actual["unit"]} nach tatsächlichem Verbrauch'
               if actual["method"]=="meter" else "nach nachgewiesenen tatsächlichen Kosten")
    return f'{row["name"]}: {basis} · {row["source_locator"]}'


def has_deferred_rent(b):
    return any(row.get("extra_id")==0 for row in deferred_extras_of(b))


def cancel_items_of(b: ResourceBooking) -> list[dict]:
    return _json(b.cancel_json, [])


# --- Preisbestandteile nach Personenzahl -------------------------------------------------------

TIER_RE = re.compile(r"(?:bis\s*)?(\d+|darüber|darueber|\*)\s*(?:personen|pers\.?|p\.?)?\s*[:=]\s*(\d[\d.]*(?:,\d{1,2})?)", re.I)


def tiers(ex: ResourceExtra) -> list[dict]:
    """Staffel sortiert, „darüber“ (upto 0) zuletzt."""
    rows = [t for t in _json(ex.tiers_json, []) if isinstance(t, dict) and isinstance(t.get("cents"), int)]
    return sorted(rows, key=lambda t: (t.get("upto") or 10**9))


def parse_tiers(text: str) -> list[dict]:
    """„bis 50: 20; bis 100: 35,50; darüber: 50“ → [{"upto": 50, "cents": 2000}, …]. Getrennt durch ; oder Zeilen."""
    out = []
    for part in re.split(r"[;\n]+", str(text or "")):
        m = TIER_RE.search(part.strip())
        if not m:
            continue
        upto = 0 if not m.group(1).isdigit() else int(m.group(1))
        out.append({"upto": upto, "cents": parse_cents(m.group(2))})
    seen, rows = set(), []
    for t in sorted(out, key=lambda t: (t["upto"] or 10**9)):
        if t["upto"] not in seen:
            seen.add(t["upto"])
            rows.append(t)
    return rows[:20]


def tiers_text(rows: list[dict]) -> str:
    return "; ".join((f"bis {t['upto']}" if t["upto"] else "darüber") + ": " + pay.money(t["cents"]).replace(" €", "")
                     for t in rows)


def needs_persons(res: Resource) -> bool:
    return any(x.active and x.per in PERSON_PER for x in res.extras)


def strict_tiers_input(raw):
    """Reject ambiguous, malformed or duplicate entered bands; no silent zero."""
    parts=[part.strip() for part in re.split(r"[;\n]+",str(raw or "")) if part.strip()]
    if not 1<=len(parts)<=20:
        raise ValueError("Bitte eine bis 20 vollständige Preisstufen eingeben.")
    rows=[]
    for part in parts:
        match=TIER_RE.fullmatch(part)
        if not match:
            raise ValueError("Bitte jede Preisstufe vollständig angeben, z. B. „bis 50: 20,00“.")
        bound=int(match[1]) if match[1].isdigit() else 0
        value=pay.parse_amount(match[2])
        if (match[1].isdigit() and not 1<=bound<=100000 or value is None
                or any(row["upto"]==bound for row in rows)):
            raise ValueError("Ungültige oder doppelte Preisstufe.")
        rows.append({"upto":bound,"cents":value})
    return sorted(rows,key=lambda x:x["upto"] or 10**9)


def validate_tier_tail(ex,tail):
    from . import resource_rule_policies
    t=resource_rule_policies.canonical_tier_tail(tail)
    try:rows=json.loads(ex.tiers_json or "[]")
    except (ValueError,TypeError):rows=None
    if (ex.per!="tier" or type(rows) is not list or not rows or len(rows)>20 or any(
            type(r) is not dict or set(r)!={"upto","cents"} or type(r["upto"]) is not int
            or not 1<=r["upto"]<t["from"] or type(r["cents"]) is not int or r["cents"]<0 for r in rows)
            or len({r["upto"] for r in rows})!=len(rows)):
        raise ResourceInputError("Fortlaufende Staffel benötigt eine eindeutige endliche Grundstaffel ohne Überschneidung oder Auffangpreis.")
    return t


def strict_rule_extra(ex: ResourceExtra, persons: int, qty: int, *, tier_tail=None) -> None:
    """A sourced rent quote must not silently extrapolate or repair an add-on."""
    if (ex.per not in EXTRA_PER or type(ex.price_cents) is not int or ex.price_cents < 0
            or type(ex.max_qty) is not int or ex.max_qty < 1 or not 1<=qty<=ex.max_qty
            or any(type(value) is not int or value<0 for value in (ex.min_cents,ex.max_cents))
            or ex.max_cents and ex.min_cents>ex.max_cents):
        raise ResourceInputError(f"Zusatzleistung „{ex.name}“: Preis oder Menge erneut prüfen.")
    if ex.stock is not None and (type(ex.stock) is not int or ex.stock<0):
        raise ResourceInputError(f"Zusatzleistung „{ex.name}“: Bestand erneut prüfen.")
    if ex.per in PERSON_PER and persons<=0:
        raise ResourceInputError(f"Zusatzleistung „{ex.name}“: Personenzahl erforderlich.")
    if ex.per=="persons" and (type(ex.per_n) is not int or not 1<=ex.per_n<=100000):
        raise ResourceInputError(f"Zusatzleistung „{ex.name}“: Gruppengröße erneut prüfen.")
    if ex.per in ("once",)+PERSON_PER and qty!=1:
        raise ResourceInputError(f"Zusatzleistung „{ex.name}“: nur einmal auswählbar.")
    if tier_tail is not None:
        validate_tier_tail(ex,tier_tail)
    if ex.per=="tier":
        try:
            rows=json.loads(ex.tiers_json or "[]")
        except (ValueError,TypeError):
            rows=None
        if (type(rows) is not list or not rows or len(rows)>20 or any(
                type(r) is not dict or set(r)!={"upto","cents"} or type(r["upto"]) is not int
                or not 0<=r["upto"]<=100000 or type(r["cents"]) is not int or r["cents"]<0 for r in rows)):
            raise ResourceInputError(f"Zusatzleistung „{ex.name}“: Staffel erneut prüfen.")
        limits={r["upto"] for r in rows}
        if len(limits)!=len(rows) or not (any(bound==0 or persons<=bound for bound in limits)
                or tier_tail is not None and persons>=tier_tail["from"]):
            raise ResourceInputError(f"Zusatzleistung „{ex.name}“: keine eindeutige Staffel für diese Personenzahl.")


def extra_amount(ex: ResourceExtra, qty: int, persons: int, days_n: int, hours_n: float, *, unit_cents=None,daily_person=False,tier_tail=None) -> tuple[int, str]:
    """Betrag eines Preisbestandteils und ein Zusatz für die Bezeichnung (z. B. „× 3 (je angefangene 25 Personen)“)."""
    price=ex.price_cents if unit_cents is None else unit_cents
    if ex.per == "person":
        cents, note = price * persons, f" × {persons} Personen"
    elif ex.per == "persons":
        n = max(1, ex.per_n or 1)
        groups = -(-persons // n) if persons else 0
        cents, note = price * groups, f" × {groups} (je angefangene {n} Personen)"
    elif ex.per == "tier" and tier_tail is not None and persons>=tier_tail["from"]:
        t=validate_tier_tail(ex,tier_tail)
        group_count=max(0,(persons-t["until"]+t["group_size"]-1)//t["group_size"])
        cents=t["amount_cents"]+group_count*t["increment_cents"]
        note=f" ({t['from']}–{t['until']} Personen: {pay.money(t['amount_cents'])}; + {group_count} × {pay.money(t['increment_cents'])} je weitere angefangene {t['group_size']} Personen)"
    elif ex.per == "tier":
        rows = tiers(ex)
        hit = next((t for t in rows if t["upto"] and persons <= t["upto"]), None) or \
            next((t for t in rows if not t["upto"]), None) or (rows[-1] if rows else None)
        cents = hit["cents"] if hit else 0
        top = max((t["upto"] for t in rows), default=0)
        note = "" if not persons or not hit else (f" (bis {hit['upto']} Personen)" if hit["upto"]
                                                  else f" (mehr als {top} Personen)" if top else "")
    else:
        factor = {"once": 1, "piece": qty, "day": qty * days_n, "hour": qty * hours_n, "hour_up": qty * math.ceil(hours_n)}[ex.per]
        cents = round(price * factor)
        note = {"once": "", "piece": "", "day": f" × {days_n} Tag(e)", "hour": f" × {round(hours_n, 2)} Std.", "hour_up": f" × {math.ceil(hours_n)} angefangene Std."}[ex.per]
    if daily_person:
        if ex.per not in PERSON_PER or days_n<1 or ex.min_cents or ex.max_cents or ex.cancel_rule=="only":
            raise ResourceInputError("Zusatzleistung je Nutzungstag nicht eindeutig belegt.")
        cents *= days_n
        note += f" × {days_n} Nutzungstag(e)"
    if ex.min_cents and cents < ex.min_cents:
        cents, note = ex.min_cents, note + " (Mindestbetrag)"
    if ex.max_cents and cents > ex.max_cents:
        cents, note = ex.max_cents, note + " (Höchstbetrag)"
    return round(cents), note


def extra_price_text(ex: ResourceExtra) -> str:
    """Preisangabe für Buchungsformular und Preisübersicht."""
    if ex.per == "tier":
        text = "Staffel: " + "; ".join((f"bis {t['upto']} Pers. " if t["upto"] else "darüber ") + pay.money(t["cents"])
                                       for t in tiers(ex))
    elif ex.per == "persons":
        text = f"{pay.money(ex.price_cents)} je angefangene {max(1, ex.per_n or 1)} Personen"
    else:
        text = f"{pay.money(ex.price_cents)} {EXTRA_PER.get(ex.per, '')}".strip()
    if ex.min_cents:
        text += f", mind. {pay.money(ex.min_cents)}"
    if ex.max_cents:
        text += f", höchstens {pay.money(ex.max_cents)}"
    return text


def extra_cancel_text(ex: ResourceExtra) -> str:
    days = ex.cancel_days or 0
    when = f"bei Absage weniger als {days} Tage vor Beginn" if days else "bei Absage"
    if ex.cancel_rule == "keep":
        return f"bleibt {when} fällig"
    if ex.cancel_rule == "only":
        return f"wird nur {when} berechnet"
    if ex.cancel_rule == "refund":
        return "wird bei Absage erstattet"
    return ""


# --- Verknüpfte Rechtstexte (Benutzungsordnung, Gebührenordnung, Satzung) ---------------------

LEGAL_ROLES = {"terms": "Benutzungsordnung", "fees": "Gebühren-/Entgeltordnung", "statute": "Satzung",
               "other": "Rechtsgrundlage"}


def clean_legal(db, law_ids: list, paras: list, roles: list, accepts: list) -> list[dict]:
    """Auswahl im Editor → gespeicherte Liste. accepts: Positionen (0, 1, …) der Texte, die beim Buchen
    bestätigt werden müssen."""
    from . import laws
    rows = []
    for i, (law_id, para, role) in enumerate(zip(law_ids, paras, roles)):
        ref = laws.clean_form_refs(db, [law_id], [para])
        if not ref:
            continue
        ref[0]["role"] = role if role in LEGAL_ROLES else "other"
        ref[0]["accept"] = str(i) in accepts
        if not any(r["law_id"] == ref[0]["law_id"] and r["anchor"] == ref[0]["anchor"] for r in rows):
            rows.append(ref[0])
    return rows[:10]


def legal_raw(res: Resource) -> list[dict]:
    return [r for r in _json(res.legal_json, []) if isinstance(r, dict) and isinstance(r.get("law_id"), int)]


def legal_refs(db, res: Resource, base: str = "/recht") -> list[dict]:
    """Verknüpfte Rechtstexte zum Anzeigen – immer die aktuelle Fassung, nur veröffentlichte und nur mit
    eingeschaltetem Modul Rechtstexte: [{label, title, url, role, role_label, accept}]."""
    from .main import enabled_modules
    raw = legal_raw(res)
    if not raw or "laws" not in enabled_modules():
        return []
    from .db import LawText
    out = []
    for r in raw:
        law = db.get(LawText, r["law_id"])
        if law is None or not law.published or law.internal:
            continue
        anchors = {sec.anchor for sec in law.sections}
        url = f"{base}/{law.slug}" + (f"/{r['anchor']}" if r.get("anchor") in anchors else "")
        role = r.get("role") if r.get("role") in LEGAL_ROLES else "other"
        out.append({"label": (f"{r['para']} " if r.get("para") else "") + (law.short_title or law.title), "title": law.title,
                    "para": r.get("para") or "",
                    "url": url, "role": role, "role_label": LEGAL_ROLES[role], "accept": bool(r.get("accept"))})
    return out


def answers_of(b: ResourceBooking) -> dict:
    return _json(b.answers_json, {})


def handover(b: ResourceBooking) -> dict:
    return _json(b.handover_json, {})


def _utc(local: datetime) -> datetime:
    return local.replace(tzinfo=LOCAL_TZ).astimezone(timezone.utc).replace(tzinfo=None)


def _hm(text: str) -> time:
    h, m = text.split(":")
    return time(int(h), int(m))


def slug(text: str) -> str:
    s = text.lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:60] or "ressource"


RESERVED = {"b", "cal", "w", "login", "logout", "mein", "verein", "merkliste"}


def unique_slug(db, text: str, own_id: int | None = None) -> str:
    base, n = slug(text), 1
    if base in RESERVED:
        base += "-1"
    candidate = base
    while True:
        other = db.scalar(select(Resource.id).where(Resource.slug == candidate))
        if other is None or other == own_id:
            return candidate
        n += 1
        candidate = f"{base}-{n}"


def is_all_day(b: ResourceBooking) -> bool:
    return b.mode=="day" and to_local(b.starts_at).time()==time() and to_local(b.ends_at).time()==time()


def when_text(b: ResourceBooking) -> str:
    s, e = to_local(b.starts_at), to_local(b.ends_at)
    if is_all_day(b):
        last = (e - timedelta(seconds=1)).date()
        return s.strftime("%d.%m.%Y") if last == s.date() else f"{s:%d.%m.%Y} bis {last:%d.%m.%Y}"
    return f"{s:%d.%m.%Y}, {s:%H:%M}–{e:%H:%M} Uhr" if s.date()==e.date() else f"{s:%d.%m.%Y}, {s:%H:%M} bis {e:%d.%m.%Y}, {e:%H:%M} Uhr"


# --- Rechte ----------------------------------------------------------------------------------

def level(db, user: User | None, res: Resource) -> int:
    """0 = kein Zugriff, 1 Belegung, 2 mit Kontaktdaten, 3 verwalten, 4 Besitzer:in/Admin."""
    if user is None or res is None:
        return 0
    lvl = sh.access_level(db, "resource", res, user)
    if lvl < 3:
        from . import absence
        ids = absence.acting_ids(db, user)   # während einer Vertretung auch Zuständigkeiten der vertretenen Person
        if res.manager_user_id in ids or (res.manager_group_id and db.scalar(
                select(GroupMember.user_id).where(GroupMember.group_id == res.manager_group_id,
                                                  GroupMember.user_id.in_(ids)).limit(1))):
            lvl = 3
    return lvl


def visible(db, user: User) -> list[tuple[Resource, int]]:
    out = []
    for res in db.scalars(select(Resource).order_by(Resource.position, Resource.name)):
        lvl = level(db, user, res)
        if lvl:
            out.append((res, lvl))
    return out


def staff_addresses(db, res: Resource) -> list[str]:
    out = []
    if res.manager_user and res.manager_user.active:
        out.append(res.manager_user.email)
    if res.manager_group:
        out += [u.email for u in res.manager_group.members if u.active]
    if res.mailbox:
        out.append(res.mailbox)
    if not out and res.owner and res.owner.active:
        out.append(res.owner.email)
    return list(dict.fromkeys(a.lower() for a in out if a))


# --- Zeitraum, Belegung, Preise ----------------------------------------------------------------

def _date(value: str) -> date | None:
    try:
        return date.fromisoformat(str(value or "")[:10])
    except ValueError:
        return None


def span(res: Resource, data, *, checked_day_window=None) -> dict:
    """Zeitraum aus den Eingaben. Gibt {mode, start, end (UTC), days, blocks, minutes, errors} zurück."""
    mode = str(data.get("mode") or modes(res)[0])
    out = {"mode": mode, "start": None, "end": None, "days": [], "blocks": [], "minutes": 0, "errors": []}
    if mode not in modes(res):
        out["errors"].append("Diese Buchungsart ist hier nicht möglich.")
        return out
    open_hours = hours(res)
    if mode == "day":
        d1 = _date(data.get("date_from") or data.get("date"))
        d2 = _date(data.get("date_to")) or d1
        if not d1:
            out["errors"].append("Bitte den Tag bzw. den ersten Tag wählen.")
            return out
        if d2 < d1:
            d1, d2 = d2, d1
        n = (d2 - d1).days + 1
        if n > max(1, res.max_days):
            out["errors"].append(f"Höchstens {max(1, res.max_days)} Tag(e) am Stück.")
        out["days"] = [d1 + timedelta(days=i) for i in range(n)]
        out["start"], out["end"] = _utc(datetime.combine(d1, time())), _utc(datetime.combine(d2 + timedelta(days=1), time()))
        out["minutes"] = n * 24 * 60
        if checked_day_window is not None:
            from . import resource_rule_policies
            try:
                window=resource_rule_policies.canonical_day_window(checked_day_window)
                start_local=datetime.combine(d1,_hm(window["start"]))
                end_local=datetime.combine(d2+timedelta(days=1 if window["next_day"] else 0),_hm(window["end"]))
                if any(t.replace(tzinfo=LOCAL_TZ,fold=0).utcoffset()!=t.replace(tzinfo=LOCAL_TZ,fold=1).utcoffset()
                       for t in (start_local,end_local)):
                    raise ResourceInputError("Das belegte Nutzungszeitfenster ist wegen der Zeitumstellung nicht eindeutig.")
                out["start"],out["end"]=_utc(start_local),_utc(end_local)
                out["minutes"]=int((out["end"]-out["start"]).total_seconds()//60)
                if out["minutes"]<=0:raise ResourceInputError("Das Tageszeitfenster muss eine positive Dauer haben.")
            except (ValueError,OverflowError) as exc:out["errors"].append(public_message(exc))
    elif mode == "block":
        d = _date(data.get("date"))
        all_blocks = blocks(res)
        ids = [str(x) for x in (data.getlist("blocks") if hasattr(data, "getlist") else data.get("blocks", []))]
        chosen = [i for i, b in enumerate(all_blocks) if str(b.get("id")) in ids]
        if not d or not chosen:
            out["errors"].append("Bitte Tag und mindestens einen Zeitblock wählen.")
            return out
        if chosen != list(range(chosen[0], chosen[-1] + 1)):
            out["errors"].append("Bitte aufeinanderfolgende Zeitblöcke wählen.")
        first, last = all_blocks[chosen[0]], all_blocks[chosen[-1]]
        start, end = datetime.combine(d, _hm(first["start"])), datetime.combine(d, _hm(last["end"]))
        if end <= start:
            end += timedelta(days=1)
        out["days"], out["blocks"] = [d], [all_blocks[i] for i in chosen]
        out["start"], out["end"] = _utc(start), _utc(end)
        out["minutes"] = int((end - start).total_seconds() // 60)
    else:
        d = _date(data.get("date"))
        t1, t2 = str(data.get("time_from", "")), str(data.get("time_to", ""))
        if not d or not TIME_RE.match(t1) or not TIME_RE.match(t2):
            out["errors"].append("Bitte Tag, Beginn und Ende angeben.")
            return out
        start, end = datetime.combine(d, _hm(t1)), datetime.combine(d, _hm(t2))
        if end <= start:
            out["errors"].append("Das Ende muss nach dem Beginn liegen.")
            return out
        minutes = int((end - start).total_seconds() // 60)
        slot = max(5, res.slot_minutes or 60)
        if (start.hour * 60 + start.minute) % slot or minutes % slot:
            out["errors"].append(f"Bitte im Raster von {slot} Minuten buchen.")
        if minutes < (res.min_minutes or 0):
            out["errors"].append(f"Mindestens {res.min_minutes} Minuten.")
        if res.max_minutes and minutes > res.max_minutes:
            out["errors"].append(f"Höchstens {res.max_minutes} Minuten.")
        ranges = open_hours.get(str(d.weekday()))
        if ranges is not None and not any(_hm(a) <= start.time() and (end.time() <= _hm(b) or b == "24:00")
                                          for a, b in ranges if TIME_RE.match(a) and (TIME_RE.match(b) or b == "24:00")):
            out["errors"].append("Außerhalb der Buchungszeiten.")
        out["days"], out["minutes"] = [d], minutes
        out["start"], out["end"] = _utc(start), _utc(end)
    for d in out["days"]:
        if open_hours.get(str(d.weekday())) == []:
            out["errors"].append(f"Am {d:%d.%m.%Y} ({['Montag', 'Dienstag', 'Mittwoch', 'Donnerstag', 'Freitag', 'Samstag', 'Sonntag'][d.weekday()]}) kann nicht gebucht werden.")
            break
    return out


def _blocking(db, res: Resource, start: datetime, end: datetime, exclude_id: int | None = None) -> list[ResourceBooking]:
    before, after = timedelta(minutes=res.buffer_before or 0), timedelta(minutes=res.buffer_after or 0)
    stale = utcnow() - timedelta(hours=UNCONFIRMED_HOURS)
    # (s - davor) < (Ende + danach) und (e + danach) > (Beginn - davor) – Puffer auf der Python-Seite (SQLite)
    q = select(ResourceBooking).where(
        ResourceBooking.resource_id == res.id, ResourceBooking.status.in_(ACTIVE),
        ResourceBooking.starts_at < end + after + before, ResourceBooking.ends_at > start - before - after,
        or_(ResourceBooking.status != "unconfirmed", ResourceBooking.created_at > stale),
        # Known unsent cart drafts expire as holds once the price-review state changes.
        or_(ResourceBooking.cart_price_review_revision.is_(None),
            ResourceBooking.cart_price_review_revision == res.online_price_review_revision))
    if exclude_id:
        q = q.where(ResourceBooking.id != exclude_id)
    return db.scalars(q).all()


def _overlap_units(a: set[int] | None, b: set[int] | None) -> bool:
    return a is None or b is None or bool(a & b)


def conflicts(db, res: Resource, ids: set[int] | None, start: datetime, end: datetime,
              exclude_id: int | None = None) -> list[str]:
    out = []
    for other in _blocking(db, res, start, end, exclude_id):
        if _overlap_units(ids, unit_ids(other)):
            out.append(f"Belegt: {when_text(other)}{' (' + unit_label(res, unit_ids(other)) + ')' if res.parts else ''}"
                       + (" – vorgemerkt" if other.status != "confirmed" else ""))
    for c in db.scalars(select(ResourceClosure).where(ResourceClosure.resource_id == res.id,
                                                      ResourceClosure.starts_at < end, ResourceClosure.ends_at > start)):
        if _overlap_units(ids, {c.unit_id} if c.unit_id else None):
            out.append(f"Gesperrt{': ' + c.reason if c.reason else ''} ({to_local(c.starts_at):%d.%m.%Y}–{to_local(c.ends_at):%d.%m.%Y})")
    return out


def busy_spans(db, res: Resource, start: datetime, end: datetime, ids: set[int] | None,
               wait_token: str = "") -> list[tuple[datetime, datetime]]:
    """Belegte Spannen (UTC) im Zeitraum: Buchungen mit Rüstzeiten, Sperrzeiten, gehaltene Wartelisten-Angebote."""
    from . import res_wait
    from .db import ResourceWait
    before, after = timedelta(minutes=res.buffer_before or 0), timedelta(minutes=res.buffer_after or 0)
    busy = []
    for b in _blocking(db, res, start, end):
        if _overlap_units(ids, unit_ids(b)):
            busy.append((b.starts_at - before - after, b.ends_at + after + before))
    for c in db.scalars(select(ResourceClosure).where(ResourceClosure.resource_id == res.id,
                                                      ResourceClosure.starts_at < end, ResourceClosure.ends_at > start)):
        if _overlap_units(ids, {c.unit_id} if c.unit_id else None):
            busy.append((c.starts_at, c.ends_at))
    for w in db.scalars(select(ResourceWait).where(
            ResourceWait.resource_id == res.id, ResourceWait.status == "offered", ResourceWait.offer_until > utcnow(),
            ResourceWait.starts_at < end, ResourceWait.ends_at > start, ResourceWait.token != (wait_token or "-"))):
        if _overlap_units(ids, res_wait._units(w)):
            busy.append((w.starts_at, w.ends_at))
    return busy


def day_free(db, res: Resource, day: date, ids: set[int] | None, wait_token: str = "") -> dict:
    """Freie Zeiten eines Tages fürs Antippen: Buchungszeiten, belegte Spannen (mit Rüstzeiten), freie Spannen
    und je Zeitblock frei/belegt."""
    start, end = _utc(datetime.combine(day, time())), _utc(datetime.combine(day + timedelta(days=1), time()))
    busy = busy_spans(db, res, start, end, ids, wait_token)
    local = lambda t: to_local(t).replace(tzinfo=None)  # noqa: E731
    day0, day1 = datetime.combine(day, time()), datetime.combine(day + timedelta(days=1), time())
    spans = sorted((max(local(a), day0), min(local(b), day1)) for a, b in busy)
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        elif a < b:
            merged.append((a, b))
    ranges = hours(res).get(str(day.weekday()))
    opening = [(datetime.combine(day, _hm(a)), day1 if b == "24:00" else datetime.combine(day, _hm(b)))
               for a, b in (ranges if ranges is not None else [["00:00", "24:00"]])]
    free = []
    for a, b in opening:
        cur = a
        for x, y in merged:
            if y <= cur or x >= b:
                continue
            if x > cur:
                free.append((cur, x))
            cur = max(cur, y)
        if cur < b:
            free.append((cur, b))
    fmt = lambda t: "24:00" if t == day1 else t.strftime("%H:%M")  # noqa: E731
    min_len = timedelta(minutes=max(res.min_minutes or 0, res.slot_minutes or 0))
    out_blocks = []
    for blk in blocks(res):
        bs, be = datetime.combine(day, _hm(blk["start"])), datetime.combine(day, _hm(blk["end"]))
        if be <= bs:
            be += timedelta(days=1)
        out_blocks.append({"id": blk["id"], "label": blk["label"], "start": blk["start"], "end": blk["end"],
                           "free": not any(x < be and y > bs for x, y in merged)})
    return {"date": day.isoformat(), "closed": ranges == [],
            "open": [[fmt(a), fmt(b)] for a, b in opening],
            "busy": [[fmt(a), fmt(b)] for a, b in merged],
            "free": [[fmt(a), fmt(b)] for a, b in free if b - a >= min_len],
            "blocks": out_blocks, "day_free": not merged and ranges != []}


def _stock_used(db, res: Resource, extra: ResourceExtra, start: datetime, end: datetime, exclude_id: int | None) -> int:
    used = 0
    for other in _blocking(db, res, start, end, exclude_id):
        for e in extras_of(other):
            if e.get("id") == extra.id:
                used += int(e.get("qty", 0))
    return used


def _price(target, mode: str, special: bool) -> int:
    base = {"day": target.price_day, "block": target.price_block, "hour": target.price_hour}[mode] or 0
    wkd = {"day": target.wkd_day, "block": target.wkd_block, "hour": target.wkd_hour}[mode] or 0
    return wkd if special and wkd else base


def quote(db, res: Resource, data, staff: bool = False, exclude_id: int | None = None, club=None,
          wait_token: str = "", *, checked_public_rent: bool = False, exact_deposit_cents: int | None = None, checked_extra_rules=(), exact_day_rent: tuple[str | tuple[int, ...], int, int | tuple[int, ...]] | None = None,
          exact_duration_rent=None,notice_override=False,request_at=None,checked_day_window=None) -> dict:
    """Verfügbarkeit prüfen und Preis berechnen (eine Quelle für Vorschau, Buchung und Verwaltung).
    club: angemeldeter Verein (eigener Tarif); wait_token: Angebot aus der Warteliste, das den Zeitraum hält."""
    sp = span(res, data,checked_day_window=checked_day_window)
    errors = list(sp["errors"])
    if checked_day_window is not None and (exact_day_rent is None or sp["mode"]!="day"):
        errors.append("Ein belegtes Tageszeitfenster ist nur bei einer exakten Tagespreisregel möglich.")
    raw_units = data.getlist("units") if hasattr(data, "getlist") else data.get("units", [])
    known = {u.id: u for u in res.parts}
    unit_by_value = {str(unit_id): unit_id for unit_id in known}
    submitted_units = {str(value) for value in raw_units}
    units_valid = submitted_units <= unit_by_value.keys()
    if not units_valid:
        errors.append("Die Raumauswahl ist nicht mehr verfügbar. Bitte wählen Sie die Räume erneut.")
    ids = ({unit_by_value[value] for value in submitted_units} or None) if units_valid else None
    # Nur ein ausdrücklich übergebener, serverseitig geprüfter Regelsatz
    # verwendet eine exakte Raumoption; Formularparameter aktivieren das nicht.
    verified_rent=exact_day_rent is not None or exact_duration_rent is not None
    if exact_day_rent is not None and exact_duration_rent is not None:
        errors.append("Tages- und Dauerpreis dürfen nicht kombiniert werden.")
    if verified_rent:
        rule_room, rule_tariff, supplied_cents = exact_day_rent if exact_duration_rent is None else exact_duration_rent[:3]
        rule_cents = supplied_cents if isinstance(supplied_cents, tuple) else (supplied_cents,)
        raw_room = next(iter(submitted_units)) if len(raw_units) == 1 and units_valid else None
        if isinstance(rule_room, tuple):
            # Ein serverseitig geprüftes Bündel besteht aus echten Räumen, nicht
            # einem Scheinraum. Der Festbetrag gilt nur für die exakte Auswahl.
            bundle = (len(rule_room) >= 2 and all(type(unit) is int and unit > 0 for unit in rule_room)
                      and tuple(sorted(set(rule_room))) == rule_room)
            units_valid = units_valid and bundle and len(raw_units) == len(rule_room) and ids == set(rule_room)
        else:
            units_valid = units_valid and ((not raw_units and rule_room == "all") or
                                           (raw_room is not None and raw_room == rule_room))
        if not units_valid:
            errors.append("Die Raumauswahl passt nicht zum geprüften Regelsatz.")
    elif res.parts and ids is not None and len(ids) == len(known):
        ids = None
    tariff = None
    tariff_valid = True
    tid = str(data.get("tariff", ""))
    if res.tariffs:
        tariff = next((t for t in res.tariffs if str(t.id) == tid), None)
        if tariff is None and club is not None and club.tariff_name:
            tariff = next((t for t in res.tariffs if t.name.strip().lower() == club.tariff_name.strip().lower()), None)
        if tariff is None:
            if not staff and len(res.tariffs) > 1:
                errors.append("Bitte einen Tarif wählen.")
                tariff_valid = False
            else:
                tariff = res.tariffs[0]
    duration_matches=True
    if exact_duration_rent is not None:
        expected=exact_duration_rent[3]
        duration_matches=(sp["mode"] in ("hour","block") and expected["mode"]==sp["mode"] and
                          expected["start"]==sp["start"] and expected["end"]==sp["end"] and
                          expected["minutes"]==sp["minutes"] and expected["blocks"]==[str(x.get("id")) for x in sp["blocks"]])
    if verified_rent and (not (staff or checked_public_rent and res.mode == "request" and res.active and res.public) or tid != str(rule_tariff) or
            tariff is None or tariff.id != rule_tariff or (exact_duration_rent is None and sp["mode"] != "day") or not duration_matches or
            not (1 <= len(rule_cents) == len(sp["days"])) or
            any(type(cents) is not int or cents < 0 for cents in rule_cents)):
        tariff_valid = False
        errors.append("Der geprüfte Regelsatz gilt nur für die gewählte Tarifgruppe und den angegebenen Zeitraum.")
    if res.price_rule_mode == "rules" and not verified_rent:
        tariff_valid = False
        errors.append("Bitte die belegte Preisregel auswählen; der bisherige Prozentpreis ist nicht anwendbar.")
    if exact_deposit_cents is not None and (not verified_rent or type(exact_deposit_cents) is not int or exact_deposit_cents<0):
        tariff_valid=False
        errors.append("Die belegte Kaution konnte nicht geprüft werden.")
    extra_lookup={row["extra_id"]:row for row in checked_extra_rules}
    if checked_extra_rules and (not verified_rent or len(extra_lookup)!=len(checked_extra_rules)
            or set(extra_lookup)-{x.id for x in res.extras if x.active}):
        tariff_valid=False
        errors.append("Belegte Zusatzleistungsregel erneut prüfen.")
    pct = tariff.percent if tariff else 100
    lines, warnings, cancel_only, deferred_extras = [], [], [], []
    raw_persons = str(data.get("persons", "") or "0").strip()
    persons = min(int(raw_persons), 100000) if raw_persons.isdigit() else 0
    if needs_persons(res) and not persons and not staff:
        errors.append("Bitte die Personenzahl angeben – der Preis hängt davon ab.")
    priced_selection = units_valid and tariff_valid
    if priced_selection and sp["start"] and not sp["errors"]:
        now = utcnow()
        reference = request_at if verified_rent and request_at is not None else now
        if not staff:
            if not (verified_rent and notice_override) and sp["start"] < reference + timedelta(hours=res.min_notice_hours or 0):
                errors.append(f"Bitte mindestens {res.min_notice_hours} Stunden im Voraus buchen.")
            if sp["start"] > reference + timedelta(days=res.max_advance_days or 365):
                errors.append(f"Höchstens {res.max_advance_days} Tage im Voraus buchbar.")
        if verified_rent and (sp["end"]<=now or sp["mode"]!="day" and sp["start"]<now):
            errors.append("Der geprüfte Zeitraum ist bereits vergangen oder hat schon begonnen.")
        errors += conflicts(db, res, ids, sp["start"], sp["end"], exclude_id)
        if not staff:
            from . import res_wait
            errors += res_wait.holds(db, res, ids, sp["start"], sp["end"], wait_token)
        years = {d.year for d in sp["days"]}
        specials = {}
        for y in years:
            specials.update(holidays.special_days(db, y))
        targets = [known[i] for i in sorted(ids)] if ids else [res]
        hours_n = sp["minutes"] / 60
        if verified_rent:
            selection_name = " + ".join(t.name for t in targets) if ids else (
                f"{res.name} (gesamt)" if res.parts else res.name)
            tariff_txt = f" – {tariff.name}" if tariff and len(res.tariffs) > 1 else ""
            for day, cents in zip(sp["days"], rule_cents):
                day_label = f" · {day:%d.%m.%Y}" if len(rule_cents) > 1 else ""
                lines.append({"label": f"{selection_name}{tariff_txt}{day_label}", "qty": 1, "unit_cents": cents,
                              "cents": cents, "kind": "rent", "unit": "Nutzung" if exact_duration_rent is not None else "Tag"})
        for t in (() if verified_rent else targets):
            name = t.name if ids else (f"{res.name} (gesamt)" if res.parts else res.name)
            tariff_txt = f" – {tariff.name}" if tariff and len(res.tariffs) > 1 else ""
            if sp["mode"] == "day":
                groups: dict[int, int] = {}
                for d in sp["days"]:
                    c = _price(t, "day", holidays.is_special(d, specials))
                    groups[c] = groups.get(c, 0) + 1
                for c, n in groups.items():
                    unit = round(c * pct / 100)
                    special = c != (t.price_day or 0)
                    lines.append({"label": f"{name}{tariff_txt}{' (Wochenende/Feiertag)' if special else ''}", "qty": n,
                                  "unit_cents": unit, "cents": unit * n, "kind": "rent", "unit": "Tag"})
            elif sp["mode"] == "block":
                special = holidays.is_special(sp["days"][0], specials)
                unit = round(_price(t, "block", special) * pct / 100)
                lines.append({"label": f"{name}{tariff_txt}: {', '.join(b['label'] for b in sp['blocks'])}"
                              + (" (Wochenende/Feiertag)" if special and t.wkd_block else ""),
                              "qty": len(sp["blocks"]), "unit_cents": unit, "cents": unit * len(sp["blocks"]), "kind": "rent",
                              "unit": "Block"})
            else:
                special = holidays.is_special(sp["days"][0], specials)
                unit = round(_price(t, "hour", special) * pct / 100)
                billed_hours = math.ceil(hours_n) if res.price_hour_started else hours_n
                lines.append({"label": f"{name}{tariff_txt}" + (" (Wochenende/Feiertag)" if special and t.wkd_hour else ""),
                              "qty": round(billed_hours, 2), "unit_cents": unit, "cents": round(unit * billed_hours), "kind": "rent",
                              "unit": "angefangene Std." if res.price_hour_started else "Std."})
        days_n = len(sp["days"]) if sp["mode"] == "day" else 1
        chosen_extras = []
        for ex in res.extras:
            if not ex.active:
                continue
            raw = str(data.get(f"extra_{ex.id}", "") or "0")
            if verified_rent and (not re.fullmatch(r"[0-9]{1,6}", raw) or int(raw)>max(1,ex.max_qty or 1)):
                errors.append(f"Zusatzleistung „{ex.name}“: Bitte eine gültige Menge wählen.")
                continue
            qty = int(raw) if raw.isdigit() else 0
            override=extra_lookup.get(ex.id)
            if override and override["mode"]=="excluded":
                if qty:
                    errors.append(f"Zusatzleistung „{ex.name}“ ist bei diesem Tarif nicht vorgesehen.")
                continue
            if (override and override["mode"]=="required") or (not override and (ex.mandatory or ex.cancel_rule=="only")):
                qty=max(qty,1)
            if not qty:
                continue
            if verified_rent:
                try:
                    strict_rule_extra(ex,persons,qty,tier_tail=(override or {}).get("tier_tail"))
                except ValueError as exc:
                    errors.append(public_message(exc))
                    continue
            if ex.per in ("once",) + PERSON_PER:
                qty = 1
            qty = min(qty, max(1, ex.max_qty or 1))
            overridden_amount=override["unit_cents"] if override else None
            if override and (override["mode"]=="optional" and ex.cancel_rule=="only" or overridden_amount is not None and ex.per=="tier"):
                errors.append(f"Zusatzleistung „{ex.name}“: Preisregel erneut prüfen.")
                continue
            if override and override.get("daily_schedule"):
                schedule=override["daily_schedule"]
                dates=[d.isoformat() for d in sp["days"]]
                if (sp["mode"]!="day" or [row.get("day") for row in schedule]!=dates or ex.stock is not None or ex.min_cents or ex.max_cents or ex.cancel_rule=="only"):
                    errors.append(f"Datiertes Zusatzleistungsprofil „{ex.name}“ erneut prüfen.");continue
                dated_lines=[]
                try:
                    for row in schedule:
                        if row["mode"]=="excluded":continue
                        if row["mode"]!=override["mode"] or row["extra_id"]!=ex.id or row.get("actual"):
                            raise ResourceInputError("Uneindeutige datierte Zusatzleistung.")
                        if ex.per=="tier" and row["unit_cents"] is not None:
                            raise ResourceInputError("Eine Personenstaffel benötigt eine eigene Staffeldefinition.")
                        if ex.per not in ("once","piece","day")+PERSON_PER:
                            raise ResourceInputError("Keine belegte taggenaue Zusatzleistung.")
                        amount,note=extra_amount(ex,qty,persons,1,24,unit_cents=row["unit_cents"],daily_person=bool(row.get("daily_person")))
                        dated_lines.append({"label":f'{ex.name} · {row["day"]}{note}',"qty":qty,"unit_cents":ex.price_cents if row["unit_cents"] is None else row["unit_cents"],
                                            "cents":amount,"kind":"extra","cancel":ex.cancel_rule,"cancel_days":ex.cancel_days or 0})
                except (ValueError,TypeError,KeyError) as exc:
                    errors.append(f"Zusatzleistung „{ex.name}“: {public_message(exc)}");continue
                lines.extend(dated_lines)
                if dated_lines:chosen_extras.append({"id":ex.id,"name":ex.name,"qty":qty})
                continue
            if override and override.get("actual"):
                if ex.per!="once" or ex.max_qty!=1 or ex.min_cents or ex.max_cents or ex.cancel_rule in ("keep","only"):
                    errors.append(f"Zusatzleistung „{ex.name}“: Istkostenregel erneut prüfen.")
                    continue
                if ex.stock is not None and qty>ex.stock-_stock_used(db,res,ex,sp["start"],sp["end"],exclude_id):
                    errors.append(f"„{ex.name}“ ist nicht mehr verfügbar.")
                deferred_extras.append({"extra_id":ex.id,"name":ex.name,"actual":override["actual"],
                                        "source_locator":override["source_locator"]})
                chosen_extras.append({"id":ex.id,"name":ex.name,"qty":qty})
                continue
            try:
                cents, note = extra_amount(ex, qty, persons, days_n, hours_n, unit_cents=overridden_amount,
                                           daily_person=bool(override and override.get("daily_person")),tier_tail=(override or {}).get("tier_tail"))
            except ValueError as exc:
                errors.append(public_message(exc));continue
            if ex.cancel_rule == "only":
                # z. B. Nachvermietung: steht nicht in der Rechnung, nur bei Absage innerhalb der Frist
                cancel_only.append({"label": ex.name, "cents": cents, "days": ex.cancel_days or 0})
                continue
            if ex.stock is not None:
                free = ex.stock - _stock_used(db, res, ex, sp["start"], sp["end"], exclude_id)
                if qty > free:
                    errors.append(f"„{ex.name}“: nur noch {max(0, free)} verfügbar.")
            lines.append({"label": f"{ex.name}{note}", "qty": qty, "unit_cents": ex.price_cents if overridden_amount is None else overridden_amount, "cents": cents, "kind": "extra",
                          "cancel": ex.cancel_rule, "cancel_days": ex.cancel_days or 0})
            chosen_extras.append({"id": ex.id, "name": ex.name, "qty": qty})
        deposit_amount=res.deposit_cents if exact_deposit_cents is None else exact_deposit_cents
        if deposit_amount:
            lines.append({"label": "Kaution (wird nach der Rückgabe erstattet)", "qty": 1, "unit_cents": deposit_amount,
                          "cents": deposit_amount, "kind": "deposit"})
    else:
        chosen_extras = []
    cap = sum(known[i].capacity for i in ids) if ids else res.capacity
    if units_valid and cap and persons > cap:
        warnings.append(f"Für bis zu {cap} Personen ausgelegt.")
    total = sum(line["cents"] for line in lines)
    deposit = sum(line["cents"] for line in lines if line["kind"] == "deposit")
    return {"ok": not errors and sp["start"] is not None, "errors": errors, "warnings": warnings, "lines": lines,
            "total": total, "deposit": deposit, "room_selection_valid": units_valid, "tariff_selection_valid": tariff_valid,
            "start": sp["start"], "end": sp["end"], "mode": sp["mode"],
            "unit_ids": ids, "tariff": tariff, "extras": chosen_extras, "cancel_only": cancel_only, "deferred_extras":deferred_extras, "persons": persons, "busy": bool(sp["start"] and not sp["errors"] and any(
                e.startswith(("Belegt", "Vorgemerkt")) for e in errors)),
            "when": when_text(ResourceBooking(starts_at=sp["start"], ends_at=sp["end"], mode=sp["mode"])) if sp["start"] else ""}


def quote_json(q: dict) -> dict:
    priced_selection = q["room_selection_valid"] and q["tariff_selection_valid"]
    pending=q.get("deferred_extras") or []
    result={"ok": q["ok"], "errors": q["errors"], "warnings": q["warnings"], "when": q["when"],
            "lines": [{"label": ln["label"], "qty": ln["qty"], "cents": ln["cents"], "unit_cents": ln["unit_cents"],
                       "money": pay.money(ln["cents"]), "kind": ln["kind"]} if not ln.get("deferred_rent") else
                       {"label":ln["label"],"qty":ln["qty"],"cents":None,"unit_cents":None,"money":"noch offen","kind":"rent","deferred":True} for ln in q["lines"]],
            "total": pay.money(q["total"]) if priced_selection else None,
            "deposit": pay.money(q["deposit"]) if priced_selection else None,
            "total_cents": q["total"] if priced_selection else None, "busy": q["busy"],
            "cancel_only": [{"label": c["label"], "money": pay.money(c["cents"]), "days": c["days"]} for c in q.get("cancel_only", [])]}
    if pending:
        result.update(total_is_final=False,known_total_cents=q["total"] if priced_selection else None,
                      total_cents=None,total=(pay.money(q["total"])+" (feststehend; weitere Istkosten offen)") if priced_selection else None,
                      deferred_extras=[{k:row[k] for k in ("extra_id","name","actual","source_locator")} for row in pending])
    if q.get("payment_terms"):
        snapshot=q["payment_terms"]
        result["payment_terms"]={"policy":snapshot["policy"],"rent_cents":snapshot["rent_cents"],"deposit_cents":snapshot["deposit_cents"],"payment_claim_created":False,"rent_collection":snapshot.get("rent_collection","individual")}
    if q.get("club_billing"):
        result["club_billing"]={k:q["club_billing"][k] for k in ("billing","monthly_due_days","invoice_due_days")}
    if q.get("periodic_summary"):
        result.update(periodic_summary=q["periodic_summary"],total_is_final=False,total_cents=None,
                      additional_booking_total_cents=q["total"] if priced_selection else None,
                      total=(pay.money(q["total"])+" (zusätzlicher Buchungsbetrag; Vertragsgebühr separat"+("; weitere Istkosten offen" if pending else "")+")") if priced_selection else None)
    return result


# --- Buchung anlegen und Statuswechsel --------------------------------------------------------

def _next_ref(db) -> str:
    year = to_local(utcnow()).year
    head = f"RB-{year}-"
    n = db.scalar(select(func.count(ResourceBooking.id)).where(ResourceBooking.ref.like(head + "%"))) or 0
    while True:
        n += 1
        ref = f"{head}{n:05d}"
        if db.scalar(select(ResourceBooking.id).where(ResourceBooking.ref == ref)) is None:
            return ref


CONTACT_FIELDS = ("name", "email", "phone", "street", "zip", "city")
CONTACT_EDIT_STATUSES = ("requested", "confirmed")


def _booking_email_valid(value: str) -> bool:
    # Preserve the existing form's deliberately lightweight syntax check without
    # a backtracking search for a dot in the user-controlled domain.
    local, separator, domain = value.partition("@")
    if not local or not separator or any(char.isspace() or char in "@,;<>" for char in value.replace("@", "", 1)):
        return False
    return domain.find(".", 1, len(domain) - 1) != -1


def booking_contact_from(data, *, email_optional=False) -> tuple[dict, list[str]]:
    c = {"name": " ".join(str(data.get("name", "")).split())[:255],
         "email": str(data.get("email", "")).strip().lower()[:255],
         "phone": " ".join(str(data.get("phone", "")).split())[:60],
         "street": " ".join(str(data.get("street", "")).split())[:255],
         "zip": re.sub(r"\D", "", str(data.get("zip", "")))[:10],
         "city": " ".join(str(data.get("city", "")).split())[:200]}
    errors = []
    if not c["name"]:
        errors.append("Bitte Ihren Namen angeben.")
    if (c["email"] or not email_optional) and not _booking_email_valid(c["email"]):
        errors.append("Bitte eine gültige E-Mail-Adresse angeben.")
    return c, errors


def contact_from(data) -> tuple[dict, list[str]]:
    c, errors = booking_contact_from(data)
    c.update(title=" ".join(str(data.get("title", "")).split())[:255],
             organizer=" ".join(str(data.get("organizer", "")).split())[:255])
    persons = str(data.get("persons", "") or "0")
    c["persons"] = int(persons) if persons.isdigit() else 0
    if not c["title"]:
        errors.append("Bitte den Anlass angeben.")
    return c, errors


def create(db, res: Resource, q: dict, contact: dict, answers: dict, *, internal: bool = False, by: str = "",
           free: bool = False, series_id: str = "", group_ref: str = "", club=None, pending_internal: bool = False,
           price_draft: bool = False) -> ResourceBooking:
    if price_draft and (not pending_internal or group_ref or series_id or club is not None and not q.get("club_billing")):
        raise ValueError("Ein interner Preisentwurf kann nicht gruppiert oder extern zugeordnet werden.")
    if pending_internal and (not internal or res.mode != "request"):
        raise ValueError("Nur interne Anfragen mit Freigabe können vorgemerkt werden.")
    lines = [] if free else q["lines"]
    billing = ""
    if club is not None:
        billing = {"invoice": "invoice", "monthly": "monthly"}.get(club.billing, "")
    b = ResourceBooking(ref=_next_ref(db), resource_id=res.id, mode=q["mode"], starts_at=q["start"], ends_at=q["end"],
                        unit_ids=",".join(str(i) for i in sorted(q["unit_ids"])) if q["unit_ids"] else "",
                        tariff_id=q["tariff"].id if q["tariff"] else None, tariff_name=q["tariff"].name if q["tariff"] else "",
                        extras_json=json.dumps(q["extras"], ensure_ascii=False), answers_json=json.dumps(answers, ensure_ascii=False),
                        lines_json=json.dumps(lines, ensure_ascii=False), total_cents=0 if free else q["total"],
                        cancel_json=json.dumps([] if free else q.get("cancel_only", []), ensure_ascii=False),
                        deposit_cents=0 if free else q["deposit"], token=secrets.token_urlsafe(24),
                        confirm_code=secrets.token_urlsafe(12), internal=internal, created_by=by[:255], series_id=series_id,
                        status=(PRICE_DRAFT if price_draft else "requested" if pending_internal
                                else "confirmed" if internal else "unconfirmed"), group_ref=group_ref,
                        club_id=club.id if club is not None else None, billing=billing, **contact)
    db.add(b)
    db.flush()
    return b


def manage_link(b: ResourceBooking) -> str:
    return f"{links.base('resources')}/r/b/{b.token}"


def extra_source_labels(b):
    labels=[]
    for row in _json(b.extra_rule_evidence_json,[]):
        if isinstance(row,dict) and row.get("source_locator") and row.get("extra_name"):
            modes={"required":"Pflichtleistung","optional":"Wahlleistung","excluded":"Nicht vorgesehen"}
            if row.get("daily_schedule"):
                for day in row["daily_schedule"]:
                    labels.append(f"{row['extra_name']} · {day['day']} · {modes.get(day['mode'],'Prüfen')} · {day['source_locator']}")
            else:
                labels.append(f"{row['extra_name']} · {modes.get(row.get('mode'),'Prüfen')}"+(" · je Nutzungstag" if row.get("daily_person") else "")+f" · {row['source_locator']}")
    return labels


def day_window_source_label(b):
    inputs=_json(b.rule_inputs_json,{})
    if not isinstance(inputs,dict) or not inputs.get("day_window"):return ""
    from . import resource_rule_policies
    try:
        w=resource_rule_policies.canonical_day_window(inputs["day_window"])
    except ValueError:return ""
    return f"Belegte Nutzungszeit: {w['start']} bis {w['end']} Uhr"+(" am Folgetag" if w["next_day"] else "")+f" · {w['source_locator']}"


def _values(db, b: ResourceBooking, extra: dict | None = None) -> dict:
    res = b.resource
    cfg = get_settings(db)
    lines = "\n".join(f"– {ln['label']}: {pay.money(ln['cents'])}" for ln in lines_of(b) if not ln.get("deferred_rent"))
    if day_window_source_label(b):lines+="\n"+day_window_source_label(b)
    if extra_source_labels(b):
        lines+="\nBelegte Zusatzleistungsregeln: "+"; ".join(extra_source_labels(b))
    people=_json(b.person_evidence_json,{})
    event=_json(b.event_price_evidence_json,{})
    if people:
        lines+="\nTeilnehmerzahlen: "+", ".join(f'{r["label"]}: {r["count"]}' for r in people.get("counts",[]))+f' (Gesamt: {people["total"]})'
    if event.get("minimum_rule"):
        lines+=f'\nBelegter Mindestbetrag {pay.money(event["minimum_rule"]["amount_cents"])} · {event["minimum_rule"]["source_locator"]}'
    pending=open_actual_extras(b)
    if pending:
        lines += "\n" + "\n".join(f"– {deferred_extra_text(row)} (noch offen)" for row in pending)
    from . import resource_payment_terms
    terms_rows,condition=resource_payment_terms.rows_for_view(db,b)
    for row in terms_rows:
        lines+=f'\n{row["label"]}: {row["rule"]}' + ("" if row["documented"] else " – Fälligkeit/Forderung noch nicht dokumentiert")
    if condition:
        lines+="\nRechtsgrundlage: Wirksamkeit der Überlassung setzt Kautionszahlung voraus; technische Nutzungszusage und Zahlung werden getrennt dokumentiert."
    amount = pay.money(b.total_cents)
    if pending:
        amount = (amount + " (bisher feststehender Betrag; weitere Istkosten offen)") if b.total_cents else "Noch keine feststehenden Gebühren; zusätzliche Istkosten offen"
    if b.periodic_agreement_id:amount+=" (zusätzlicher Buchungsbetrag; Vertragsgebühr separat)"
    pay_link=pay.link(b.payment) if b.payment else ""
    due_label=pay.due_label(db,b.payment)
    pay_hint=f"Bezahlen (bis {due_label}): {pay_link}" if b.payment else ""
    if terms_rows and any(not row["documented"] for row in terms_rows):
        pay_hint="Zahlungsforderungen und Fälligkeiten werden entsprechend der belegten Regel gesondert dokumentiert."
        due_label=due_label or "gesondert dokumentiert"
        pay_link=pay_link or manage_link(b)
    return {"name": b.name, "ressource": res.name, "teilraeume": unit_label(res, unit_ids(b)), "zeitraum": when_text(b),
            "anlass": b.title, "buchungsnummer": b.ref, "link": manage_link(b), "betrag": amount,
            "positionen": lines, "ort": res.location, "nachricht": b.message,
            "bestaetigen_link": f"{manage_link(b)}/confirm/{b.confirm_code}",
            "zahl_link":pay_link,"zahlbar_bis":due_label,"zahl_hinweis":pay_hint,
            "storno": cancel_rules_for_booking(b), "organisation_mail": cfg.get("mail_from", ""),
            "hausmeister": _caretaker_line(res), **(extra or {})}


def _caretaker_line(res: Resource) -> str:
    from . import caretakers
    text = caretakers.contact_text(res)
    return f"Ansprechperson vor Ort: {text}" if text else ""


def _mail(db, b: ResourceBooking, key: str, extra: dict | None = None, attach_pdf: bool = False) -> bool:
    if not b.email:
        return False
    subject, body = mailtpl.render(db, key, _values(db, b, extra))
    attachments = None
    if attach_pdf:
        import base64
        attachments = [{"filename": f"Buchung-{b.ref}.pdf", "mime": "application/pdf",
                        "content_b64": base64.b64encode(confirmation_pdf(db, b)).decode("ascii")}]
    return notify.enqueue(db, b.email, subject, body, key, attachments=attachments)


def _mail_many(db, bookings: list[ResourceBooking], key: str, attach_pdf: bool = False) -> bool:
    """Eine Mail für mehrere Buchungen derselben Person (Sammelbuchung)."""
    if len(bookings) == 1:
        return _mail(db, bookings[0], key, attach_pdf=attach_pdf)
    first = bookings[0]
    if not first.email:
        return False
    extra = {"ressource": ", ".join(b.resource.name for b in bookings), "teilraeume": "",
             "zeitraum": "; ".join(f"{b.resource.name}: {when_text(b)}" for b in bookings),
             "buchungsnummer": ", ".join(b.ref for b in bookings),
             "positionen": "\n".join(f"– {b.resource.name}: {ln['label']}: {pay.money(ln['cents'])}"
                                     for b in bookings for ln in lines_of(b)),
             "betrag": pay.money(sum(b.total_cents for b in bookings))}
    subject, body = mailtpl.render(db, key, _values(db, first, extra))
    attachments = None
    if attach_pdf:
        import base64
        attachments = [{"filename": f"Buchung-{b.ref}.pdf", "mime": "application/pdf",
                        "content_b64": base64.b64encode(confirmation_pdf(db, b)).decode("ascii")} for b in bookings]
    return notify.enqueue(db, first.email, subject, body, key, attachments=attachments)


def _staff_mail(db, b: ResourceBooking, event: str) -> int:
    n = 0
    for addr in staff_addresses(db, b.resource):
        subject, body = mailtpl.render(db, "res_staff", _values(db, b, {
            "ereignis": event, "verwalten_link": f"{settings.portal_base_url}/resources/bookings/{b.id}",
            "kontakt": f"{b.name} <{b.email}>{', ' + b.phone if b.phone else ''}"}))
        n += notify.enqueue(db, addr, subject, body, "res_staff", reply_to=b.email or None)
    return n


def send_confirm_mail(db, b: ResourceBooking) -> bool:
    return _mail(db, b, "res_confirm_email")


def group_members(db, b: ResourceBooking) -> list[ResourceBooking]:
    if not b.group_ref:
        return [b]
    return list(db.scalars(select(ResourceBooking).where(ResourceBooking.group_ref == b.group_ref)
                           .order_by(ResourceBooking.id)))


def confirm_email(db, b: ResourceBooking) -> str:
    """Klick auf den Link aus der Mail (bei Vereinen direkt nach dem Buchen). Bestätigt alle Buchungen einer
    Sammelbuchung auf einmal. Gibt den neuen Status der Buchung zurück."""
    if b.status != "unconfirmed":
        return b.status
    members = group_members(db, b)
    requested = []
    for m in members:
        if m.status != "unconfirmed":
            continue
        res = m.resource
        if conflicts(db, res, unit_ids(m), m.starts_at, m.ends_at, exclude_id=m.id):
            m.status = "expired"
            _note(m, "Bei der Bestätigung war der Zeitraum inzwischen belegt.")
            continue
        if res.mode == "instant" and m.pricing_basis != "rules":
            m.status = "confirmed"
            m.decided_at, m.decided_by = utcnow(), "automatisch (Sofortbuchung)"
            _staff_mail(db, m, "Neue Buchung (sofort bestätigt)")
        else:
            m.status = "requested"
            requested.append(m)
            _staff_mail(db, m, "Neue Anfrage – bitte bestätigen oder ablehnen")
        sync_dms(db, m)
    if requested:
        _mail_many(db, [m for m in members if m.status in ("requested", "confirmed")], "res_received")
    _settle(db, members)
    return b.status


def _note(b: ResourceBooking, text: str) -> None:
    stamp = to_local(utcnow()).strftime("%d.%m.%Y %H:%M")
    b.note = (b.note + f"\n[{stamp}] {text}").strip()


def change_contact(db, booking: ResourceBooking, contact: dict, user: User) -> None:
    """Correct contact data without re-quoting, settling, or sending mail."""
    if not any(getattr(booking, key) != contact[key] for key in CONTACT_FIELDS):
        return
    for key in CONTACT_FIELDS:
        setattr(booking, key, contact[key])
    _note(booking, f"Kontaktdaten korrigiert von {user.name}. Termin und Preisstand unverändert.")
    # Keep DMS contact metadata current without reissuing the confirmation.
    sync_dms(db, booking, existing_only=True)


def _new_deposit_payment(db, b):
    from . import resource_payment_terms
    if resource_payment_terms.has_terms(b):return b.deposit_payment
    if not b.deposit_cents or b.deposit_payment_id or b.payment_id:
        return b.deposit_payment
    res = b.resource
    allowed = [m for m in (res.deposit_methods or "cash").split(",") if m in ("paypal", "transfer", "cash")]
    methods = ",".join(allowed if res.deposit_guest_choice else allowed[:1]) or "cash"
    p = pay.create(db, kind="resource_deposit", subject_id=b.id, purpose=f"Kaution {b.ref}: {res.name}",
                   lines=[{"label": "Kaution", "unit_cents": b.deposit_cents}], payer_name=b.name,
                   payer_email=b.email, methods=methods, cost_center=res.cost_center, due_days=0,
                   back_url=f"/r/b/{b.token}", deposit_cents=b.deposit_cents)
    b.deposit_payment_id = p.id
    db.flush()
    db.refresh(b, ["deposit_payment"])
    return p


def new_payment(db, bookings: list[ResourceBooking]):
    """Eine Zahlung für eine Buchung oder für alle bestätigten Buchungen einer Sammelbuchung (mit Frist).
    Bei „Rechnung“ (Vereine) nur per Überweisung und ohne Verfall der Reservierung."""
    from . import resource_payment_terms
    bookings = [b for b in bookings if not resource_payment_terms.has_terms(b) and b.status not in NO_SETTLEMENT_STATES and b.pricing_basis!="individual"
                and (b.pricing_basis not in ("rules", "native_rules") or b.status == "confirmed")]
    for b in bookings:
        _new_deposit_payment(db, b)
    bookings = [b for b in bookings if b.total_cents - (b.deposit_cents if b.deposit_payment_id else 0) > 0 and b.billing != "monthly"]
    if not bookings:
        return None
    first, res = bookings[0], bookings[0].resource
    invoice = first.billing == "invoice"
    days_left = max(1, (min(to_local(b.starts_at).date() for b in bookings) - to_local(utcnow()).date()).days - 1)
    methods = set((res.pay_methods or "transfer").split(","))
    for b in bookings[1:]:
        methods &= set((b.resource.pay_methods or "transfer").split(","))
    method_text = "transfer" if invoice else ",".join(m for m in ("paypal", "transfer", "cash", "epaybl") if m in methods) or "transfer"
    many = len(bookings) > 1
    lines = [{"label": (f"{b.resource.name}: " if many else "") + ln["label"], "qty": 1, "unit_cents": ln["cents"]}
             for b in bookings for ln in lines_of(b) if not (b.deposit_payment_id and ln.get("kind") == "deposit") and not ln.get("deferred_rent")]
    purpose = (f"Sammelbuchung {first.group_ref}: " + ", ".join(b.resource.name for b in bookings) if many
               else f"{res.name}, {when_text(first)} ({first.ref})")
    p = pay.create(db, kind="resource", subject_id=first.id, purpose=purpose[:255], lines=lines, payer_name=first.name,
                   payer_email=first.email, methods=method_text, cost_center=res.cost_center,
                   due_days=(res.pay_days or 14) if invoice else min(res.pay_days or 7, days_left),
                   back_url=f"/r/b/{first.token}", deposit_cents=sum(b.deposit_cents for b in bookings if not b.deposit_payment_id))
    for b in bookings:
        b.payment_id = p.id
    db.flush()
    for b in bookings:
        db.refresh(b, ["payment"])
    return p


SENT_MARK = "Bestätigung verschickt."


def _settle(db, members: list[ResourceBooking]) -> None:
    """Sammelbuchung: Erst wenn über alle Teile entschieden ist, gibt es eine gemeinsame Bestätigung und Zahlung."""
    if any(m.status in ("unconfirmed", "requested") for m in members):
        return
    confirmed = [m for m in members if m.status == "confirmed" and SENT_MARK not in (m.note or "")]
    if not confirmed:
        return
    new_payment(db, [m for m in confirmed if m.payment_id is None])
    _mail_many(db, confirmed, "res_confirmed", attach_pdf=True)
    for m in confirmed:
        _note(m, SENT_MARK)
        sync_dms(db, m, with_pdf=True)


def _finalize(db, b: ResourceBooking) -> None:
    """Bestätigt: Zahlung anlegen (mit Frist), Bestätigung mit PDF schicken, ablegen."""
    if b.status in NO_SETTLEMENT_STATES or b.pricing_basis=="individual":
        return
    if b.group_ref:
        _settle(db, group_members(db, b))
        return
    if b.payment_id is None:
        new_payment(db, [b])
    _mail(db, b, "res_confirmed", attach_pdf=True)
    sync_dms(db, b, with_pdf=True)


PERIOD_DRAFT_NO_SETTLEMENT = ("Dieser Mehrtagesentwurf kann nicht bestätigt oder abgerechnet werden. "
                              "Es wurde keine Nachricht an die buchende Person versandt.")


def decide(db, b: ResourceBooking, user: User, accept: bool, message: str = "", *, proof_review=None) -> bool:
    if b.status in INDIVIDUAL_STATES or b.pricing_basis=="individual":
        return False
    if b.status in PRICE_DRAFT_STATES:
        if accept:
            return False
        # The only draft decision is discard. Serialize duplicate submissions
        # and refresh status before mutating; never notify its contact.
        connection = db.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        db.refresh(b, ["status"])
        if b.status != PRICE_DRAFT:
            return False
        b.status = PRICE_DISCARDED
        b.decided_at, b.decided_by = utcnow(), user.name
        b.message = message.strip()[:2000]
        return True
    if b.pricing_basis in ("rules", "native_rules"):
        from . import resource_price_rules
        connection = db.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        db.flush()
        db.expire_all()
        evidence = (resource_price_rules.native_rule_evidence_current if b.pricing_basis == "native_rules"
                    else resource_price_rules.public_rule_evidence_current)
        if accept and not evidence(db, b):
            return False
    if b.status not in ("requested", "unconfirmed"):
        return False
    if accept:
        if conflicts(db, b.resource, unit_ids(b), b.starts_at, b.ends_at, exclude_id=b.id):
            return False
        from . import resource_tariff_proof
        reviewed_proof=None
        if resource_tariff_proof.required(b):
            try:
                reviewed_proof=resource_tariff_proof.review(b,user,proof_review)
            except ValueError:
                return False
        if b.pricing_basis in ("rules","native_rules"):
            from . import resource_actual_costs,resource_cancellation,resource_payment_terms
            old_actual,old_cancel,old_terms=b.actual_settlement_json,b.cancellation_record_json,b.payment_terms_record_json
            try:
                resource_cancellation.initialize(b,user)
                if deferred_extras_of(b):resource_actual_costs.initialize(b,user)
                resource_payment_terms.initialize(db,b,user)
            except ValueError:
                b.actual_settlement_json,b.cancellation_record_json,b.payment_terms_record_json=old_actual,old_cancel,old_terms
                return False
        if reviewed_proof is not None:
            b.tariff_proof_json=json.dumps(reviewed_proof,ensure_ascii=False,sort_keys=True)
    b.message = message.strip()[:2000]
    b.decided_at, b.decided_by = utcnow(), user.name
    if accept:
        b.status = "confirmed"
        _finalize(db, b)
    else:
        b.status = "rejected"
        _mail(db, b, "res_rejected")
        sync_dms(db, b)
        release(db, b)
        if b.group_ref:
            _settle(db, group_members(db, b))
    return True


def release(db, b: ResourceBooking) -> None:
    """Zeitraum ist wieder frei: Warteliste benachrichtigen."""
    from . import res_wait
    res_wait.offer_next(db, b.resource, b.starts_at, b.ends_at)


def cancel_rules_text(res: Resource) -> str:
    if not res.self_cancel:
        return "Eine Stornierung ist nur über die Verwaltung möglich."
    if not res.cancel_fee_percent:
        text = "Sie können bis zum Beginn kostenlos stornieren."
    else:
        text = (f"Bis {res.cancel_free_days} Tage vor Beginn kostenlos, danach werden {res.cancel_fee_percent} % der Kosten "
                "(ohne Kaution) einbehalten.")
    extra = [f"„{ex.name}“ {extra_cancel_text(ex)}" for ex in res.extras if ex.active and ex.cancel_rule in ("keep", "only")]
    if extra:
        if res.cancel_fee_percent:
            text += " Abweichend: " + "; ".join(extra) + "."
        else:
            text = text.replace("kostenlos stornieren.", "stornieren. Ausnahme: ") + "; ".join(extra) + "."
    return text


def cancel_rules_for_booking(b):
    if b.pricing_basis in ("rules","native_rules"):
        from . import resource_cancellation
        try:
            snapshot=resource_cancellation.source_policy(b)
            if snapshot:
                return "Absagebedingungen gemäß der bei der Buchung dokumentierten Rechtsgrundlage."
        except ValueError:
            pass
        return "Absagekosten sind gesondert durch die Verwaltung zu prüfen; keine automatische Betragsfestsetzung."
    return cancel_rules_text(b.resource)


def cancel_fee_lines(b: ResourceBooking) -> list[dict]:
    """Was bei einer Absage jetzt fällig wäre – je Preisbestandteil:
    Bestandteile mit eigener Regel („bleibt fällig“/„nur bei Absage“, Frist in Tagen) und für alle übrigen
    (ohne Kaution) die Storno-Regel der Ressource (x % ab y Tagen vor Beginn)."""
    res = b.resource
    if b.pricing_basis in ("rules","native_rules"):
        from . import resource_cancellation
        try:
            return resource_cancellation.fee_lines(b)[0]
        except ValueError:
            return []
    if b.status != "confirmed" or has_deferred_rent(b):
        return []
    days = (to_local(b.starts_at).date() - to_local(utcnow()).date()).days
    out, pct_base = [], 0
    for ln in lines_of(b):
        if ln.get("kind") == "deposit":
            continue
        rule = ln.get("cancel", "")
        if rule == "keep":
            if days < int(ln.get("cancel_days") or 0):
                out.append({"label": f"{ln['label']} (bleibt fällig)", "cents": int(ln["cents"])})
        elif rule != "refund":
            pct_base += int(ln["cents"])
    if res.cancel_fee_percent and days < (res.cancel_free_days or 0) and pct_base:
        out.insert(0, {"label": f"Stornogebühr ({res.cancel_fee_percent} %)", "cents": round(pct_base * res.cancel_fee_percent / 100)})
    for item in cancel_items_of(b):
        if days < int(item.get("days") or 0) or not item.get("days"):
            out.append({"label": str(item.get("label", "Bei Absage")), "cents": int(item.get("cents") or 0)})
    return [x for x in out if x["cents"] > 0]


def cancel_fee(b: ResourceBooking) -> int:
    return sum(x["cents"] for x in cancel_fee_lines(b))


def can_self_cancel(b: ResourceBooking) -> bool:
    if b.pricing_basis in ("rules","native_rules"):
        from . import resource_cancellation
        try:
            snapshot=resource_cancellation.source_policy(b)
            return b.status in ACTIVE and b.starts_at>utcnow() and (
                snapshot["policy"]["self_cancel"] if snapshot else b.resource.self_cancel and b.status!="confirmed")
        except ValueError:
            return False
    return b.resource.self_cancel and b.status in ACTIVE and b.starts_at > utcnow()


def cancel(db, b: ResourceBooking, by: str, reason: str = "", staff: bool = False, waive_fee: bool = False, *, revision="",written_paths=None) -> str:
    """Stornieren. Bezahltes wird (abzüglich Gebühr) erstattet, Offenes storniert. Gibt einen Hinweistext zurück."""
    if b.status not in ACTIVE:
        return ""
    if b.pricing_basis in ("rules","native_rules"):
        from . import resource_cancellation
        try:
            with db.begin_nested():
                return resource_cancellation.cancel_reviewed(db,b,by,reason,revision,public=not staff,written_paths=written_paths)
        except ValueError as exc:
            return f"{str(exc) if staff else public_message(exc)} Die Buchung wurde nicht storniert."
    if has_deferred_rent(b):
        return "Die Absage einer Buchung mit noch nicht feststehender Eintrittsmiete ist gesondert zu klären; die Buchung wurde nicht storniert."
    if deferred_extras_of(b) and b.starts_at<=utcnow():
        return "Eine bereits begonnene Nutzung mit Istkosten muss gesondert abgewickelt werden; die Buchung wurde nicht storniert."
    fee_lines = [] if staff else cancel_fee_lines(b)
    fee = sum(x["cents"] for x in fee_lines)
    info = ""
    p = b.payment
    rent_total = b.total_cents - (b.deposit_cents if b.deposit_payment_id else 0)
    others = [m for m in db.scalars(select(ResourceBooking).where(ResourceBooking.payment_id == p.id,
                                                                  ResourceBooking.id != b.id))] if p is not None else []
    if p is not None:
        if p.status in ("paid", "partially_refunded"):
            back = (min(rent_total, p.amount_cents - p.refunded_cents) if others
                    else p.amount_cents - p.refunded_cents) - fee
            if back > 0:
                err = pay.refund(db, p, back, by, f"Stornierung {b.ref}", fire=False)
                info = f"Erstattet werden {pay.money(back)}." if not err else f"Erstattung bitte von Hand prüfen: {err}"
            if fee:
                info += f" Einbehalten: {pay.money(fee)} Stornogebühr."
        elif p.status in ("open", "pending"):
            pay.cancel(db, p, by, f"Buchung {b.ref} storniert", fire=False)
            rest = [m for m in others if m.status == "confirmed"]
            for m in others:
                m.payment_id = None
            if rest:   # die übrigen Teile der Sammelbuchung bekommen eine neue, kleinere Zahlung
                np = new_payment(db, rest)
                if np is not None:
                    pay.request_payment(db, np)
            if fee:
                fp = pay.create(db, kind="resource", subject_id=b.id, purpose=f"Stornogebühr {b.ref}",
                                lines=[{"label": x["label"], "unit_cents": x["cents"]} for x in fee_lines],
                                payer_name=b.name, payer_email=b.email, methods=b.resource.pay_methods,
                                cost_center=b.resource.cost_center, back_url=f"/r/b/{b.token}")
                b.payment_id = fp.id
                pay.request_payment(db, fp)
                info = f"Stornogebühr: {pay.money(fee)} (Zahlungsaufforderung folgt)."
    dp = b.deposit_payment
    if dp is not None:
        if dp.status in ("paid", "partially_refunded") and dp.method != "paypal":
            info += " Kaution bitte tatsächlich zurückzahlen und die Auszahlung separat bestätigen."
        elif dp.status in ("paid", "partially_refunded"):
            err = pay.refund(db, dp, dp.amount_cents - dp.refunded_cents, by, f"Stornierung {b.ref}", fire=False)
            info += " " + (err or "Kaution erstattet.")
        else:
            pay.cancel(db, dp, by, f"Buchung {b.ref} storniert", fire=False)
    b.status, b.cancelled_at = "cancelled", utcnow()
    _note(b, f"Storniert von {by}{': ' + reason if reason else ''}. {info}".strip())
    _mail(db, b, "res_cancelled", {"grund": reason, "erstattung": info})
    if not staff:
        _staff_mail(db, b, "Storniert durch die buchende Person")
    sync_dms(db, b)
    release(db, b)
    return info


class FormData(dict):
    """Eingaben wie aus einem Formular (mit getlist) – für Verschieben, Warteliste und Wiederholungen."""

    def getlist(self, key):
        v = self.get(key, [])
        return [str(x) for x in v] if isinstance(v, list) else ([] if v in (None, "") else [str(v)])


def form_data_of(b: ResourceBooking, shift_days: int = 0) -> FormData:
    """Eingaben, mit denen quote() dieselbe Buchung (optional um Tage verschoben) wieder berechnet."""
    s, e = to_local(b.starts_at) + timedelta(days=shift_days), to_local(b.ends_at) + timedelta(days=shift_days)
    data = FormData(mode=b.mode, tariff=str(b.tariff_id or ""), units=[str(i) for i in sorted(unit_ids(b) or [])],
                    title=b.title, organizer=b.organizer, persons=str(b.persons or ""))
    if b.mode == "day":
        data.update(date_from=s.date().isoformat(), date_to=(e - timedelta(seconds=1)).date().isoformat())
    elif b.mode == "block":
        span_ = (s.strftime("%H:%M"), e.strftime("%H:%M"))
        data.update(date=s.date().isoformat(), blocks=[str(x["id"]) for x in blocks(b.resource)
                                                        if span_[0] <= x["start"] and x["end"] <= span_[1]])
    else:
        data.update(date=s.date().isoformat(), time_from=s.strftime("%H:%M"), time_to=e.strftime("%H:%M"))
    for x in extras_of(b):
        data[f"extra_{x['id']}"] = str(x.get("qty", 1))
    return data


def change(db, b: ResourceBooking, res: Resource, q: dict, user: User, *, contact: dict | None = None,
           price_cents: int | None = None, notify_person: bool = True, reason: str = "") -> str:
    """Buchung ändern oder verschieben (Zeit, Ressource, Räume, Extras, Tarif, Preis, Kontakt).
    Gleicht die Zahlung aus: Offenes wird neu angefordert, zu viel Bezahltes erstattet, Mehrbetrag nachgefordert."""
    if b.status in INDIVIDUAL_STATES or b.pricing_basis=="individual":
        raise ValueError("Unbepreiste Anfragen können nicht als Buchung bearbeitet werden.")
    old_res, old_start, old_end, old_when = b.resource, b.starts_at, b.ends_at, when_text(b)
    old_total = b.total_cents
    old_deposit = b.deposit_cents
    # For a contact-only edit, preserve a recorded zero (and its cancellation
    # snapshot) without guessing whether it was calculated or staff-waived.
    # This never opts a zero booking into a newer tariff or creates a payment.
    keep_zero_snapshot = (
        contact is not None and price_cents is None and b.internal and old_total == old_deposit == 0
        and not (b.payment_id or b.deposit_payment_id or b.billed_payment_id)
        and b.resource_id == res.id and (b.mode, old_start, old_end) == (q["mode"], q["start"], q["end"])
        and (unit_ids(b) or set()) == (q["unit_ids"] or set())
        and b.tariff_id == (q["tariff"].id if q["tariff"] else None)
        and b.persons == q["persons"] and extras_of(b) == q["extras"]
    )
    b.resource_id, b.resource = res.id, res
    b.mode, b.starts_at, b.ends_at = q["mode"], q["start"], q["end"]
    b.unit_ids = ",".join(str(i) for i in sorted(q["unit_ids"])) if q["unit_ids"] else ""
    b.tariff_id, b.tariff_name = (q["tariff"].id, q["tariff"].name) if q["tariff"] else (None, "")
    b.extras_json = json.dumps(q["extras"], ensure_ascii=False)
    if not keep_zero_snapshot:
        lines = [ln for ln in q["lines"]] if not (b.internal and not old_total and price_cents is None) else []
        if price_cents is not None:
            deposit = sum(ln["cents"] for ln in lines if ln["kind"] == "deposit")
            lines = [{"label": f"{res.name}: {q['when']} (Preis festgelegt)", "qty": 1, "unit_cents": price_cents - deposit,
                      "cents": price_cents - deposit, "kind": "rent"}] + [ln for ln in lines if ln["kind"] == "deposit"]
        b.lines_json = json.dumps(lines, ensure_ascii=False)
        b.cancel_json = json.dumps(q.get("cancel_only", []) if lines and price_cents is None else [], ensure_ascii=False)
        b.total_cents = sum(ln["cents"] for ln in lines)
        b.deposit_cents = sum(ln["cents"] for ln in lines if ln["kind"] == "deposit")
    for key, value in (contact or {}).items():
        setattr(b, key, value)
    b.reminded_at = b.staff_reminded_at = None
    rent_old = old_total - (old_deposit if b.deposit_payment_id else 0)
    info = _rebalance(db, b, rent_old, user) if b.status == "confirmed" else ""
    if b.status == "confirmed" and b.deposit_payment and old_deposit != b.deposit_cents:
        dp = b.deposit_payment
        if dp.status == "open":
            pay.cancel(db, dp, user.name, "Kaution geändert", fire=False)
            b.deposit_payment_id = None
            # Existing rent payment must not suppress replacement of a separate deposit.
            old_payment_id = b.payment_id
            b.payment_id = None
            _new_deposit_payment(db, b)
            b.payment_id = old_payment_id
        else:
            info += " Kautionsbetrag geändert: vorhandene Kautionszahlung separat prüfen und ausgleichen."

    what = f"Geändert von {user.name}: {old_when}{' (' + old_res.name + ')' if old_res.id != res.id else ''} → {when_text(b)}"
    _note(b, f"{what}{' (' + res.name + ')' if old_res.id != res.id else ''}. {reason} {info}".strip())
    if notify_person and b.email and b.status in ACTIVE:
        _mail(db, b, "res_changed", {"vorher": old_when + (f" ({old_res.name})" if old_res.id != res.id else ""),
                                     "grund": reason, "erstattung": info}, attach_pdf=b.status == "confirmed")
    sync_dms(db, b, with_pdf=b.status == "confirmed")
    if (old_start, old_end, old_res.id) != (b.starts_at, b.ends_at, res.id):
        from . import res_wait
        res_wait.offer_next(db, old_res, old_start, old_end)
    return info


def _rebalance(db, b: ResourceBooking, old_total: int, user: User) -> str:
    p = b.payment
    total = b.total_cents - (b.deposit_cents if b.deposit_payment_id else 0)
    if b.billing == "monthly":
        return ""
    if p is None or p.status in ("cancelled", "expired"):
        if total > 0:
            np = new_payment(db, [b])
            if np is not None:
                pay.request_payment(db, np)
                return f"Neue Zahlungsaufforderung über {pay.money(total)}."
        return ""
    shared = [m for m in db.scalars(select(ResourceBooking).where(ResourceBooking.payment_id == p.id))]
    if p.status in ("open", "pending"):
        if total == old_total:
            return ""
        pay.cancel(db, p, user.name, f"Buchung {b.ref} geändert", fire=False)
        for m in shared:
            m.payment_id = None
        np = new_payment(db, [m for m in shared if m.status == "confirmed"])
        if np is not None:
            pay.request_payment(db, np)
            return f"Neue Zahlungsaufforderung über {pay.money(np.amount_cents)} (die bisherige ist storniert)."
        return "Die offene Zahlung ist storniert – es ist nichts mehr zu zahlen."
    if p.status in ("paid", "partially_refunded"):
        diff = total - old_total
        if diff < 0:
            err = pay.refund(db, p, min(-diff, p.amount_cents - p.refunded_cents), user.name, f"Änderung {b.ref}", fire=False)
            return err or f"{pay.money(-diff)} werden erstattet."
        if diff > 0:
            extra = pay.create(db, kind="resource", subject_id=b.id, purpose=f"Nachzahlung {b.ref} ({b.resource.name})",
                               lines=[{"label": f"Änderung der Buchung {b.ref}", "unit_cents": diff}], payer_name=b.name,
                               payer_email=b.email, methods=b.resource.pay_methods or "transfer",
                               cost_center=b.resource.cost_center, back_url=f"/r/b/{b.token}")
            pay.request_payment(db, extra)
            return f"Nachzahlung über {pay.money(diff)} angefordert ({extra.ref})."
    return ""


def payments_of(db, b: ResourceBooking) -> list:
    """Alle Zahlungen einer Buchung (Hauptzahlung, Nachzahlungen, Stornogebühr)."""
    from .db import Payment
    ids = {b.payment_id, b.deposit_payment_id} - {None}
    q = select(Payment).where(or_(Payment.id.in_(ids or [-1]), Payment.kind.in_(("resource", "resource_deposit")) & (Payment.subject_id == b.id)))
    result=list(db.scalars(q.order_by(Payment.created_at)))
    from . import resource_actual_costs
    for row in resource_actual_costs.records(b):
        p=resource_actual_costs.payment_for(db,b,row)
        if p is not None and p.kind!="resource_club_actual" and p not in result:
            result.append(p)
    from . import resource_cancellation
    p=resource_cancellation.payment_for(db,b)
    if p is not None and p not in result:result.append(p)
    return sorted(result,key=lambda p:p.created_at)


# --- Erinnerungen ------------------------------------------------------------------------------

def send_reminders() -> int:
    """Hintergrunddienst: Erinnerung an Buchende (z. B. Schlüsselabholung) und an Zuständige vor Beginn."""
    n = 0
    now = utcnow()
    with SessionLocal() as db:
        rows = db.scalars(select(ResourceBooking).where(
            ResourceBooking.status == "confirmed", ResourceBooking.starts_at > now,
            ResourceBooking.starts_at < now + timedelta(days=15),
            or_(ResourceBooking.reminded_at.is_(None), ResourceBooking.staff_reminded_at.is_(None)))).all()
        for b in rows:
            res = b.resource
            # wer erst kurz vorher bucht, braucht keine Erinnerung
            fresh = b.created_at > now - timedelta(hours=12)
            if b.reminded_at is None and res.remind_days and b.starts_at < now + timedelta(days=res.remind_days):
                b.reminded_at = now
                if b.email and not fresh and _mail(db, b, "res_reminder", {"hinweis": res.remind_text}):
                    n += 1
            if b.staff_reminded_at is None and res.remind_staff_days and b.starts_at < now + timedelta(days=res.remind_staff_days):
                b.staff_reminded_at = now
                n += _staff_mail(db, b, "Erinnerung: Beginn " + to_local(b.starts_at).strftime("%d.%m.%Y %H:%M")
                                 + (" – Übergabe vorbereiten" if b.email else ""))
                from . import caretakers
                n += caretakers.remind(db, b)
        db.commit()
    return n


def record_handover(db, b: ResourceBooking, actor: str, part: str, data, by_caretaker: bool = False) -> str:
    """Übergabe (Schlüssel, Zustand) und Abnahme (Schäden, Kaution zurück/einbehalten).
    Von Hausmeister:innen erfasst und an der Ressource „Kaution erst nach Freigabe“ eingestellt: die Kaution
    wartet auf die Freigabe der Verwaltung (release_deposit). Nach der Abnahme geht das Protokoll raus."""
    if b.status in NO_SETTLEMENT_STATES:
        raise ValueError("Offene Preisentwürfe und Angebote haben keine Übergabe oder Abnahme.")
    h = handover(b)
    from . import resource_deposit_settlement
    if part=="back" and resource_deposit_settlement.applies(b) and h.get("deposit_settlement"):
        raise ValueError("Die Kautionsabrechnung wurde bereits dokumentiert. Abweichungen bitte als gesonderten Nachweis am Vorgang erfassen.")
    entry = {"at": utcnow().isoformat(timespec="minutes"), "by": actor[:200], "caretaker": by_caretaker,
             "note": str(data.get("note", "")).strip()[:2000]}
    info = ""
    if part == "out":
        entry["keys"] = " ".join(str(data.get("keys", "")).split())[:200]
        h["out"] = entry
    else:
        entry["damages"] = str(data.get("damages", "")).strip()[:2000]
        raw_keep=str(data.get("keep","")).strip()
        keep=pay.parse_amount(raw_keep) if raw_keep else 0
        if resource_deposit_settlement.applies(b) and (keep is None or not 0<=keep<=b.deposit_cents):
            raise ValueError("Bitte einen eindeutigen Einbehalt zwischen 0 und der tatsächlichen Kaution angeben.")
        entry["keep_cents"] = min(keep or 0, b.deposit_cents)
        h["back"] = entry
        if b.deposit_cents and not h.get("deposit_done"):
            if resource_deposit_settlement.applies(b) or data.get("deposit_defer") == "1" or (by_caretaker and b.resource.deposit_release):
                h["deposit_pending"] = {"keep_cents": entry["keep_cents"], "by": actor[:200], "at": entry["at"]}
                info = "Kaution wartet auf die Freigabe durch die Verwaltung."
            else:
                h.pop("deposit_pending", None)
                info = _refund_deposit(db, b, h, entry["keep_cents"], actor)
    b.handover_json = json.dumps(h, ensure_ascii=False)
    who = f"{actor} (Hausmeister:in)" if by_caretaker else actor
    _note(b, ("Übergabe" if part == "out" else "Abnahme") + f" durch {who}. {info}".strip())
    if part == "back":
        if h.get("deposit_pending"):
            _staff_mail(db, b, f"Abnahme durch {actor} – Kaution zur Freigabe"
                        + (f" (Schäden: {entry['damages'][:200]})" if entry["damages"] else ""))
        send_protocol(db, b)
    else:
        sync_dms(db, b)
    return info


def _refund_deposit(db, b: ResourceBooking, h: dict, keep_cents: int, actor: str) -> str:
    from . import resource_payment_terms
    p = b.deposit_payment if resource_payment_terms.has_terms(b) else b.deposit_payment or b.payment
    if p is not None and not resource_payment_terms.claim_valid(db,p):return "Die belegte Kautionsforderung ist nicht eindeutig; bitte gesondert mit der Kasse klären."
    back = b.deposit_cents - keep_cents
    if back > 0 and p is not None and p.status in ("paid", "partially_refunded"):
        err = pay.refund(db, p, back, actor, f"Kaution {b.ref}" + (f", {pay.money(keep_cents)} einbehalten" if keep_cents else ""), fire=False)
        if err:
            return err
        h["deposit_done"] = True
        if keep_cents:
            pay.make_receipt(db, p, "retained", keep_cents, p.method, actor, f"Kaution {b.ref}", event=f"retained-{b.id}")
        return f"Kaution {pay.money(back)} erstattet."
    if p is None or p.status not in ("paid", "partially_refunded"):
        return "Kaution war nicht bezahlt – nichts zu erstatten."
    h["deposit_done"] = True
    if keep_cents:
        pay.make_receipt(db, p, "retained", keep_cents, p.method, actor, f"Kaution {b.ref}", event=f"retained-{b.id}")
    return f"Kaution vollständig einbehalten ({pay.money(keep_cents)})." if keep_cents else ""


def deposit_pending(b: ResourceBooking) -> dict | None:
    return handover(b).get("deposit_pending")


def release_deposit(db, b: ResourceBooking, user: User, keep_cents: int | None = None) -> str:
    """Freigabe der Kaution durch die Verwaltung (nach Abnahme durch Hausmeister:in), Einbehalt änderbar."""
    if b.status in NO_SETTLEMENT_STATES:
        raise ValueError("Offene Preisentwürfe und Angebote haben keine Kautionsfreigabe.")
    if b.pricing_basis in ("rules","native_rules"):
        raise ValueError("Bitte die belegte Kautionsabrechnung am Buchungsvorgang prüfen.")
    h = handover(b)
    pending = h.get("deposit_pending")
    if not pending or h.get("deposit_done"):
        return ""
    keep = min(max(0, keep_cents if keep_cents is not None else int(pending.get("keep_cents") or 0)), b.deposit_cents)
    info = _refund_deposit(db, b, h, keep, user.name)
    if h.get("deposit_done") or "nicht bezahlt" in info:
        h.pop("deposit_pending", None)
        h["deposit_released"] = {"by": user.name, "at": utcnow().isoformat(timespec="minutes"), "keep_cents": keep}
        if h.get("back"):
            h["back"]["keep_cents"] = keep
    b.handover_json = json.dumps(h, ensure_ascii=False)
    _note(b, f"Kaution freigegeben durch {user.name}. {info}".strip())
    sync_dms(db, b)
    return info


def protocol_pdf(db, b: ResourceBooking) -> bytes:
    """Übergabe- und Abnahmeprotokoll."""
    if b.status in NO_SETTLEMENT_STATES:
        raise ValueError("Offene Preisentwürfe und Angebote haben kein Übergabeprotokoll.")
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    from . import branding
    res, h = b.resource, handover(b)
    styles = getSampleStyleSheet()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm,
                            bottomMargin=18 * mm, title=f"Übergabeprotokoll {b.ref}")
    P = lambda t, s="Normal": Paragraph(escape(str(t)).replace("\n", "<br/>"), styles[s])  # noqa: E731

    def when(entry):
        try:
            return to_local(datetime.fromisoformat(entry["at"])).strftime("%d.%m.%Y, %H:%M Uhr")
        except (KeyError, TypeError, ValueError):
            return "–"

    def table(rows):
        t = Table([[P(a), P(c)] for a, c in rows], colWidths=[45 * mm, 125 * mm])
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#d0d5dd"))]))
        return t

    story = [P(branding.load()["name"]), P("Übergabe- und Abnahmeprotokoll", "Title"),
             table([["Buchung", b.ref], ["Ressource", res.name + (f" – {unit_label(res, unit_ids(b))}" if unit_ids(b) else "")],
                    ["Zeitraum", when_text(b)], ["Buchende Person", b.name + (f", {b.organizer}" if b.organizer else "")
                                                 + (f"\nTelefon {b.phone}" if b.phone else "")],
                    ["Anlass", (b.title or "–") + (f", {b.persons} Personen" if b.persons else "")]]),
             Spacer(1, 5 * mm)]
    out, back = h.get("out"), h.get("back")
    story.append(P("Übergabe", "Heading3"))
    story.append(table([["Zeitpunkt", when(out)], ["durch", out.get("by", "")], ["Schlüssel", out.get("keys") or "–"],
                        ["Zustand / Zählerstände", out.get("note") or "–"]]) if out else P("Keine Übergabe erfasst."))
    story.append(P("Abnahme / Rückgabe", "Heading3"))
    if back:
        rows = [["Zeitpunkt", when(back)], ["durch", back.get("by", "")], ["Schäden / Mängel", back.get("damages") or "keine"],
                ["Notiz", back.get("note") or "–"]]
        if b.deposit_cents:
            keep = int(back.get("keep_cents") or 0)
            state = ("Auszahlungsstand wird abgeglichen" if h.get("deposit_pending") and h.get("deposit_settlement")
                     else "wartet auf Freigabe durch die Verwaltung" if h.get("deposit_pending")
                     else "abgerechnet" if h.get("deposit_done") and b.pricing_basis in ("rules","native_rules")
                     else "erstattet" if h.get("deposit_done") else "–")
            prefix="Vorschlag: " if h.get("deposit_pending") and b.pricing_basis in ("rules","native_rules") else ""
            rows.append(["Kaution", f"{pay.money(b.deposit_cents)} · {prefix}einbehalten {pay.money(keep)} · "
                                    f"zurück {pay.money(b.deposit_cents - keep)} ({state})"])
        story.append(table(rows))
    else:
        story.append(P("Noch keine Abnahme erfasst."))
    story += [Spacer(1, 6 * mm), P(f"Erstellt am {to_local(utcnow()).strftime('%d.%m.%Y %H:%M')} · {manage_link(b)}")]
    doc.build(story)
    return buf.getvalue()


def send_protocol(db, b: ResourceBooking) -> int:
    """Protokoll nach der Abnahme: an Buchende und Verwaltung (je nach Einstellung der Ressource) und in die Ablage."""
    import base64
    res, n = b.resource, 0
    data = protocol_pdf(db, b)
    att = [{"filename": f"Protokoll-{b.ref}.pdf", "mime": "application/pdf", "content_b64": base64.b64encode(data).decode("ascii")}]
    if res.protocol_to_booker and b.email:
        subject, body = mailtpl.render(db, "res_protocol", _values(db, b))
        n += notify.enqueue(db, b.email, subject, body, "res_protocol", attachments=att)
    if res.protocol_to_staff:
        for addr in staff_addresses(db, res):
            subject, body = mailtpl.render(db, "res_staff", _values(db, b, {
                "ereignis": "Abnahmeprotokoll", "verwalten_link": f"{settings.portal_base_url}/resources/bookings/{b.id}",
                "kontakt": f"{b.name} <{b.email}>{', ' + b.phone if b.phone else ''}"}))
            n += notify.enqueue(db, addr, subject, body, "res_staff", attachments=att)
    record = sync_dms(db, b)
    if record is not None:
        from . import dms
        db.flush()
        dms._store(record, f"Übergabeprotokoll {b.ref}.pdf", data, "dokument", "Ressourcenbuchung", "nach der Abnahme",
                   "application/pdf")
    return n


def on_payment(db, p, event: str) -> None:
    bookings = db.scalars(select(ResourceBooking).where(ResourceBooking.payment_id == p.id)).all()
    if event == "paid":
        for b in bookings:
            _note(b, f"Zahlung {p.ref} eingegangen ({pay.METHODS.get(p.method, ('',))[0]}).")
            sync_dms(db, b)
    elif event == "refunded":
        from . import resource_cancellation
        for b in bookings:
            if resource_cancellation.decision_of(b):
                sync_dms(db,b,existing_only=True)
    elif event == "overdue":
        # A missed payment deadline is not itself a source-defined termination
        # of a confirmed rule booking. Keep the claim and reservation intact;
        # the responsible administration must review the separate cancellation basis.
        rule_due=[b for b in bookings if b.status=="confirmed" and b.pricing_basis in ("rules","native_rules")]
        for b in rule_due:
            _note(b, f"Zahlfrist der Forderung {p.ref} abgelaufen. Belegte Buchung bleibt bestehen; zuständige Verwaltung prüft das weitere Vorgehen.")
            _staff_mail(db,b,"Zahlfrist abgelaufen – Entscheidung erforderlich")
        # Mixed payment groups are not normally made by the exact-rule paths,
        # but must never cancel a common claim or release a linked booking.
        if rule_due:return
        # Rechnungen für Vereine lassen die Reservierung nicht verfallen – die Verwaltung mahnt selbst.
        due = [b for b in bookings if b.status == "confirmed" and b.billing != "invoice"
               and b.starts_at > utcnow() - timedelta(days=1)]
        if not due:
            return
        pay.cancel(db, p, "Portal", "Zahlfrist abgelaufen", fire=False)
        for b in due:
            b.status = "expired"
            _note(b, "Zahlfrist abgelaufen – Reservierung verfallen.")
            _staff_mail(db, b, "Nicht bezahlt – Reservierung verfallen")
            sync_dms(db, b)
            release(db, b)
        _mail_many(db, due, "res_expired")


def _can_manage_payment(db, user, p) -> bool:
    b = db.get(ResourceBooking, p.subject_id) if p.subject_id else None
    return b is not None and level(db, user, b.resource) >= 3


def on_deposit_payment(db, p, event):
    b = db.get(ResourceBooking, p.subject_id) if p.subject_id else None
    if b:
        _note(b, f"Kaution {p.ref}: {pay.STATUSES.get(p.status, (p.status,))[0]} ({pay.METHODS.get(p.method, ('',))[0]}).")
        if event == "refunded":
            h=handover(b)
            from . import resource_deposit_settlement
            if resource_deposit_settlement.applies(b) and h.get("deposit_settlement"):
                resource_deposit_settlement.complete(db,b,p)
            elif p.status=="refunded":
                h["deposit_done"]=True
                b.handover_json=json.dumps(h,ensure_ascii=False)
        sync_dms(db, b)


pay.register("resource_deposit", event=on_deposit_payment, can_manage=_can_manage_payment,
             link=lambda p: f"/resources/bookings/{p.subject_id}")

pay.register("resource", event=on_payment, can_manage=_can_manage_payment,
             link=lambda p: f"/resources/bookings/{p.subject_id}")

def on_actual_payment(db,p,event):
    from . import resource_actual_costs
    b=resource_actual_costs.related_booking(db,p)
    if b is not None and event in ("paid","refunded","cancelled"):
        _note(b,f"Istkostenforderung {p.ref}: {pay.STATUSES.get(p.status,(p.status,))[0]}.")
        sync_dms(db,b,existing_only=True)


def _can_manage_actual(db,user,p):
    from . import resource_actual_costs
    b=resource_actual_costs.related_booking(db,p)
    return b is not None and level(db,user,b.resource)>=3


pay.register("resource_actual",event=on_actual_payment,can_manage=_can_manage_actual,
             link=lambda p:f"/resources/bookings/{p.subject_id}")

def on_cancellation_payment(db,p,event):
    from . import resource_cancellation
    b=resource_cancellation.related_booking(db,p)
    if b is not None and event in ("paid","refunded","cancelled"):
        _note(b,f"Absagegebühr {p.ref}: {pay.STATUSES.get(p.status,(p.status,))[0]}.")
        sync_dms(db,b,existing_only=True)


def _can_manage_cancellation(db,user,p):
    from . import resource_cancellation
    b=resource_cancellation.related_booking(db,p)
    return b is not None and level(db,user,b.resource)>=3


pay.register("resource_cancellation",event=on_cancellation_payment,can_manage=_can_manage_cancellation,
             link=lambda p:f"/resources/bookings/{p.subject_id}")




def expire_unconfirmed() -> int:
    """Hintergrunddienst: nicht bestätigte Buchungen nach 24 Stunden verfallen lassen."""
    from .resource_individual_requests import expire_inquiries
    n = 0
    with SessionLocal() as db:
        connection = db.connection()
        if connection.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        n += expire_inquiries(db, utcnow())
        for b in db.scalars(select(ResourceBooking).where(
                ResourceBooking.status == "unconfirmed",
                ResourceBooking.created_at < utcnow() - timedelta(hours=UNCONFIRMED_HOURS))):
            b.status = "expired"
            _note(b, "E-Mail-Adresse nicht innerhalb von 24 Stunden bestätigt.")
            release(db, b)
            n += 1
        db.commit()
    return n


# --- Ablage (DMS) ------------------------------------------------------------------------------

def sync_dms(db, b: ResourceBooking, with_pdf: bool = False, *, existing_only: bool = False):
    from . import dms
    from .db import DmsArea, DmsRecord, Payment
    if b.status in NO_SETTLEMENT_STATES or b.pricing_basis=="individual" or (b.internal and not b.email and not existing_only) or not dms.enabled(db):
        return None
    res = b.resource
    record = db.scalar(select(DmsRecord).where(DmsRecord.booking_id == b.id))
    if record is None:
        if existing_only or b.status == "unconfirmed":
            return None
        area_id = res.dms_area_id if res.dms_area_id and db.get(DmsArea, res.dms_area_id) else dms.unsorted(db).id
        record = DmsRecord(area_id=area_id, kind="buchung", booking_id=b.id, received_at=b.created_at,
                           created_by="Ressourcenbuchung")
        db.add(record)
    record.title = f"Buchung {res.name}: {b.title}"[:300]
    record.ref_no, record.form_title = b.ref, f"Buchung {res.name}"[:255]
    record.applicant, record.applicant_email = b.name, b.email
    record.status = STATUSES[b.status][0][:16]
    record.street, record.zip, record.city = b.street, b.zip, b.city
    record.lat, record.lon = res.lat, res.lon
    record.note = f"{when_text(b)} · {unit_label(res, unit_ids(b)) or res.name} · {pay.money(b.total_cents)}"
    if b.periodic_agreement_id:record.note+=" · Vertragsgebühr separat"
    if open_actual_extras(b):
        record.note += " (feststehender Betrag) · Istkosten noch offen"
    record.text = " ".join([b.ref, res.name, b.title, b.organizer, b.name, b.email, b.street, b.zip, b.city,
                            when_text(b), b.note or ""]).lower()
    if b.status in ("rejected", "cancelled", "expired"):
        record.closed_at = b.cancelled_at or b.decided_at or utcnow()
        if b.status=="cancelled":
            from . import resource_cancellation
            decision=resource_cancellation.decision_of(b)
            if decision:
                record.note+=f" · Absagegebühr: {pay.money(decision['draft']['fee_cents'])}"
                fee_payment=resource_cancellation.payment_for(db,b)
                refunds=resource_cancellation.refunds_for_view(db,b)
                if (decision["draft"].get("new_due_cents",decision["draft"]["fee_cents"]) and
                        (fee_payment is None or fee_payment.status!="paid")
                        or any(refund["remaining"] is None or refund["remaining"]>0 for refund in refunds)):
                    record.closed_at=None;record.retention_until=None
                elif record.closed_at:
                    from .db import PaymentRefund
                    completed=[record.closed_at,datetime.fromisoformat(decision["at"])]
                    if fee_payment and fee_payment.paid_at:completed.append(fee_payment.paid_at)
                    if refunds:
                        for refund in db.scalars(select(PaymentRefund).where(PaymentRefund.payment_id.in_([r["payment_id"] for r in refunds]),
                                                                            PaymentRefund.status=="completed")):
                            if refund.occurred_at or refund.completed_at:completed.append(refund.occurred_at or refund.completed_at)
                    record.closed_at=max(completed)
    elif b.status == "confirmed":
        from . import resource_actual_costs
        actual_records=resource_actual_costs.records(b)
        record.closed_at = None if open_actual_extras(b) or resource_actual_costs.pending_monthly(b) else max([b.ends_at]+[datetime.fromisoformat(x.get("monthly_billed",{}).get("at",x["at"])) for x in actual_records])
        if actual_records:
            record.note += f" · Istkosten separat festgesetzt: {pay.money(sum(x['amount_cents'] for x in actual_records))}"
        if resource_actual_costs.pending_monthly(b):record.note+=" · Sammelzusatzrechnung noch offen"
        if open_actual_extras(b) or resource_actual_costs.pending_monthly(b):
            record.retention_until=None
        from . import resource_payment_terms
        if b.pricing_basis in ("rules","native_rules") and b.deposit_cents and not handover(b).get("deposit_done") and not resource_payment_terms.has_terms(b):
            record.closed_at=None;record.retention_until=None
            record.note+=" · Kautionsabrechnung noch offen"
        if resource_payment_terms.has_terms(b):
            term_rows,_=resource_payment_terms.rows_for_view(db,b)
            terms_pending=(resource_payment_terms.view_error(db,b,term_rows)) or any(not row["documented"] or row["status"] not in ("paid","partially_refunded","refunded") for row in term_rows)
            deposit_pending=bool(b.deposit_cents and not handover(b).get("deposit_done"))
            monthly_pending=False
            monthly_payment=None
            if b.billing=="monthly" and b.total_cents>b.deposit_cents:
                monthly_payment=db.get(Payment,b.billed_payment_id) if b.billed_payment_id else None
                monthly_pending=not (monthly_payment and monthly_payment.kind=="resource_club" and monthly_payment.subject_id==b.club_id and monthly_payment.status in ("paid","partially_refunded","refunded"))
            if terms_pending or deposit_pending or monthly_pending:
                record.closed_at=None;record.retention_until=None
                if terms_pending:record.note+=" · Fälligkeit oder Zahlungsforderung noch offen"
                if deposit_pending:record.note+=" · Kautionsabrechnung noch offen"
                if monthly_pending:record.note+=" · Monatliche Sammelrechnung noch offen"
            elif record.closed_at:
                completed=[record.closed_at]+[p.paid_at for p in (b.payment,b.deposit_payment,monthly_payment) if p is not None and p.paid_at is not None]
                record.closed_at=max(completed)
    if record.closed_at:
        by_id = {a.id: a for a in dms.areas(db)}
        area = by_id.get(record.area_id)
        record.retention_until = dms.retention_date(record.closed_at, dms.retention_years(area, by_id)) if area else None
    if not existing_only and record.person_id is None:
        record.person = dms.match_person(db, b.name, b.email, b.street, b.zip, b.city, phone=b.phone)
        db.flush()
        b.person_id = record.person_id
    if with_pdf:
        db.flush()
        dms._store(record, f"Buchungsbestätigung {b.ref}.pdf", confirmation_pdf(db, b), "dokument", "Ressourcenbuchung",
                   "bei Bestätigung", "application/pdf")
    record.updated_at = utcnow()
    return record


# --- PDF ---------------------------------------------------------------------------------------

def confirmation_pdf(db, b: ResourceBooking) -> bytes:
    if b.status in INDIVIDUAL_STATES or b.pricing_basis=="individual":
        raise ValueError("Für eine Preisanfrage liegt noch keine Buchungsbestätigung vor.")
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    from . import branding
    res = b.resource
    styles = getSampleStyleSheet()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm,
                            bottomMargin=18 * mm, title=f"Buchung {b.ref}")
    P = lambda t, s="Normal": Paragraph(escape(str(t)).replace("\n", "<br/>"), styles[s])  # noqa: E731
    title = "Buchungsbestätigung" if b.status == "confirmed" else f"Buchung ({STATUSES[b.status][0]})"
    story = [P(branding.load()["name"]), P(title, "Title"),
             P(f"{b.name}" + (f"\n{b.organizer}" if b.organizer else "") + (f"\n{b.street}\n{b.zip} {b.city}" if b.street else ""))]
    meta = [["Buchungsnummer", b.ref], ["Ressource", res.name + (f" – {unit_label(res, unit_ids(b))}" if res.parts else "")],
            ["Zeitraum", when_text(b)], ["Anlass", b.title or "–"]]
    if res.location:
        meta.append(["Ort", res.location])
    if b.persons:
        meta.append(["Personen", str(b.persons)])
    if b.tariff_name:
        meta.append(["Tarif", b.tariff_name])
    t = Table(meta, colWidths=[40 * mm, 130 * mm])
    t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 9), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("TEXTCOLOR", (0, 0), (0, -1), colors.grey)]))
    story += [Spacer(1, 4 * mm), t, Spacer(1, 6 * mm)]
    people=_json(b.person_evidence_json,{})
    event=_json(b.event_price_evidence_json,{})
    if people:
        story.append(P("Geprüfte Teilnehmerzahlen","Heading4"))
        for cat in people.get("counts",[]):
            story.append(P(f'{cat["label"]}: {cat["count"]} · {cat["source_locator"]}'))
        story.append(P(f'Gesamtbelegung: {people["total"]} Personen'))
    if event.get("minimum_rule"):
        m=event["minimum_rule"]
        story.append(P(f'Belegter Mindestbetrag {pay.money(m["amount_cents"])} · {m["source_locator"]}. Berechnung vor Mindestbetrag {pay.money(event["base_cents"])}; zusätzlicher Betrag {pay.money(event["minimum_adjustment"])}.'))
    pending=open_actual_extras(b)
    rows = [["Posten", "Betrag"]] + [[Paragraph(escape(ln["label"]), styles["Normal"]), pay.money(ln["cents"])]
                                      for ln in lines_of(b) if not ln.get("deferred_rent")] + [[Paragraph(escape(deferred_extra_text(row)),styles["Normal"]),"noch offen"]
                                      for row in pending] + [["Zusätzlicher Buchungsbetrag (Vertragsgebühr separat)" if b.periodic_agreement_id else "Feststehender Betrag" if pending else "Summe", pay.money(b.total_cents)]]
    t = Table(rows, colWidths=[140 * mm, 30 * mm])
    t.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 9), ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                           ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                           ("LINEBELOW", (0, 0), (-1, -2), 0.25, colors.lightgrey), ("LINEABOVE", (0, -1), (-1, -1), 0.8, colors.black)]))
    story.append(t)
    if day_window_source_label(b):story.append(P(day_window_source_label(b)))
    from . import resource_payment_terms
    terms_rows,condition=resource_payment_terms.rows_for_view(db,b)
    if terms_rows:
        story.append(P("Belegte Fälligkeit","Heading4"))
        for row in terms_rows:
            date_label=to_local(row["due_at"]).strftime("%d.%m.%Y %H:%M Uhr") if row["due_at"] else "Fälligkeit/Forderung noch nicht dokumentiert"
            story.append(P(f'{row["label"]}: {row["rule"]} · {date_label}'))
    if condition:story.append(P("Wirksamkeit der Überlassung setzt gemäß belegter Regel die Kautionszahlung voraus."))
    labels=extra_source_labels(b)
    if labels:
        story.append(P("Belegte Zusatzleistungsregeln","Heading4"))
        story.extend(P(label) for label in labels)
    from . import resource_actual_costs
    actual_records=resource_actual_costs.records(b)
    if actual_records:
        names={row["extra_id"]:row["name"] for row in deferred_extras_of(b)}
        story += [Spacer(1,4*mm),P("Separat festgesetzte Istkosten","Heading4")]
        for entry in actual_records:
            story.append(P(f"{names.get(entry['extra_id'],'Istkosten')}: {pay.money(entry['amount_cents'])}"
                           + ((" · Sammelzusatzrechnung im Vereinsbereich" if entry["payment_id"] else " · zur Sammelzusatzrechnung vorgemerkt") if entry["assessment"].get("collection")=="monthly" else f" · Zahlungsreferenz {entry['payment_ref']}" if entry["payment_ref"] else " · nachgewiesener Nullbetrag")))
    from . import resource_cancellation
    cancellation=resource_cancellation.decision_of(b)
    if cancellation:
        story += [Spacer(1,4*mm),P("Gesonderte Absagefestsetzung","Heading4"),
                  P(f"Absagegebühr: {pay.money(cancellation['draft']['fee_cents'])}")]
        if cancellation["payment_ref"]:
            story.append(P(f"Zahlungsreferenz {cancellation['payment_ref']} · fällig {cancellation['draft']['due_date']}"))
    p = b.payment
    if p is not None:
        cfg = get_settings(db)
        state = pay.STATUSES.get(p.status, (p.status,))[0]
        txt = f"Zahlung {p.ref}: {state}."
        if p.status in ("open", "pending"):
            txt += f" Bitte bis {to_local(p.due_at):%d.%m.%Y} bezahlen: {pay.link(p)}" if p.due_at else f" {pay.link(p)}"
            if pay.transfer_ready(cfg) and "transfer" in (p.methods or ""):
                txt += f"\nÜberweisung an {cfg.get('pay_recipient', '')}, IBAN {cfg.get('pay_iban')}, Verwendungszweck {p.ref}."
        story += [Spacer(1, 4 * mm), P(txt)]
    story += [Spacer(1, 4 * mm), P("Stornierung: " + cancel_rules_for_booking(b))]
    refs = legal_refs(db, res, base=settings.portal_base_url.rstrip("/") + "/recht")
    if refs:
        story += [Spacer(1, 3 * mm), P("Es gelten in der jeweils gültigen Fassung:", "Heading4")]
        story += [P(f"{r['role_label']}: {r['title']}{', ' + r['para'] if r['para'] else ''} – {r['url']}") for r in refs]
    if res.terms_text:
        story += [Spacer(1, 3 * mm), P("Nutzungsbedingungen:", "Heading4"), P(res.terms_text[:4000])]
    story += [Spacer(1, 6 * mm), P(f"Ihre Buchung online: {manage_link(b)}")]
    doc.build(story)
    return buf.getvalue()


# --- Kalender (Portal, Web-Ansicht, iCal) ----------------------------------------------------

def calendar_events(db, resources: list[Resource], start: datetime, end: datetime, detail: str,
                    tentative: bool = True, staff_links: bool = False) -> list[dict]:
    """detail: busy | title | full"""
    by_id = {r.id: r for r in resources}
    if not by_id:
        return []
    states = ("requested", "confirmed") if tentative else ("confirmed",)
    out = []
    q = select(ResourceBooking).where(ResourceBooking.resource_id.in_(by_id), ResourceBooking.status.in_(states),
                                      ResourceBooking.starts_at < end, ResourceBooking.ends_at > start)
    for b in db.scalars(q.order_by(ResourceBooking.starts_at)):
        res = by_id[b.resource_id]
        units = unit_label(res, unit_ids(b))
        prefix = " · ".join(x for x in ((res.name if len(by_id) > 1 else ""), (units if res.parts else "")) if x)
        if detail == "busy":
            title = "belegt" if b.status == "confirmed" else "vorgemerkt"
        else:
            title = b.title or "belegt"
            if b.organizer:
                title += f" ({b.organizer})"
        if prefix:
            title = f"{prefix}: {title}".lstrip(": ")
        ev = {"id": b.id, "title": title, "start": b.starts_at, "end": b.ends_at, "allDay": is_all_day(b),
              "tentative": b.status != "confirmed", "resource": res.name, "units": units, "ref": b.ref}
        if detail == "full":
            ev["description"] = "\n".join(x for x in (
                f"Buchung {b.ref}", f"{b.name}" + (f", {b.organizer}" if b.organizer else ""), b.phone, b.email,
                f"{b.street}, {b.zip} {b.city}".strip(", "), f"Personen: {b.persons}" if b.persons else "",
                ("Zusatzleistungen: " + ", ".join(f"{e['qty']}× {e['name']}" for e in extras_of(b))) if extras_of(b) else "",
            ) if x)
        if staff_links:
            ev["url"] = f"/resources/bookings/{b.id}"
        out.append(ev)
    for c in db.scalars(select(ResourceClosure).where(ResourceClosure.resource_id.in_(by_id),
                                                      ResourceClosure.starts_at < end, ResourceClosure.ends_at > start)):
        out.append({"id": f"c{c.id}", "title": f"gesperrt{': ' + c.reason if c.reason and detail != 'busy' else ''}",
                    "start": c.starts_at, "end": c.ends_at, "allDay": False, "closure": True, "tentative": False,
                    "resource": by_id[c.resource_id].name, "units": "", "ref": ""})
    return out


def fc_events(events: list[dict]) -> list[dict]:
    """Für FullCalendar (lokale Zeit, ISO)."""
    out = []
    for e in events:
        s, en = to_local(e["start"]), to_local(e["end"])
        item = {"id": str(e["id"]), "title": e["title"], "allDay": e["allDay"],
                "start": s.date().isoformat() if e["allDay"] else s.isoformat(timespec="minutes"),
                "end": en.date().isoformat() if e["allDay"] else en.isoformat(timespec="minutes"),
                "classNames": ["res-ev"] + (["res-tentative"] if e.get("tentative") else []) + (["res-closure"] if e.get("closure") else [])}
        if e.get("url"):
            item["url"] = e["url"]
        if e.get("description"):
            item["extendedProps"] = {"description": e["description"]}
        out.append(item)
    return out


def ics(events: list[dict], name: str) -> bytes:
    from . import ics as calendar_ics
    host = settings.portal_base_url.split("//",1)[-1].split("/")[0]
    items=[]
    for e in events:
        item={"uid":f"res-{e['id']}@{host}","summary":e["title"],"status":"TENTATIVE" if e.get("tentative") else "CONFIRMED","transp":"OPAQUE","location":e["resource"]+(f" – {e['units']}" if e.get("units") else "")}
        for key,prop in [("start","dtstart"),("end","dtend")]:
            item[prop]=to_local(e[key]).date() if e["allDay"] else e[key].replace(tzinfo=timezone.utc)
        if e.get("description"):item["description"]=e["description"]
        items.append(item)
    return calendar_ics.feed(items,name,prodid="-//jitsii-speechmind//Ressourcen//DE",refresh="PT1H")


def money_input(cents: int | None) -> str:
    return f"{(cents or 0) / 100:.2f}".replace(".", ",") if cents else ""


def parse_cents(value) -> int:
    return pay.parse_amount(value) or 0


def users_in_groups(db, group_id: int) -> list[User]:
    g = db.get(Group, group_id)
    return list(g.members) if g else []


def booking_counts(db, res_ids: list[int]) -> dict:
    now = utcnow()
    if not res_ids:
        return {"requested": [], "today_out": [], "today_back": [], "unpaid": 0}
    today = to_local(now).date()
    day_start, day_end = _utc(datetime.combine(today, time())), _utc(datetime.combine(today + timedelta(days=1), time()))
    base = select(ResourceBooking).where(ResourceBooking.resource_id.in_(res_ids))
    requested = db.scalars(base.where(ResourceBooking.status == "requested").order_by(ResourceBooking.starts_at)).all()
    out = db.scalars(base.where(ResourceBooking.status == "confirmed", ResourceBooking.starts_at >= day_start,
                                ResourceBooking.starts_at < day_end)).all()
    back = db.scalars(base.where(ResourceBooking.status == "confirmed", ResourceBooking.ends_at > day_start,
                                 ResourceBooking.ends_at <= day_end)).all()
    from .db import Payment
    unpaid = db.scalar(select(func.count(ResourceBooking.id)).join(Payment, Payment.id == ResourceBooking.payment_id).where(
        ResourceBooking.resource_id.in_(res_ids), ResourceBooking.status == "confirmed",
        Payment.status.in_(("open", "pending")))) or 0
    return {"requested": requested, "today_out": out, "today_back": back, "unpaid": unpaid}


# --- Aufgaben für „Meine Aufgaben“ -------------------------------------------------------------

TASK_KINDS = {
    "request": ("Anfrage entscheiden", "fa-hourglass-half", "warning"),
    "deposit": ("Kaution freigeben", "fa-hand-holding-dollar", "info"),
    "handover": ("Übergabe", "fa-key", "primary"),
    "return": ("Abnahme / Kaution offen", "fa-rotate-left", "secondary"),
    "payment": ("Zahlung überfällig", "fa-euro-sign", "danger"),
}


def booking_tasks(db, user: User) -> list[dict]:
    """Offene Arbeit an Buchungen der Ressourcen, die die Person verwaltet (Stufe ≥ 3): Anfragen,
    Kautionsfreigaben, Übergaben heute/morgen, fehlende Abnahmen mit Kaution, überfällige Zahlungen.
    Die Logik bleibt in der Buchung – hier wird nur gesammelt und verlinkt."""
    ids = [r.id for r, lvl in visible(db, user) if lvl >= 3]
    if not ids:
        return []
    now = utcnow()
    today = to_local(now).date()
    soon = _utc(datetime.combine(today + timedelta(days=2), time()))
    base = select(ResourceBooking).where(ResourceBooking.resource_id.in_(ids))
    out = []

    def add(kind, b, due=None, note=""):
        label, icon, color = TASK_KINDS[kind]
        out.append({"kind": kind, "label": label, "icon": icon, "color": color, "booking": b, "due": due, "note": note,
                    "late": bool(due and due < now), "href": f"/resources/bookings/{b.id}" + ("#uebergabe" if kind in ("deposit", "handover", "return") else "")})

    for b in db.scalars(base.where(ResourceBooking.status == "requested")):
        add("request", b, b.starts_at - timedelta(hours=b.resource.min_notice_hours or 0), f"eingegangen {to_local(b.created_at).strftime('%d.%m.%Y')}")
    confirmed = base.where(ResourceBooking.status == "confirmed")
    for b in db.scalars(confirmed.where(ResourceBooking.handover_json.like('%deposit_pending%'))):
        pend = deposit_pending(b)
        if pend:
            add("deposit", b, None, f"Abnahme durch {pend.get('by', '')}, Vorschlag {pay.money(pend.get('keep_cents', 0))} einbehalten")
    for b in db.scalars(confirmed.where(ResourceBooking.starts_at >= now - timedelta(hours=2), ResourceBooking.starts_at < soon,
                                        ResourceBooking.internal.is_(False))):
        if not handover(b).get("out"):
            add("handover", b, b.starts_at, "heute" if to_local(b.starts_at).date() == today else "morgen")
    for b in db.scalars(confirmed.where(ResourceBooking.ends_at < now, ResourceBooking.ends_at > now - timedelta(days=30),
                                        ResourceBooking.deposit_cents > 0)):
        h = handover(b)
        if not h.get("back") and not h.get("deposit_done"):
            add("return", b, b.ends_at + timedelta(days=3), f"Kaution {pay.money(b.deposit_cents)} noch nicht abgerechnet")
    from .db import Payment
    for b, p in db.execute(select(ResourceBooking, Payment).join(Payment, Payment.id == ResourceBooking.payment_id).where(
            ResourceBooking.resource_id.in_(ids), ResourceBooking.status == "confirmed", Payment.status.in_(("open", "pending")),
            Payment.due_at.is_not(None), Payment.due_at < now)):
        add("payment", b, p.due_at, f"{pay.money(p.amount_cents)} · {p.ref}")
    far = datetime(9999, 1, 1)
    return sorted(out, key=lambda t: (not t["late"], t["due"] or far))


def booking_task_count(db, user: User) -> int:
    return sum(1 for t in booking_tasks(db, user) if t["kind"] in ("request", "deposit", "payment") or t["late"])


def ceil_div(a: int, b: int) -> int:
    return math.ceil(a / b) if b else 0
