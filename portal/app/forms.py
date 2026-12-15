"""Formularserver: Aufbau, Prüfung der Antworten, Auswertung, Export und Benachrichtigungen.

Ein Formular ist eine Liste von Elementen (JSON). Fragetypen wie in Nextcloud Forms:
kurze Antwort (Text, E-Mail, Telefon, Zahl, eigenes Muster), langer Text, Einfachauswahl,
Mehrfachauswahl, Auswahlliste, Datum, Uhrzeit, Datum mit Uhrzeit, lineare Skala, Farbe und
Datei-Upload. Dazu Gliederungselemente: Überschrift, Zwischenüberschrift, Hinweistext,
Trennlinie und Seitenumbruch (mehrseitige Formulare).

Antworten werden je Frage unter ihrer ID gespeichert, Auswahlen als Text der Option. So bleiben
alte Antworten lesbar, wenn das Formular später geändert wird.
"""

import io
import json
import math
import re
import secrets
import shutil
from collections import Counter
from datetime import date, datetime, time as dtime
from pathlib import Path

import regex
from sqlalchemy import or_, select

from . import form_fields, form_validation, csvsafe, links, mailtpl, notify
from .form_validation import constraints as validation_constraints, hint as validation_hint
from .config import settings
from .db import Form, FormInvite, FormResponse, FormShare, Group, GroupMember, User, get_settings, to_local, utcnow
from .planning import EMAIL_RE
from .security import new_link_token

# Typ: (Bezeichnung, Icon, ist eine Frage)
TYPES = {
    "short": ("Kurze Antwort", "fa-font", True),
    "long": ("Langer Text", "fa-align-left", True),
    "radio": ("Einfachauswahl", "fa-circle-dot", True),
    "checkbox": ("Mehrfachauswahl", "fa-square-check", True),
    "dropdown": ("Auswahlliste", "fa-square-caret-down", True),
    "date": ("Datum", "fa-calendar", True),
    "time": ("Uhrzeit", "fa-clock", True),
    "datetime": ("Datum und Uhrzeit", "fa-calendar-days", True),
    "scale": ("Lineare Skala", "fa-sliders", True),
    "color": ("Farbe", "fa-palette", True),
    "file": ("Datei-Upload", "fa-paperclip", True),
    "geo": ("Ort in der Karte (Punkt, Linie, Fläche)", "fa-location-dot", True),
    "address": ("Adresse / PLZ und Ort", "fa-house", True),
    "block": ("Datenblock", "fa-cubes", False),
    "heading": ("Überschrift", "fa-heading", False),
    "subheading": ("Zwischenüberschrift", "fa-text-height", False),
    "text": ("Hinweistext", "fa-paragraph", False),
    "divider": ("Trennlinie", "fa-minus", False),
    "pagebreak": ("Neue Seite", "fa-file-circle-plus", False),
}
TYPES.update(form_fields.TYPES)
SUBTYPES = {"text": "Text", "email": "E-Mail-Adresse", "phone": "Telefonnummer", "number": "Zahl", "url": "Internetadresse (URL)",
            "regex": "Eigenes Muster (regulärer Ausdruck)"}
CHOICE_TYPES = {"radio", "checkbox", "dropdown"}
GEOMETRIES = {"point": "Punkt", "line": "Linie", "polygon": "Fläche"}
HIDDEN_TYPES = {"datetime", "block"}   # „block“ kommt über die eigene Palette „Datenblöcke“   # nur noch für ältere Formulare; neu: „Datum“ mit Option „mit Uhrzeit“
OTHER = "__other__"
MAX_FILE_MB = 20
PHONE_RE = re.compile(r"^\+?[0-9 ()/\-.]{3,30}$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
EXT_RE = re.compile(r"^[a-z0-9]{1,10}$")


def _str(value, limit: int) -> str:
    return str(value or "").replace("\r\n", "\n").strip()[:limit]


def _int(value, lo: int, hi: int, default: int | None) -> int | None:
    try:
        return min(max(int(value), lo), hi)
    except (TypeError, ValueError):
        return default


def _num(value) -> float | None:
    try:
        number = float(str(value).replace(",", "."))
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def new_id() -> str:
    return secrets.token_hex(4)


# --- Aufbau ------------------------------------------------------------------

def clean_schema(raw) -> list[dict]:
    """Bereinigt den Aufbau aus dem Baukasten (nur bekannte Felder, Längen begrenzt, eindeutige IDs)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    items, seen = [], set()
    for src in raw if isinstance(raw, list) else []:
        if not isinstance(src, dict) or src.get("type") not in TYPES:
            continue
        kind = src["type"]
        qid = str(src.get("id") or "")
        if not ID_RE.match(qid) or qid in seen:
            qid = new_id()
        seen.add(qid)
        item = {"id": qid, "type": kind, "title": _str(src.get("title"), 500),
                "description": _str(src.get("description"), 5000)}
        if kind not in ('declaration', 'signature', 'file', 'calculation') and ID_RE.fullmatch(str(src.get('prefill_from') or '')):
            item['prefill_from'] = str(src['prefill_from'])
        if src.get("width") in WIDTHS and src.get("width") != "full" and kind not in ("pagebreak", "divider", "heading"):
            item["width"] = src["width"]
        for key in ("show_if", "required_if"):
            cond = _clean_cond(src.get(key))
            if cond and (key == "show_if" or TYPES[kind][2]):
                item[key] = cond
        if TYPES[kind][2]:
            item["required"] = bool(src.get("required"))
        from .profiles import allowed as profile_allowed
        if profile_allowed(kind, src.get('profile_value')):
            item['profile_value'] = src['profile_value']
        if kind in form_fields.TYPES:
            item.update(form_fields.clean(kind, src))
        elif kind == "short":
            item["subtype"] = src.get("subtype") if src.get("subtype") in SUBTYPES else "text"
            item["placeholder"] = _str(src.get("placeholder"), 200)
            if item["subtype"] == "regex":
                pattern = _str(src.get("pattern"), 300)
                try:
                    regex.compile(pattern)
                except regex.error:
                    pattern = ""
                item["pattern"] = pattern
                item["pattern_hint"] = _str(src.get("pattern_hint"), 200)
            if item["subtype"] == "number":
                item["min"], item["max"] = _num(src.get("min")), _num(src.get("max"))
        elif kind == "long":
            item["placeholder"] = _str(src.get("placeholder"), 200)
            item["max_length"] = _int(src.get("max_length"), 1, 20000, None)
        elif kind in CHOICE_TYPES:
            options, labels = [], set()
            for opt in src.get("options") or []:
                label = _str(opt.get("label") if isinstance(opt, dict) else opt, 500)
                if label and label not in labels:
                    labels.add(label)
                    oid = str(opt.get("id") if isinstance(opt, dict) else "") or new_id()
                    options.append({"id": oid if ID_RE.match(oid) else new_id(), "label": label})
            item["options"] = options[:300]
            item["shuffle"] = bool(src.get("shuffle"))
            if kind != "dropdown":
                item["other"] = bool(src.get("other"))
            if kind == "checkbox":
                item["min"] = _int(src.get("min"), 0, 300, None)
                item["max"] = _int(src.get("max"), 1, 300, None)
        elif kind in ("date", "datetime"):
            item["min"] = _str(src.get("min"), 16)
            item["max"] = _str(src.get("max"), 16)
            if kind == "date" and src.get("with_time"):
                item["with_time"] = True
        elif kind == "scale":
            item["min"] = _int(src.get("min"), 0, 1, 1)
            item["max"] = _int(src.get("max"), 2, 10, 5)
            item["low_label"] = _str(src.get("low_label"), 100)
            item["high_label"] = _str(src.get("high_label"), 100)
        elif kind == "file":
            raw_types = src.get("file_types") or []
            ext_values = raw_types if isinstance(raw_types, list) else re.split(r"[,;\s]+", str(raw_types))
            exts = [str(e).strip().lower().lstrip(".") for e in ext_values]
            item["file_types"] = [e for e in exts if EXT_RE.match(e)][:30]
            item["max_size_mb"] = _int(src.get("max_size_mb"), 1, MAX_FILE_MB, 10)
            item["max_files"] = _int(src.get("max_files"), 1, 10, 1)
        elif kind == "geo":
            wanted = src.get("geometries") if isinstance(src.get("geometries"), list) else [src.get("geometry") or "point"]
            item["geometries"] = [g for g in GEOMETRIES if g in wanted] or ["point"]
            item["max_features"] = _int(src.get("max_features"), 1, 50, 1)
            item["capture_location"] = bool(src.get("capture_location"))
            item["location_required"] = bool(src.get("location_required")) and item["capture_location"]
            item["allow_gps"] = src.get("allow_gps") is not False
            item["show_inputs"] = src.get("show_inputs") is not False
            item["allow_parcels"] = bool(src.get("allow_parcels")) and "polygon" in item["geometries"]
            item["allow_gps"] = src.get("allow_gps") is not False
            item["show_inputs"] = src.get("show_inputs") is not False
        elif kind == "block":
            if not str(src.get("block_id") or "").isdigit():
                continue
            item["block_id"] = int(src["block_id"])
        elif kind == "address":
            item["mode"] = "zip_city" if src.get("mode") == "zip_city" else "full"
            for flag, default in (("search", True), ("locate", True), ("district", False), ("coords", True)):
                item[flag] = bool(src.get(flag, default))
        elif kind == "heading" or kind == "subheading" or kind == "pagebreak":
            pass
        form_validation.clean(item, src)
        items.append(item)
    form_validation.clean_references(items)
    known = {i["id"] for i in items if TYPES[i["type"]][2]}
    known |= {f"{i['id']}_{c['id']}" for i in items if i["type"] == "block" for c in block_items(i["block_id"])}
    for item in items:
        for key in ("show_if", "required_if"):
            if key in item:
                item[key]["rules"] = [r for r in item[key]["rules"] if r["q"] in known and r["q"] != item["id"]]
                if not item[key]["rules"]:
                    del item[key]
    return items[:500]


WIDTHS = {"full": "ganze Zeile", "half": "halbe Breite", "third": "ein Drittel", "two_thirds": "zwei Drittel"}
COND_OPS = {"eq": "ist gleich", "ne": "ist nicht", "contains": "enthält", "filled": "ist ausgefüllt", "empty": "ist leer",
            "gt": "größer als", "lt": "kleiner als"}


def _clean_cond(raw) -> dict | None:
    """Bedingung {mode: all|any, rules: [{q, op, value}]} – für „anzeigen, wenn“ und „Pflicht, wenn“."""
    if not isinstance(raw, dict) or not isinstance(raw.get("rules"), list):
        return None
    rules = []
    for r in raw["rules"][:20]:
        if isinstance(r, dict) and ID_RE.match(str(r.get("q") or "")) and r.get("op") in COND_OPS:
            rules.append({"q": str(r["q"]), "op": r["op"], "value": _str(r.get("value"), 500)})
    return {"mode": "any" if raw.get("mode") == "any" else "all", "rules": rules} if rules else None


def _cond_value_texts(value) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, list):
        return [str(v).strip().lower() for v in value if v not in (None, "")]
    if isinstance(value, dict):   # Adresse, Karte: auf Text abbilden
        return [" ".join(str(v) for v in value.values() if isinstance(v, (str, int, float))).strip().lower()] if value else []
    return [str(value).strip().lower()]


def condition_met(cond: dict | None, answers: dict) -> bool:
    if not cond:
        return True
    results = []
    for r in cond["rules"]:
        texts = _cond_value_texts(answers.get(r["q"]))
        target = r["value"].strip().lower()
        op = r["op"]
        if op == "filled":
            ok = bool(texts)
        elif op == "empty":
            ok = not texts
        elif op == "eq":
            ok = target in texts
        elif op == "ne":
            ok = target not in texts
        elif op == "contains":
            ok = any(target in t for t in texts)
        else:
            a, b = (_num(texts[0]) if texts else None), _num(target)
            ok = a is not None and b is not None and (a > b if op == "gt" else a < b)
        results.append(ok)
    return all(results) if cond["mode"] == "all" else any(results)


def visibility(items: list[dict], answers: dict) -> dict[str, bool]:
    """Sichtbarkeit je Element: eigene Bedingung und die Bedingung der Seite (Seitenumbruch)."""
    out, page_visible = {}, True
    for item in items:
        if item["type"] == "pagebreak":
            page_visible = condition_met(item.get("show_if"), answers)
            out[item["id"]] = page_visible
            continue
        out[item["id"]] = page_visible and condition_met(item.get("show_if"), answers) and condition_met(item.get("show_if2"), answers)
    return out


def schema_values(title: str, description: str, items: list[dict]) -> dict:
    """Fields written by the builder after validation."""
    return dict(title=" ".join(title.split())[:255],
                description=description.replace("\r\n", "\n").strip()[:5000],
                schema_json=json.dumps(items, ensure_ascii=False), updated_at=utcnow())


def raw_schema(form: Form) -> list[dict]:
    """Aufbau wie gespeichert (Datenblöcke als Verweis) – für den Baukasten."""
    try:
        data = json.loads(form.schema_json or "[]")
    except ValueError:
        data = []
    return data if isinstance(data, list) else []


def schema(form: Form) -> list[dict]:
    """Aufbau zum Ausfüllen, Prüfen und Auswerten: Datenblöcke werden durch ihre aktuellen Felder ersetzt."""
    return expand(raw_schema(form))


def block_items(block_id: int) -> list[dict]:
    from .db import FormBlock, SessionLocal
    with SessionLocal() as db:
        block = db.get(FormBlock, block_id)
        if block is None:
            return []
        try:
            data = json.loads(block.schema_json or "[]")
        except ValueError:
            return []
    return [i for i in data if isinstance(i, dict) and i.get("type") != "block"] if isinstance(data, list) else []


def _remap(cond: dict | None, mapping: dict) -> dict | None:
    if not cond:
        return None
    return {"mode": cond["mode"], "rules": [{**r, "q": mapping.get(r["q"], r["q"])} for r in cond["rules"]]}


def expand(items: list[dict]) -> list[dict]:
    """Ersetzt Datenblöcke durch Überschrift + Felder. Feld-IDs: <block-element>_<feld>, damit derselbe Block
    mehrfach in einem Formular stehen kann. Bedingungen des Blocks gelten für alle seine Felder."""
    if not any(i.get("type") == "block" for i in items):
        return items
    from .db import FormBlock, SessionLocal
    ids = {i["block_id"] for i in items if i.get("type") == "block" and isinstance(i.get("block_id"), int)}
    with SessionLocal() as db:
        blocks = {b.id: b for b in db.query(FormBlock).filter(FormBlock.id.in_(ids)).all()} if ids else {}
        defs = {}
        for bid, b in blocks.items():
            try:
                data = json.loads(b.schema_json or "[]")
            except ValueError:
                data = []
            defs[bid] = (b.name, b.description, [i for i in data if isinstance(i, dict) and i.get("type") != "block"])
    out = []
    for item in items:
        if item.get("type") != "block":
            out.append(item)
            continue
        name, description, children = defs.get(item.get("block_id"), ("", "", []))
        if not children:
            continue
        prefix = item["id"]
        mapping = {c["id"]: f"{prefix}_{c['id']}" for c in children}
        out.append({"id": prefix, "type": "subheading", "title": item.get("title") or name,
                    "description": item.get("description") or description,
                    "block": True, **({"show_if": item["show_if"]} if item.get("show_if") else {})})
        for child in children:
            c = json.loads(json.dumps(child))
            c["id"] = mapping[child["id"]]
            own = _remap(c.get("show_if"), mapping)
            if item.get("show_if"):
                c["show_if"] = item["show_if"]
                if own:
                    c["show_if2"] = own
            elif own:
                c["show_if"] = own
            if c.get("required_if"):
                c["required_if"] = _remap(c["required_if"], mapping)
            if c.get("date_reference"):
                c["date_reference"] = mapping.get(c["date_reference"], c["date_reference"])
            c["block_id"] = item["block_id"]
            out.append(c)
    return out


def questions(items: list[dict]) -> list[dict]:
    return [i for i in items if TYPES.get(i.get("type"), ("", "", False))[2]]


def pages(items: list[dict]) -> list[dict]:
    """Teilt das Formular an Seitenumbrüchen. Jede Seite: {title, description, items}."""
    result = [{"title": "", "description": "", "items": []}]
    for item in items:
        if item["type"] == "pagebreak":
            result.append({"title": item.get("title", ""), "description": item.get("description", ""), "items": [],
                           "show_if": item.get("show_if")})
        else:
            result[-1]["items"].append(item)
    # leere erste Seite (Formular beginnt mit Seitenumbruch) weglassen
    return [p for i, p in enumerate(result) if p["items"] or i > 0] or result


def shuffled(options: list[dict]) -> list[dict]:
    opts = list(options)
    secrets.SystemRandom().shuffle(opts)
    return opts


def is_open(form: Form) -> bool:
    return bool(form.active and not form.deleted_at and not form.archived_at and not (form.expires_at and form.expires_at < utcnow()))


# --- Antworten prüfen ------------------------------------------------------------

def _parse_date(value: str) -> date | None:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def validate(items: list[dict], data, files, base_answers=None) -> tuple[dict, dict, dict]:
    """Prüft die Eingaben. Gibt (Antworten, Fehler je Frage-ID, Uploads je Frage-ID) zurück.

    Bedingungen: Zuerst werden alle Eingaben ohne Pflichtprüfung gelesen, daraus ergibt sich, welche Felder
    sichtbar und welche Pflicht sind. Ausgeblendete Felder werden weder geprüft noch gespeichert.
    data: Formularwerte (getlist/get), files: {feldname: [UploadFile]}
    """
    if not any(i.get("show_if") or i.get("show_if2") or i.get("required_if") for i in items):
        return _validate(items, data, files, base_answers)
    loose = [{**i, "required": False, "location_required": False} for i in items]
    first, _e, _u = _validate(loose, data, files, base_answers)
    first = {**(base_answers or {}), **first}
    shown = visibility(items, first)
    effective = []
    for item in items:
        if not shown.get(item["id"], True):
            continue
        if item.get("required_if") and TYPES[item["type"]][2]:
            item = {**item, "required": condition_met(item["required_if"], first)}
        effective.append(item)
    return _validate(effective, data, files, base_answers)


def upload_error(item, given, required=False):
    """The same per-field restrictions apply to drafts and submitted files."""
    if required and not given:
        return "Bitte eine Datei hochladen."
    if len(given) > item.get("max_files", 1):
        return f"Höchstens {item.get('max_files', 1)} Datei(en)."
    error = ""
    for f in given:
        ext = Path(f.filename).suffix.lower().lstrip(".")
        if item.get("file_types") and ext not in item["file_types"]:
            error = "Erlaubt sind nur: " + ", ".join(item["file_types"])
        elif (f.size or 0) > item.get("max_size_mb", 10) * 1024 * 1024:
            error = f"Die Datei „{f.filename}“ ist größer als {item.get('max_size_mb', 10)} MB."
    return error


def _validate(items: list[dict], data, files, base_answers=None) -> tuple[dict, dict, dict]:
    answers, errors, uploads = {}, {}, {}
    for item in questions(items):
        qid, kind, name = item["id"], item["type"], f"q_{item['id']}"
        required = item.get("required")
        # Existing answers remain usable when a rule is introduced later. Any
        # changed answer still passes all current server-side checks.
        if base_answers and qid in base_answers and kind not in ('file', 'address', 'geo') and kind not in form_fields.TYPES:
            previous = base_answers[qid]
            submitted = data.getlist(name) if kind == 'checkbox' else _str(data.get(name), 20000)
            if submitted == previous:
                answers[qid] = previous
                continue
        if kind == 'file' and base_answers and base_answers.get(qid) and not any(getattr(f, 'filename', '') for f in files.get(name, [])):
            answers[qid] = base_answers[qid]
            continue
        value = None
        if kind in form_fields.TYPES:
            value, error = form_fields.parse(item, data, name)
            if error:
                errors[qid] = error
        elif kind == "checkbox":
            labels = {o["label"] for o in item.get("options", [])}
            chosen = [v for v in data.getlist(name) if v in labels]
            if item.get("other") and OTHER in data.getlist(name):
                other = _str(data.get(name + "__other"), 500)
                if other:
                    chosen.append(other)
                else:
                    errors[qid] = "Bitte den Text für „Sonstiges“ angeben."
            n = len(chosen)
            if required and not n:
                errors.setdefault(qid, "Bitte mindestens eine Option wählen.")
            elif n and item.get("min") and n < item["min"]:
                errors[qid] = f"Bitte mindestens {item['min']} Optionen wählen."
            elif n and item.get("max") and n > item["max"]:
                errors[qid] = f"Bitte höchstens {item['max']} Optionen wählen."
            value = chosen or None
        elif kind == "file":
            given = [f for f in files.get(name, []) if getattr(f, "filename", "")]
            error = upload_error(item, given, required)
            if error:
                errors[qid] = error
            elif given:
                uploads[qid] = given
            continue
        else:
            raw = _str(data.get(name), 20000)
            if kind in ("radio", "dropdown"):
                labels = {o["label"] for o in item.get("options", [])}
                if raw == OTHER and item.get("other"):
                    raw = _str(data.get(name + "__other"), 500)
                    if not raw:
                        errors[qid] = "Bitte den Text für „Sonstiges“ angeben."
                elif raw and raw not in labels:
                    errors[qid] = "Bitte eine der angebotenen Optionen wählen."
            elif kind == "short":
                raw = raw.replace("\n", " ")
                if len(raw) > 1000:
                    errors[qid] = "Bitte höchstens 1000 Zeichen eingeben."
                sub = item.get("subtype", "text")
                if raw and sub == "email" and not _valid_short_email(raw):
                    errors[qid] = "Bitte eine gültige E-Mail-Adresse angeben."
                elif raw and sub == "phone" and not PHONE_RE.match(raw):
                    errors[qid] = "Bitte eine gültige Telefonnummer angeben."
                elif raw and sub == "number":
                    num = _num(raw)
                    if num is None:
                        errors[qid] = "Bitte eine Zahl angeben."
                    elif item.get("min") is not None and num < item["min"]:
                        errors[qid] = f"Die Zahl muss mindestens {item['min']:g} sein."
                    elif item.get("max") is not None and num > item["max"]:
                        errors[qid] = f"Die Zahl darf höchstens {item['max']:g} sein."
                elif raw and sub == "regex" and item.get("pattern"):
                    try:
                        # Muster legt die Formular-Redaktion fest: mit Zeitlimit prüfen, damit ein ungünstiger
                        # Ausdruck (katastrophales Backtracking) den Server nicht blockiert
                        ok = regex.fullmatch(item["pattern"], raw[:2000], timeout=0.25) is not None
                    except regex.error:
                        ok = True
                    except TimeoutError:
                        ok = False
                    if not ok:
                        errors[qid] = item.get("pattern_hint") or "Die Eingabe hat nicht das erwartete Format."
            elif kind == "long":
                if item.get("max_length") and len(raw) > item["max_length"]:
                    errors[qid] = f"Bitte höchstens {item['max_length']} Zeichen."
            elif kind == "date" and raw and item.get("with_time"):
                try:
                    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?", raw):
                        raise ValueError("Non-canonical local datetime")
                    dt = datetime.fromisoformat(raw)
                    if item.get("min") and _parse_date(item["min"][:10]) and dt.date() < _parse_date(item["min"][:10]):
                        errors[qid] = f"Frühestens {_parse_date(item['min'][:10]).strftime('%d.%m.%Y')}."
                    elif item.get("max") and _parse_date(item["max"][:10]) and dt.date() > _parse_date(item["max"][:10]):
                        errors[qid] = f"Spätestens {_parse_date(item['max'][:10]).strftime('%d.%m.%Y')}."
                    raw = dt.strftime("%Y-%m-%dT%H:%M")
                except ValueError:
                    errors[qid] = "Bitte Datum und Uhrzeit angeben."
            elif kind == "date" and raw:
                d = _parse_date(raw)
                if d is None:
                    errors[qid] = "Bitte ein gültiges Datum angeben."
                elif item.get("min") and _parse_date(item["min"]) and d < _parse_date(item["min"]):
                    errors[qid] = f"Frühestens {_parse_date(item['min']).strftime('%d.%m.%Y')}."
                elif item.get("max") and _parse_date(item["max"]) and d > _parse_date(item["max"]):
                    errors[qid] = f"Spätestens {_parse_date(item['max']).strftime('%d.%m.%Y')}."
            elif kind == "time" and raw:
                try:
                    dtime.fromisoformat(raw)
                except ValueError:
                    errors[qid] = "Bitte eine gültige Uhrzeit angeben."
            elif kind == "datetime" and raw:
                try:
                    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?", raw):
                        raise ValueError("Non-canonical local datetime")
                    dt = datetime.fromisoformat(raw)
                    if item.get("min") and _parse_date(item["min"][:10]) and dt.date() < _parse_date(item["min"][:10]):
                        errors[qid] = "Der Zeitpunkt liegt zu früh."
                    elif item.get("max") and _parse_date(item["max"][:10]) and dt.date() > _parse_date(item["max"][:10]):
                        errors[qid] = "Der Zeitpunkt liegt zu spät."
                    raw = dt.strftime("%Y-%m-%dT%H:%M")
                except ValueError:
                    errors[qid] = "Bitte Datum und Uhrzeit angeben."
            elif kind == "scale" and raw:
                n = _int(raw, -1, 99, None)
                if n is None or not item.get("min", 1) <= n <= item.get("max", 5):
                    errors[qid] = "Bitte einen Wert auf der Skala wählen."
            elif kind == "color" and raw and not COLOR_RE.match(raw):
                errors[qid] = "Bitte eine Farbe wählen."
            elif kind == "address":
                value, error = parse_address(item, data, name, required)
                if error:
                    errors[qid] = error
                elif value:
                    answers[qid] = value
                continue
            elif kind == "geo":
                value, error = parse_geo(item, raw, data.get(name + "__pos"), data.get(name + "__acc"), data.get(name + "__src"))
                if error:
                    errors[qid] = error
                elif value is not None:
                    answers[qid] = value
                continue
            if required and not raw:
                errors.setdefault(qid, "Bitte ausfüllen.")
            value = raw or None
        if value is not None and qid not in errors:
            answers[qid] = value
    rule_values = {**(base_answers or {}), **answers}
    for item in questions(items):
        qid = item['id']
        if qid not in answers:
            continue
        unchanged = bool(base_answers and answers[qid] == base_answers.get(qid))
        reference = item.get('date_reference')
        reference_changed = bool(reference and base_answers and
                                 rule_values.get(reference) != base_answers.get(reference))
        if unchanged and not reference_changed:
            continue
        # Keep historical values under later-added rules, but an explicitly
        # changed start date must still validate its unchanged end date.
        error = form_validation.error(item, answers[qid], rule_values, relationship_only=unchanged)
        if error:
            errors[qid] = error
            answers.pop(qid, None)
    for item in questions(items):
        if item.get('validation_message') and item['id'] in errors:
            errors[item['id']] = item['validation_message']
    calculation_answers = {**(base_answers or {}), **answers}
    form_fields.calculate(questions(items), calculation_answers, errors)
    for item in questions(items):
        if item["type"] in ("calculation", "expense_accounting") and item["id"] in calculation_answers:
            answers[item["id"]] = calculation_answers[item["id"]]
    return answers, errors, uploads


GEO_RE = re.compile(r"^(-?\d{1,2}(?:[.,]\d+)?)(?: ?[,;] ?| )(-?\d{1,3}(?:[.,]\d+)?)$")



def _valid_short_email(value: str) -> bool:
    # Linear validation: the form field can contain up to 20,000 characters.
    if len(value) > 254 or any(c.isspace() or c in ",;<>" for c in value):
        return False
    local, sep, domain = value.partition("@")
    host, dot, suffix = domain.rpartition(".")
    return bool(local and sep and host and dot and suffix and "@" not in domain)

def parse_point(raw: str, accuracy=None, source=None) -> dict | None:
    """„Breite, Länge“ (WGS84) → {lat, lon, acc, src}. Genauigkeit in Metern nur bei GPS."""
    raw = raw or ""
    if len(raw) > 128:
        return None
    m = GEO_RE.match(" ".join(raw.split()))
    if not m:
        return None
    lat, lon = float(m.group(1).replace(",", ".")), float(m.group(2).replace(",", "."))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    point = {"lat": round(lat, 6), "lon": round(lon, 6)}
    acc = _num(accuracy)
    if acc is not None and 0 < acc < 100000:
        point["acc"] = round(acc)
    if source in ("gps", "map", "manual"):
        point["src"] = source
    return point


def _haversine(a, b) -> float:
    import math
    r = 6371008.8
    p1, p2 = math.radians(a[1]), math.radians(b[1])
    dp, dl = p2 - p1, math.radians(b[0] - a[0])
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(h))


def _ring_area(pts) -> float:
    import math
    r, area = 6371008.8, 0.0
    for i, p1 in enumerate(pts):
        p2 = pts[(i + 1) % len(pts)]
        area += math.radians(p2[0] - p1[0]) * (2 + math.sin(math.radians(p1[1])) + math.sin(math.radians(p2[1])))
    return abs(area * r * r / 2)


def parse_shape(raw: str, kind: str) -> dict | None:
    """Linie/Fläche aus dem Formular (GeoJSON-Geometrie) → {type, coordinates, length, area, center}."""
    from .maps import clean_geometry
    try:
        geom = clean_geometry(json.loads(raw), max_points=1000)
    except ValueError:
        return None
    want = {"line": "LineString", "polygon": "Polygon"}[kind]
    if geom is None or geom["type"] != want:
        return None
    pts = geom["coordinates"] if kind == "line" else geom["coordinates"][0][:-1]
    length = sum(_haversine(pts[i - 1], pts[i]) for i in range(1, len(pts)))
    area = 0.0
    if kind == "polygon":
        length += _haversine(pts[-1], pts[0])
        area = max(0.0, _ring_area(pts) - sum(_ring_area(r[:-1]) for r in geom["coordinates"][1:]))
    lons, lats = [p[0] for p in pts], [p[1] for p in pts]
    return {"type": kind, "coordinates": geom["coordinates"], "length": round(length, 1), "area": round(area, 1),
            "center": [round((min(lons) + max(lons)) / 2, 6), round((min(lats) + max(lats)) / 2, 6)]}


ADDRESS_PARTS = ("street", "house_no", "zip", "city", "district")
ZIP_DE = re.compile(r"^\d{5}$")


def parse_address(item: dict, data, name: str, required: bool) -> tuple[dict | None, str]:
    """Adresse aus den Teilfeldern q_<id>__street, __house_no, __zip, __city, __district, __lat, __lon."""
    full = item.get("mode", "full") == "full"
    parts = {k: _str(data.get(f"{name}__{k}"), 200).replace("\n", " ") for k in ADDRESS_PARTS}
    if not full:
        parts["street"] = parts["house_no"] = ""
    if not item.get("district"):
        parts["district"] = ""
    value = {k: v for k, v in parts.items() if v}
    if not value:
        return None, ("Bitte die Adresse angeben." if full else "Bitte Postleitzahl und Ort angeben.") if required else ""
    missing = [label for key, label in (("street", "Straße"), ("zip", "PLZ"), ("city", "Ort")) if (full or key != "street") and not parts[key]]
    if missing:
        return None, "Bitte ergänzen: " + ", ".join(missing) + "."
    if not ZIP_DE.match(parts["zip"]):
        return None, "Bitte eine fünfstellige Postleitzahl angeben."
    if item.get("coords", True):
        lat, lon = _num(data.get(f"{name}__lat")), _num(data.get(f"{name}__lon"))
        if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
            value["lat"], value["lon"] = round(lat, 6), round(lon, 6)
    return value, ""


def address_text(value) -> str:
    if not isinstance(value, dict):
        return ""
    street = " ".join(x for x in (value.get("street"), value.get("house_no")) if x)
    town = " ".join(x for x in (value.get("zip"), value.get("city")) if x)
    text = ", ".join(x for x in (street, town) if x)
    return text + (f" (Ortsteil {value['district']})" if value.get("district") else "")


GEO_LABELS = {"point": ("einen Punkt", "Punkte"), "line": ("eine Linie", "Linien"), "polygon": ("eine Fläche", "Flächen")}


def _parse_position(raw) -> dict | None:
    """Eigener Standort (GPS des Geräts), unabhängig von den gezeichneten Objekten."""
    try:
        data = json.loads(raw) if raw else None
        lat, lon = float(data["lat"]), float(data["lon"])
    except (ValueError, TypeError, KeyError):
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    pos = {"lat": round(lat, 6), "lon": round(lon, 6)}
    acc = _num(data.get("acc"))
    if acc is not None and 0 < acc < 100000:
        pos["acc"] = round(acc)
    at = str(data.get("at") or "")[:25]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?(\.\d+)?Z?", at):
        pos["at"] = at
    return pos


def parse_geo(item: dict, raw: str, pos_raw=None, accuracy=None, source=None) -> tuple[dict | None, str]:
    """Antwort einer Kartenfrage → ({features: [...], position: {...}}, Fehlertext).

    raw: „Breite, Länge“ (Eingabefelder/ohne JavaScript), eine GeoJSON-Geometrie oder
    {"features": [GeoJSON-Features]} aus der Karte."""
    from .maps import clean_geometry
    allowed = item.get("geometries") or [item.get("geometry") or "point"]
    features, error = [], ""
    raw = (raw or "").strip()
    if raw and raw[0] not in "[{":
        point = parse_point(raw, accuracy, source) if "point" in allowed else None
        if point is None and "point" not in allowed:
            return None, "Die Angabe in der Karte ist ungültig. Bitte neu zeichnen."
        if point is None:
            return None, "Bitte einen Punkt in der Karte wählen oder Breite und Länge angeben (z. B. 49.4930, 7.7680)."
        features.append({"type": "point", **point})
    elif raw:
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if isinstance(data, dict) and data.get("type") in ("LineString", "Polygon", "Point"):
            data = {"features": [{"geometry": data}]}
        if isinstance(data, dict) and data.get("type") == "FeatureCollection":
            data = {"features": data.get("features")}
        if not isinstance(data, dict) or not isinstance(data.get("features"), list):
            return None, "Die Angabe in der Karte ist ungültig. Bitte neu zeichnen."
        for f in data["features"][:51]:
            geom = clean_geometry((f or {}).get("geometry") if isinstance(f, dict) else None, max_points=1000)
            kind = {"Point": "point", "LineString": "line", "Polygon": "polygon"}.get((geom or {}).get("type"))
            if kind is None:
                if isinstance(f, dict) and (f.get("geometry") or {}).get("type") == "LineString":
                    return None, "Eine Linie braucht mindestens zwei Punkte."
                if isinstance(f, dict) and (f.get("geometry") or {}).get("type") == "Polygon":
                    return None, "Eine Fläche braucht mindestens drei Eckpunkte."
                return None, "Die Angabe in der Karte ist ungültig. Bitte neu zeichnen."
            if kind not in allowed:
                return None, "Erlaubt sind hier nur: " + ", ".join(GEOMETRIES[g] for g in allowed) + "."
            if kind == "point":
                lon, lat = geom["coordinates"]
                point = {"type": "point", "lat": round(lat, 6), "lon": round(lon, 6)}
                props = f.get("properties") if isinstance(f.get("properties"), dict) else {}
                acc = _num(props.get("acc"))
                if acc is not None and 0 < acc < 100000:
                    point["acc"] = round(acc)
                if props.get("src") in ("gps", "map", "manual"):
                    point["src"] = props["src"]
                features.append(point)
            else:
                features.append(parse_shape(json.dumps(geom), kind))
            props = f.get('properties') if isinstance(f.get('properties'),dict) else {}
            if item.get('allow_parcels') and isinstance(props.get('parcel'),dict):
                from .parcels import clean_selection
                selected = clean_selection([{**props['parcel'], 'geometry':geom}])
                if selected:
                    meta = selected[0]; meta.pop('geometry',None)
                    features[-1]['parcel'] = meta

    limit = item.get("max_features", 1)
    if len(features) > limit:
        error = f"Bitte höchstens {limit} Objekt(e) einzeichnen."
    position = _parse_position(pos_raw) if item.get("capture_location") else None
    if not error and item.get("required") and not features:
        names = [GEO_LABELS[g][0] for g in allowed]
        error = "Bitte " + (" oder ".join(names)) + " in der Karte einzeichnen."
    if not error and item.get("location_required") and position is None:
        error = "Bitte erfassen Sie Ihren Standort („Meinen Standort erfassen“)."
    if error:
        return None, error
    if not features and position is None:
        return None, ""
    value: dict = {"features": features}
    if position:
        value["position"] = position
    return value, ""


def geo_parts(value) -> tuple[list[dict], dict | None]:
    """Gespeicherte Antwort → (Objekte, eigener Standort); liest auch ältere Formate (nur Punkt bzw. eine Form)."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            point = parse_point(value)
            return ([{"type": "point", **point}], None) if point else ([], None)
    if isinstance(value, dict) and (value.get("type") in ("FeatureCollection", "Point", "LineString", "Polygon")
                                  or any("geometry" in f for f in value.get("features", []) if isinstance(f, dict))):
        normalized, error = parse_geo({"geometries": ["point", "line", "polygon"], "max_features": 50, "allow_parcels": True}, json.dumps(value))
        if not error and normalized:
            normalized["position"] = value.get("position")
            value = normalized
    if not isinstance(value, dict):
        return [], None
    if isinstance(value.get("features"), list):
        return [f for f in value["features"] if isinstance(f, dict)], value.get("position") if isinstance(value.get("position"), dict) else None
    if "lat" in value:
        return [{"type": "point", **value}], None
    if value.get("type") in ("line", "polygon"):
        return [value], None
    return [], None


def geo_input(value) -> str:
    """Gespeicherte Antwort als Startwert für das Karten-Widget (JSON mit GeoJSON-Features)."""
    if isinstance(value, str):
        return value
    feats, _pos = geo_parts(value)
    out = []
    for f in feats:
        geom = _geometry(f)
        if geom:
            out.append({"type": "Feature", "geometry": geom, "properties": {k: f[k] for k in ("acc", "src", "parcel") if k in f}})
    return json.dumps({"features": out}) if out else ""


def geo_position(value, raw="") -> str:
    if isinstance(value, dict) and isinstance(value.get("position"), dict):
        return json.dumps(value["position"])
    return raw if isinstance(raw, str) else ""


def geo_center(value) -> list[float] | None:
    """Mittelpunkt für Links (OpenStreetMap, Kartenbrowser): erstes Objekt, sonst der Standort."""
    feats, pos = geo_parts(value)
    for f in feats:
        if f.get("type") == "point":
            return [f["lon"], f["lat"]]
        if f.get("center"):
            return f["center"]
    return [pos["lon"], pos["lat"]] if pos else None


def _describe(f: dict) -> str:
    if f.get("type") == "line":
        return f"Linie, {len(f.get('coordinates') or [])} Punkte, Länge {_fmt_len(f.get('length') or 0)}"
    if f.get("type") == "polygon":
        n = max(len((f.get("coordinates") or [[]])[0]) - 1, 0)
        return f"Fläche, {n} Eckpunkte, {_fmt_area(f.get('area') or 0)} (Umfang {_fmt_len(f.get('length') or 0)})"
    if "lat" in f:
        extra = [f"±{f['acc']} m"] if f.get("acc") else []
        if f.get("src") == "gps":
            extra.append("GPS des Geräts")
        return f"{f['lat']:.6f}, {f['lon']:.6f}" + (f" ({', '.join(extra)})" if extra else "")
    return ""


def _fmt_len(m: float) -> str:
    return f"{m / 1000:.2f} km".replace(".", ",") if m >= 1000 else f"{round(m)} m"


def _fmt_area(m2: float) -> str:
    if m2 >= 1e6:
        return f"{m2 / 1e6:.3f} km²".replace(".", ",")
    if m2 >= 1e4:
        return f"{m2 / 1e4:.2f} ha".replace(".", ",")
    return f"{round(m2)} m²"


def _geometry(f: dict) -> dict | None:
    if f.get("type") == "line":
        return {"type": "LineString", "coordinates": f.get("coordinates")}
    if f.get("type") == "polygon":
        return {"type": "Polygon", "coordinates": f.get("coordinates")}
    if "lat" in f:
        return {"type": "Point", "coordinates": [f["lon"], f["lat"]]}
    return None


def geo_features(value, label: str = "") -> list[dict]:
    """Antwort einer Kartenfrage als GeoJSON-Features (für Karten in Auswertung und Vorgang)."""
    feats, pos = geo_parts(value)
    out = [{"type": "Feature", "geometry": g, "properties": {"label": label, "acc": f.get("acc"), "src": f.get("src"), "parcel": f.get("parcel")}}
           for f in feats if (g := _geometry(f))]
    if pos:
        out.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [pos["lon"], pos["lat"]]},
                    "properties": {"label": (label + " – " if label else "") + "Standort", "position": 1}})
    return out


def files_dir(form_id: int, response_id: int | None = None) -> Path:
    base = settings.data_dir / "forms" / str(form_id)
    return base / str(response_id) if response_id is not None else base


async def store_uploads(response: FormResponse, uploads: dict) -> dict:
    """Speichert hochgeladene Dateien und gibt die Einträge für die Antworten zurück."""
    stored = {}
    target = files_dir(response.form_id, response.id)
    for qid, files in uploads.items():
        entries = []
        for f in files:
            target.mkdir(parents=True, exist_ok=True)
            ext = Path(f.filename).suffix.lower()[:11]
            name = secrets.token_hex(8) + (ext if re.match(r"^\.[a-z0-9]{1,10}$", ext) else "")
            size = 0
            with open(target / name, "wb") as out:
                while chunk := await f.read(1024 * 1024):
                    size += len(chunk)
                    out.write(chunk)
            entries.append({"file": name, "name": Path(f.filename).name[:200], "size": size,
                            "type": (f.content_type or "")[:100]})
        stored[qid] = entries
    return stored


def delete_files(form_id: int, response_id: int | None = None) -> None:
    shutil.rmtree(files_dir(form_id, response_id), ignore_errors=True)


# --- Darstellung, Export, Auswertung ---------------------------------------------

def display(item: dict, value) -> str:
    if value is None or value == "":
        return ""
    kind = item.get("type")
    if kind in form_fields.TYPES:
        return form_fields.display(item, value)
    if kind == "file":
        return ", ".join(f.get("name", "") for f in value if isinstance(f, dict))
    if kind == "address":
        return address_text(value)
    if kind == "geo" and value:
        feats, pos = geo_parts(value)
        parts = [_describe(f) for f in feats]
        if pos:
            parts.append(f"Standort {pos['lat']:.6f}, {pos['lon']:.6f}" + (f" (±{pos['acc']} m)" if pos.get("acc") else ""))
        return "; ".join(p for p in parts if p)
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    if kind == "date" and "T" in str(value):
        try:
            return datetime.fromisoformat(str(value)).strftime("%d.%m.%Y, %H:%M Uhr")
        except ValueError:
            return str(value)
    if kind == "date":
        d = _parse_date(str(value))
        return d.strftime("%d.%m.%Y") if d else str(value)
    if kind == "datetime":
        try:
            return datetime.fromisoformat(str(value)).strftime("%d.%m.%Y, %H:%M")
        except ValueError:
            return str(value)
    return str(value)


def respondent(resp: FormResponse) -> str:
    if resp.name and resp.email:
        return f"{resp.name} <{resp.email}>"
    return resp.name or resp.email or "anonym"


def _headers(items: list[dict]) -> list[str]:
    seen: Counter = Counter()
    heads = []
    for q in questions(items):
        title = q.get("title") or TYPES[q["type"]][0]
        seen[title] += 1
        heads.append(title if seen[title] == 1 else f"{title} ({seen[title]})")
    return heads


def export_questions(form, responses):
    items = questions(schema(form))
    seen = {q["id"] for q in items}
    for resp in responses:
        for req in getattr(resp, "requests", []):
            if req.state == "answered":
                for q in questions(req.items):
                    if q["id"] not in seen:
                        items.append({**q, "title": f"{req.title}: {q.get('title') or 'Angabe'}"})
                        seen.add(q["id"])
    return items


def export_answers(resp):
    answers = dict(resp.answers)
    for req in sorted(getattr(resp, "requests", []), key=lambda r: r.answered_at or r.created_at):
        if req.state == "answered":
            answers.update(req.answers)
    return answers


def geo_csv(value):
    feats, pos = geo_parts(value)
    point = next((f for f in feats if "lat" in f), {})
    geometries = [g for g in (_geometry(f) for f in feats) if g]
    return [point.get("lat", ""), point.get("lon", ""), point.get("acc", ""),
            (pos or {}).get("lat", ""), (pos or {}).get("lon", ""), (pos or {}).get("acc", ""),
            json.dumps({"type": "FeatureCollection", "features": geo_features(value)}, ensure_ascii=False) if geometries or pos else ""]


def to_csv(form: Form, responses: list[FormResponse]) -> str:
    """CSV für Excel: Semikolon, UTF-8 mit BOM."""
    items = export_questions(form, responses)
    buf = io.StringIO()
    writer = csvsafe.writer(buf, delimiter=";")
    heads = _headers(items)
    geo_heads = [f"{h} – {suffix}" for q, h in zip(items, heads) if q["type"] == "geo"
                 for suffix in ("Breitengrad", "Längengrad", "GPS-Genauigkeit (m)", "Standort Breitengrad", "Standort Längengrad", "Standort Genauigkeit (m)", "GeoJSON")]
    writer.writerow(["Nr.", "Eingang", "Von (Name)", "Von (E-Mail)", *heads, "Formularname", *geo_heads])
    for n, resp in enumerate(responses, start=1):
        answers = export_answers(resp)
        writer.writerow([n, to_local(resp.created_at).strftime("%d.%m.%Y %H:%M:%S"), resp.name, resp.email,
                         *[display(q, answers.get(q["id"])) for q in items], form.title,
                         *[v for q in items if q["type"] == "geo" for v in geo_csv(answers.get(q["id"]))]])
    return "﻿" + buf.getvalue()


def to_json(form: Form, responses: list[FormResponse]) -> str:
    items = export_questions(form, responses)
    heads = _headers(items)
    data = {
        "formular": {"id": form.id, "titel": form.title, "beschreibung": form.description,
                     "exportiert": to_local(utcnow()).isoformat(timespec="seconds")},
        "fragen": [{"id": q["id"], "titel": h, "typ": q["type"]} for q, h in zip(items, heads)],
        "antworten": [
            {"nr": n, "id": r.id, "formularname": form.title, "eingang": to_local(r.created_at).isoformat(timespec="seconds"),
             "name": r.name or None, "email": r.email or None,
             "werte": {h: _json_value(q, export_answers(r).get(q["id"])) for q, h in zip(items, heads)}}
            for n, r in enumerate(responses, start=1)],
    }
    return json.dumps(data, ensure_ascii=False, indent=2)


def _json_value(item: dict, value):
    if item["type"] == "file" and isinstance(value, list):
        return [f.get("name") for f in value if isinstance(f, dict)]
    if item["type"] == "geo" and value:
        feats, pos = geo_parts(value)   # GeoJSON-Geometrien, dazu Länge/Fläche in Metern
        out = {"objekte": [{"geometrie": _geometry(f), "laenge_m": f.get("length"), "flaeche_m2": f.get("area"),
                            "genauigkeit_m": f.get("acc"), "quelle": f.get("src"),
                            "breitengrad": f.get("lat"), "laengengrad": f.get("lon"), "flurstueck": f.get("parcel")} for f in feats]}
        if pos:
            out["standort"] = pos
        return out
    if item["type"] == "scale" and value not in (None, ""):
        return _int(value, -1, 99, None)
    if item["type"] == "short" and item.get("subtype") == "number" and value not in (None, ""):
        num = _num(value)
        return int(num) if num is not None and num.is_integer() else num
    return value


def answers_text(form: Form, resp: FormResponse) -> str:
    lines = []
    answers = export_answers(resp)
    for q in export_questions(form, [resp]):
        value = display(q, answers.get(q["id"]))
        lines.append(f"{q.get('title') or TYPES[q['type']][0]}:\n  {value or '–'}")
    return "\n".join(lines)


def summary(form: Form, responses: list[FormResponse]) -> list[dict]:
    """Auswertung je Frage: Häufigkeiten bei Auswahl und Skala, sonst die letzten Antworten."""
    result = []
    for q in questions(schema(form)):
        values = [export_answers(r).get(q["id"]) for r in responses]
        given = [v for v in values if v not in (None, "", [])]
        entry = {"q": q, "count": len(given), "total": len(responses)}
        if q["type"] in CHOICE_TYPES:
            counts = Counter()
            for v in given:
                for label in (v if isinstance(v, list) else [v]):
                    counts[label] += 1
            labels = [o["label"] for o in q.get("options", [])]
            rows = [(label, counts.pop(label, 0)) for label in labels]
            other = sum(counts.values())
            if other or q.get("other"):
                rows.append(("Sonstiges", other))
            entry["rows"] = rows
            entry["others"] = list(counts.keys())[:20]
            entry["chart"] = {"type": "doughnut" if q["type"] != "checkbox" and len(rows) <= 6 else "bar",
                              "horizontal": True, "labels": [r[0] for r in rows], "values": [r[1] for r in rows]}
        elif q["type"] == "scale":
            nums = [_int(v, -1, 99, None) for v in given]
            nums = [n for n in nums if n is not None]
            rng = list(range(q.get("min", 1), q.get("max", 5) + 1))
            c = Counter(nums)
            entry["rows"] = [(str(n), c.get(n, 0)) for n in rng]
            entry["average"] = (sum(nums) / len(nums)) if nums else None
            entry["chart"] = {"type": "bar", "labels": [str(n) for n in rng], "values": [c.get(n, 0) for n in rng]}
        elif q["type"] == "short" and q.get("subtype") == "number":
            nums = [n for n in (_num(v) for v in given) if n is not None]
            entry["average"] = (sum(nums) / len(nums)) if nums else None
            entry["minmax"] = (min(nums), max(nums)) if nums else None
            entry["latest"] = [display(q, v) for v in given[-8:]][::-1]
        elif q["type"] == "geo":
            entry["points"] = [f for n, v in enumerate(values, start=1) for f in geo_features(v, f"Antwort {n}")][:5000]
            entry["latest"] = [display(q, v) for v in given[-8:]][::-1]
        else:
            entry["latest"] = [display(q, v) for v in given[-8:]][::-1]
        result.append(entry)
    return result


# --- Einladungen und Mails -----------------------------------------------------

def deadline_text(form: Form) -> str:
    if not form.expires_at:
        return ""
    return "Bitte bis " + to_local(form.expires_at).strftime("%d.%m.%Y, %H:%M Uhr") + " ausfüllen."


def invite_link(inv: FormInvite) -> str:
    return f"{links.base('forms')}/f/i/{inv.token}"


def public_link(form: Form) -> str | None:
    return f"{links.base('forms')}/f/{form.public_token}" if form.public_token else None


def _send_invite(db, form: Form, inv: FormInvite, actor: User, key: str, cfg) -> bool:
    subject, body = mailtpl.render(db, key, {
        "name": inv.name or inv.email, "titel": form.title, "beschreibung": form.description,
        "link": invite_link(inv), "absender": actor.name, "frist": deadline_text(form)}, cfg)
    return notify.enqueue(db, inv.email, subject, body, key, cfg, reply_to=actor.email)


def invite(db, form: Form, actor: User, user_ids: list[int], group_ids: list[int],
           emails: list[str]) -> tuple[int, int, bool]:
    """Lädt Benutzer, Gruppenmitglieder und Gäste ein. Gibt (neu, schon eingeladen, Mail eingerichtet)."""
    cfg = get_settings(db)
    existing = {i.email for i in form.invites}
    targets: list[tuple[str, str, int | None, str]] = []
    if user_ids:
        for u in db.scalars(select(User).where(User.id.in_(user_ids), User.active.is_(True))):
            targets.append((u.email, u.name, u.id, ""))
    for g in db.scalars(select(Group).where(Group.id.in_(group_ids))) if group_ids else []:
        for u in g.members:
            if u.active:
                targets.append((u.email, u.name, u.id, g.name))
    for email in emails:
        user = db.scalar(select(User).where(User.email == email))
        targets.append((email, user.name if user else "", user.id if user else None, ""))
    added, skipped = 0, 0
    for email, name, uid, via in targets:
        if email in existing:
            skipped += 1
            continue
        existing.add(email)
        inv = FormInvite(email=email, name=name, user_id=uid, via=via, token=new_link_token())
        form.invites.append(inv)
        db.flush()
        if _send_invite(db, form, inv, actor, "form_invite", cfg):
            inv.invited_at = utcnow()
        added += 1
    return added, skipped, notify.mail_configured(cfg)


def remind(db, form: Form, actor: User, invites: list[FormInvite] | None = None) -> int:
    cfg = get_settings(db)
    count = 0
    for inv in invites if invites is not None else form.invites:
        if inv.submitted_at:
            continue
        if _send_invite(db, form, inv, actor, "form_reminder" if inv.invited_at else "form_invite", cfg):
            if inv.invited_at:
                inv.reminded_at = utcnow()
            else:
                inv.invited_at = utcnow()
            count += 1
    return count


def notify_new_response(db, form: Form, resp: FormResponse) -> None:
    """Mail an die Verantwortlichen, auf Wunsch mit CSV/JSON (diese Antwort oder alle)."""
    if not form.notify:
        return
    cfg = get_settings(db)
    recipients = []
    if form.owner and form.owner.active:
        recipients.append(form.owner.email)
    for addr in re.split(r"[,;\s]+", form.notify_to or ""):
        addr = addr.strip().lower()
        if addr and EMAIL_RE.match(addr) and addr not in recipients:
            recipients.append(addr)
    if not recipients:
        return
    all_responses = list(form.responses)
    number = next((n for n, r in enumerate(all_responses, start=1) if r.id == resp.id), len(all_responses))
    subject, body = mailtpl.render(db, "form_response", {
        "titel": form.title, "nummer": number, "anzahl": len(all_responses),
        "zeitpunkt": to_local(resp.created_at).strftime("%d.%m.%Y, %H:%M Uhr"),
        "von": respondent(resp), "antworten": answers_text(form, resp) if form.notify_answers else "",
        "link": f"{settings.portal_base_url}/forms/{form.id}/responses/{resp.id}"}, cfg)
    for addr in recipients:
        from . import form_mail
        form_mail.enqueue(db, form, resp, addr, subject, body, "form_response", cfg=cfg)


def confirm_to_respondent(db, form: Form, resp: FormResponse, email: str, name: str, request=None) -> None:
    if not form.confirm_mail or not email:
        return
    subject, body = mailtpl.render(db, "form_confirmation", {
        "name": name or email, "titel": form.title, "antworten": answers_text(form, resp),
        "zeitpunkt": to_local(resp.created_at).strftime("%d.%m.%Y, %H:%M Uhr")})
    from . import form_mail
    form_mail.enqueue(db, form, resp, email, subject, body, "form_confirmation", applicant=True, request=request, per_hour=5)


def respondent_email(form: Form, answers: dict) -> str:
    """Erste beantwortete E-Mail-Frage (für die Eingangsbestätigung bei öffentlichen Links)."""
    for q in questions(schema(form)):
        if q["type"] == "short" and q.get("subtype") == "email" and answers.get(q["id"]):
            return str(answers[q["id"]])
    return ""


def copy_form(db, form: Form, owner: User) -> Form:
    items = raw_schema(form)
    mapping = {}
    for item in items:  # neue IDs, damit nichts mit dem Original verwechselt wird
        mapping[item["id"]] = item["id"] = new_id()
    for item in items:   # Bedingungen auf die neuen IDs umstellen (auch Felder in Datenblöcken)
        for key in ("show_if", "required_if"):
            if item.get(key):
                item[key]["rules"] = [{**r, "q": mapping.get(r["q"]) or "_".join([mapping.get(r["q"].split("_", 1)[0], ""), *r["q"].split("_", 1)[1:]])}
                                      for r in item[key]["rules"]]
    clone = Form(owner_id=owner.id, title=(form.title + " (Kopie)")[:255], description=form.description,
                 schema_json=json.dumps(items, ensure_ascii=False), anonymous=form.anonymous,
                 multiple=form.multiple, submit_message=form.submit_message, confirm_mail=form.confirm_mail,
                 notify=form.notify, notify_answers=form.notify_answers, notify_json=form.notify_json,
                 notify_csv=form.notify_csv, notify_scope=form.notify_scope, active=False,
                 **{k: getattr(form, k) for k in ("notify_pdf", "notify_files", "pdf_uploads", "confirm_csv", "confirm_json", "confirm_pdf", "confirm_files")})
    db.add(clone)
    return clone


def template_items() -> list[dict]:
    """Startaufbau eines neuen Formulars."""
    return [{"id": new_id(), "type": "short", "title": "Name", "description": "", "required": True,
             "subtype": "text", "placeholder": ""},
            {"id": new_id(), "type": "short", "title": "E-Mail-Adresse", "description": "", "required": False,
             "subtype": "email", "placeholder": ""}]


def completed_form_ids(db, user: User, invites: list[FormInvite]) -> set[int]:
    """Existing identifiable survey responses for this member, including older
    submissions through the public link whose invite status was never updated.
    Anonymous surveys must not be linked back to a person's responses.
    """
    ids = {i.form_id for i in invites if i.form is not None
           and i.form.kind == "survey" and not i.form.anonymous}
    if not ids:
        return set()
    return set(db.scalars(select(FormResponse.form_id).where(
        FormResponse.form_id.in_(ids),
        or_(FormResponse.user_id == user.id,
            (FormResponse.source == "invite") & (FormResponse.email == user.email))
    ).distinct()).all())


def user_invites(db, user: User) -> list[FormInvite]:
    """Einladungen einer angemeldeten Person (über Konto oder E-Mail-Adresse)."""
    q = select(FormInvite).where((FormInvite.user_id == user.id) | (FormInvite.email == user.email))
    return list(db.scalars(q.order_by(FormInvite.id.desc())))


# --- Freigaben im Portal -------------------------------------------------------

VIEW, INVITE, EDIT, OWNER = 1, 2, 3, 4
LEVELS = {VIEW: ("Ergebnisse einsehen", "Antworten, Auswertung und Export ansehen"),
          INVITE: ("Einladen", "zusätzlich Teilnehmende einladen, erinnern und den öffentlichen Link verwalten"),
          EDIT: ("Bearbeiten", "zusätzlich Fragen und Einstellungen ändern; keine Löschrechte")}


def access_level(db, form: Form, user: User) -> int:
    """0 = kein Zugriff, 1–3 = Freigabestufe, 4 = Besitzer:in oder Admin."""
    if user.is_admin or form.owner_id == user.id:
        return OWNER
    group_ids = select(GroupMember.group_id).where(GroupMember.user_id == user.id)
    levels = db.scalars(select(FormShare.level).where(
        FormShare.form_id == form.id,
        (FormShare.user_id == user.id) | (FormShare.group_id.in_(group_ids))))
    return max(levels, default=0)


def shared_with(db, user: User) -> list[tuple[Form, int]]:
    """Formulare, die für die Person (direkt oder über eine Gruppe) freigegeben sind, mit Stufe."""
    group_ids = select(GroupMember.group_id).where(GroupMember.user_id == user.id)
    rows = db.execute(select(FormShare.form_id, FormShare.level).where(
        (FormShare.user_id == user.id) | (FormShare.group_id.in_(group_ids)))).all()
    best: dict[int, int] = {}
    for form_id, level in rows:
        best[form_id] = max(level, best.get(form_id, 0))
    found = db.scalars(select(Form).where(Form.id.in_(best), Form.owner_id.is_(None) | (Form.owner_id != user.id))).all() if best else []
    return sorted(((f, best[f.id]) for f in found), key=lambda x: x[0].updated_at, reverse=True)
