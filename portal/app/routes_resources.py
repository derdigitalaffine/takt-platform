"""Ressourcenbuchung – Verwaltung: Ressourcen pflegen, Belegung, Anfragen, Übergabe/Abnahme, interne und
Serienbuchungen, geteilte Kalender, Feiertage."""

import json
import logging
import re
import secrets
from datetime import date, datetime, timedelta

from fastapi import Depends, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import UploadFile  # das liefert request.form() (nicht fastapi.UploadFile)
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import forms as fm, holidays, links, payments as pay, photos, res_admin, res_clubs, res_wait, resources as rs, shares as sh
from . import resource_price_rules as price_rules
from .resource_room_bundles import ResourceRoomBundle, create_bundle, load_bundle
from .config import settings
from .db import (
    CustomHoliday, Group, Resource, ResourceBooking, ResourceCalendar, ResourceClosure, ResourceClub, ResourceExtra,
    ResourceCaretaker, ResourcePhoto, ResourceTariff, ResourceUnit, ResourceWait, User, get_settings, set_setting, to_local, utcnow,
)
from .main import app, check_csrf, current_user, enabled_modules, flash, get_db, redirect, render, require

logger = logging.getLogger(__name__)
res_user = require("resources")
PHOTO_TYPES = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
MAX_PHOTO = 25 * 1024 * 1024    # Handyfotos; gespeichert wird eine verkleinerte Fassung
MAX_PHOTOS = 40


def files_dir(resource_id: int):
    return settings.data_dir / "resources" / str(resource_id)

def _cleanup_removed_resource_files(resource_id: int, names: tuple[str, ...]) -> None:
    """Best-effort cleanup after the database no longer references these files."""
    for name in filter(None, names):
        try:
            (files_dir(resource_id) / name).unlink(missing_ok=True)
        except OSError:
            # The reference is already removed; do not report the committed change as failed.
            logger.warning("Bereinigung nach Ressourcen-Dateilöschung fehlgeschlagen (Ressource %s).", resource_id)


def _module_on() -> None:
    if "resources" not in enabled_modules():
        raise HTTPException(404, "Die Ressourcenbuchung ist auf diesem Server nicht eingeschaltet.")


def _res(db, rid: int, user: User, need: int) -> tuple[Resource, int]:
    _module_on()
    res = db.get(Resource, rid)
    lvl = rs.level(db, user, res)
    if res is None or lvl == 0:
        raise HTTPException(404, "Ressource nicht gefunden.")
    if lvl < need:
        raise HTTPException(403, "Für diese Aktion reicht Ihre Freigabe für die Ressource nicht aus.")
    return res, lvl


def _booking(db, bid: int, user: User, need: int) -> tuple[ResourceBooking, int]:
    b = db.get(ResourceBooking, bid)
    if b is None:
        raise HTTPException(404, "Buchung nicht gefunden.")
    _, lvl = _res(db, b.resource_id, user, need)
    if b.status in rs.NO_SETTLEMENT_STATES and lvl < 3:
        raise HTTPException(404, "Buchung nicht gefunden.")
    return b, lvl


def _users(db):
    return db.scalars(select(User).where(User.active.is_(True)).order_by(User.name)).all()


def _groups(db):
    return db.scalars(select(Group).order_by(Group.name)).all()


# --- Übersicht -----------------------------------------------------------------------------

VIEWS = ("karten", "tabelle")


def list_view(request: Request, cookie: str) -> tuple[str, bool]:
    """Ansicht einer Liste (Karten oder Tabelle): aus ?ansicht=…, sonst wie zuletzt gewählt (Cookie).
    Gibt (Ansicht, neu gewählt) zurück – bei neu gewählt das Cookie mit remember_view setzen."""
    chosen = request.query_params.get("ansicht", "")
    if chosen in VIEWS:
        return chosen, True
    saved = request.cookies.get(cookie, "")
    return (saved if saved in VIEWS else "karten"), False


def remember_view(response, cookie: str, view: str):
    response.set_cookie(cookie, view, max_age=365 * 86400, httponly=True, samesite="lax", secure=settings.secure_cookies)
    return response


@app.get("/resources")
def resources_list(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    _module_on()
    items = rs.visible(db, user)
    if not items and not user.can("resources"):
        raise HTTPException(403, "Für „Ressourcen“ fehlt die Berechtigung. Bitte wenden Sie sich an die Verwaltung des Portals.")
    managed = [r.id for r, lvl in items if lvl >= 3]
    counts = rs.booking_counts(db, managed)
    requests_by = {}
    for b in counts["requested"]:
        requests_by[b.resource_id] = requests_by.get(b.resource_id, 0) + 1
    next_by: dict[int, ResourceBooking] = {}
    ids = [r.id for r, _lvl in items]
    if ids:
        for b in db.scalars(select(ResourceBooking).where(
                ResourceBooking.resource_id.in_(ids), ResourceBooking.status.in_(("requested", "confirmed")),
                ResourceBooking.ends_at >= utcnow()).order_by(ResourceBooking.starts_at)):
            next_by.setdefault(b.resource_id, b)
    q = request.query_params.get("q", "").strip()[:200]
    if q:
        needle = q.casefold()
        items = [(r, lvl) for r, lvl in items if needle in " ".join((r.name or "", r.category or "", r.location or "")).casefold()]
    # Only offer organizations attached to resources the user can already see.
    organizations = sorted({r.provider_id: r.provider.name for r, _ in rs.visible(db, user)
                            if r.provider_id and r.provider}.items(), key=lambda pair: pair[1].casefold())
    organization = request.query_params.get("organization", "").strip()
    if organization:
        items = [(r, lvl) for r, lvl in items if str(r.provider_id or "") == organization]
    view, chosen = list_view(request, "jsm_res_view")
    response = render(request, "resources.html", user, items=items, counts=counts, money=pay.money, view=view, q=q,
                      organizations=organizations, organization=organization,
                      requests_by=requests_by, next_by=next_by, modes=rs.MODES, statuses=rs.STATUSES, when=rs.when_text,
                      unit_label=rs.unit_label, unit_ids=rs.unit_ids)
    return remember_view(response, "jsm_res_view", view) if chosen else response


@app.get("/resources/new")
def resource_new(request: Request, user: User = Depends(res_user), db: Session = Depends(get_db)):
    _module_on()
    from . import orgs
    return render(request, "resource_new.html", user, org_options=orgs.options(db), presets=res_admin.PRESETS, groups=_groups(db))


@app.post("/resources/new", dependencies=[Depends(check_csrf)])
async def resource_create(request: Request, user: User = Depends(res_user), db: Session = Depends(get_db)):
    """Einrichtungsassistent: Vorlage, Name, Ort, Größe, Preis und Zuständigkeit – der Rest in den Reitern."""
    _module_on()
    data = await request.form()
    text = lambda k, n=255: " ".join(str(data.get(k, "")).split())[:n]  # noqa: E731
    name = text("name", 200)
    if not name:
        flash(request, "Bitte einen Namen angeben.", "error")
        return redirect("/resources/new")
    res = Resource(owner_id=user.id, name=name, category=text("category", 80), slug=rs.unique_slug(db, name),
                   manager_user_id=user.id, active=False, location=text("location"),
                   capacity=_int(data.get("capacity"), 0, 100000, 0))
    pid = str(data.get("provider_id", "") or "")
    from .db import Organization
    res.provider_id = int(pid) if pid.isdigit() and db.get(Organization, int(pid)) else None
    db.add(res)
    keep = [int(x) for x in data.getlist("extras_keep") if str(x).isdigit()]
    res_admin.apply_preset(res, str(data.get("preset", "empty")), keep_extras=keep if "price_day" in data else None)
    # Preise und Kaution wie im Assistenten angezeigt übernehmen (leer = kostenlos bzw. keine Kaution)
    if any(k in data for k in ("price_day", "price_block", "price_hour")):
        for m in ("day", "block", "hour"):
            raw = str(data.get(f"price_{m}", "") or "").strip()
            setattr(res, f"price_{m}", (pay.parse_amount(raw) or 0) if raw else 0)
        raw = str(data.get("deposit", "") or "").strip()
        res.deposit_cents = (pay.parse_amount(raw) or 0) if raw else 0
    gid = str(data.get("manager_group_id", ""))
    res.manager_group_id = int(gid) if gid.isdigit() and db.get(Group, int(gid)) else None
    mailbox = str(data.get("mailbox", "")).strip().lower()[:255]
    res.mailbox = mailbox if re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", mailbox) else ""
    db.flush()
    res.tariffs.append(ResourceTariff(name="Standard", percent=100, position=0))
    db.commit()
    flash(request, "Ressource angelegt. Die Checkliste zeigt, was vor dem Freischalten noch fehlt.")
    return redirect(f"/resources/{res.id}/edit?neu=1")


@app.get("/resources/{rid:int}")
def resource_detail(request: Request, rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    res, lvl = _res(db, rid, user, 1)
    upcoming = db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id == res.id,
                                                        ResourceBooking.status.in_(("requested", "confirmed")),
                                                        ResourceBooking.ends_at > utcnow())
                          .order_by(ResourceBooking.starts_at).limit(50)).all()
    waits = db.scalars(select(ResourceWait).where(ResourceWait.resource_id == res.id,
                                                  ResourceWait.status.in_(("waiting", "offered", "unconfirmed", "priority")))
                       .order_by(ResourceWait.starts_at, ResourceWait.created_at)).all() if lvl >= 2 else []
    return render(request, "resource.html", user, res=res, level=lvl, upcoming=upcoming, statuses=rs.STATUSES,
                  waits=waits, wait_statuses=res_wait.STATUSES, wait_when=res_wait.when, wait_priority=res_wait.is_priority,
                  when=rs.when_text, unit_label=rs.unit_label, unit_ids=rs.unit_ids, money=pay.money,
                  share_levels=sh.LEVELS["resource"], users=_users(db) if lvl == 4 else [],
                  groups=_groups(db) if lvl == 4 else [], public_link=f"{links.base('resources')}/r/{res.slug}")


@app.get("/resources/{rid:int}/events.json")
def resource_events(request: Request, rid: int, start: str = "", end: str = "", user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    res, lvl = _res(db, rid, user, 1)
    s, e = _range(start, end)
    events = rs.calendar_events(db, [res], s, e, "full" if lvl >= 2 else "title", True, staff_links=True)
    return JSONResponse(rs.fc_events(events), headers={"Cache-Control": "no-store"})


def _range(start: str, end: str) -> tuple[datetime, datetime]:
    try:
        s = datetime.fromisoformat(start[:19]) if start else utcnow() - timedelta(days=31)
        e = datetime.fromisoformat(end[:19]) if end else utcnow() + timedelta(days=62)
    except ValueError:
        s, e = utcnow() - timedelta(days=31), utcnow() + timedelta(days=62)
    s, e = s.replace(tzinfo=None), e.replace(tzinfo=None)
    if e - s > timedelta(days=400):
        e = s + timedelta(days=400)
    return s - timedelta(days=1), e + timedelta(days=1)


# --- Bearbeiten ----------------------------------------------------------------------------

@app.get("/resources/{rid:int}/edit")
def resource_edit(request: Request, rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    res, lvl = _res(db, rid, user, 3)
    from . import dms
    dms_areas = []
    if "dms" in enabled_modules():
        by_id = {a.id: a for a in dms.areas(db)}
        dms_areas = [(a, dms.label(a, by_id)) for a, _ in dms.tree(db)]
    rule_refs = price_rules.list_rules(db, res)
    ruled_units = {row.room_unit_id for row in rule_refs}
    ruled_tariffs = {row.tariff_id for row in rule_refs}
    bundled_tariffs = price_rules.bundled_tariff_ids(db, res)
    editor = {
        "units": [{"id": u.id, "name": u.name, "description": u.description, "capacity": u.capacity,
                   "price_rule_linked": u.id in ruled_units,
                   **{k: rs.money_input(getattr(u, k)) for k in ("price_day", "price_block", "price_hour", "wkd_day", "wkd_block", "wkd_hour")}}
                  for u in res.parts],
        "tariffs": [{"id": t.id, "name": t.name, "percent": t.percent, "description": t.description,
                     "needs_proof": t.needs_proof, "price_rule_linked": t.id in ruled_tariffs,
                     "bundle_price_rule_linked": t.id in bundled_tariffs}
                    for t in res.tariffs],
        "extras": [{"id": x.id, "name": x.name, "description": x.description, "price": (rs.money_input(x.price_cents) or "0,00") if res.price_rule_mode=="rules" and x.per!="tier" else rs.money_input(x.price_cents), "per": x.per,
                    "stock": x.stock, "max_qty": x.max_qty, "mandatory": x.mandatory, "active": x.active, "per_n": x.per_n or "",
                    "tiers": rs.tiers_text(rs.tiers(x)), "min": rs.money_input(x.min_cents), "max": rs.money_input(x.max_cents),
                    "cancel_rule": x.cancel_rule, "cancel_days": x.cancel_days or ""} for x in res.extras],
        "blocks": rs.blocks(res), "hours": rs.hours(res), "fields": rs.fields(res), "per": rs.EXTRA_PER,
        "cancelRules": rs.CANCEL_RULES,
        "requestTypes": {k: fm.TYPES[k][:2] for k in ("short", "long", "radio", "checkbox", "dropdown", "date", "file")},
        "subtypes": fm.SUBTYPES,
    }
    from . import orgs
    laws_list = []
    if "laws" in enabled_modules():
        from .db import LawText
        laws_list = db.scalars(select(LawText).order_by(LawText.title)).all()
    return render(request, "resource_edit.html", user, res=res, level=lvl, photo_list=_photo_list(res),
                  laws=laws_list, legal=rs.legal_raw(res), legal_roles=rs.LEGAL_ROLES,
                  all_caretakers=db.scalars(select(ResourceCaretaker).order_by(ResourceCaretaker.name)).all(), editor=editor, modes=rs.MODES, users=_users(db),
                  org_options=orgs.options(db),
                  checklist=res_admin.checklist(res), fresh=request.query_params.get("neu") == "1",
                  groups=_groups(db), dms_areas=dms_areas, price=rs.money_input, pay_methods=pay.METHODS,
                  closures=[(c, (to_local(c.ends_at) - timedelta(seconds=1)).date()) for c in res.closures])


# Die beratende Preisauskunft ist bewusst ein eigener Verwaltungsweg ohne Aufruf der Buchungsquote.
@app.get("/resources/{rid:int}/preisregeln")
def resource_price_rules(request: Request, rid: int, regel: int | None = None,
                         user: User = Depends(current_user), db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 3)
    rules = price_rules.list_rules(db, res)
    selected = next((row for row in rules if row.id == regel), None)
    if regel is not None and selected is None:
        raise HTTPException(404, "Preisregel nicht gefunden.")
    return _price_rule_page(request, db, user, res, rules, selected=selected, probe=request.query_params)


def _native_price_comparison(db, res, data, exact):
    """Compare only the current native rent line to a checked advisory amount."""
    if exact["amount_cents"] is None:
        return None
    room_ids = {int(value) for value in data["units"]} or None
    if room_ids and len(res.parts) == 1:
        return {"message": "Der aktuelle Rechner behandelt den einzigen Teilraum als Gesamtbuchung."}
    current = rs.quote(db, res, data, staff=True)
    tariff = current["tariff"]
    rents = [line for line in current["lines"] if line["kind"] == "rent"]
    if (current["unit_ids"] != room_ids or tariff is None or str(tariff.id) != data["tariff"]
            or len(rents) != 1 or rents[0]["qty"] != 1):
        return {"message": "Für diesen Tag und diese Auswahl liefert der aktuelle Rechner keinen vergleichbaren Tagessatz."}
    native = rents[0]["cents"]
    if native == 0:
        message = "Der aktuelle Rechner liefert 0,00 €. Daraus folgt keine Freigabe zur unentgeltlichen Buchung."
    elif native == exact["amount_cents"]:
        message = "Der Betrag stimmt für diese Auswahl überein. Das prüft nicht die übrigen Tarifregeln."
    else:
        message = "Der hinterlegte Regelsatz und der aktuelle Buchungsgrundpreis weichen voneinander ab."
    return {"amount_cents": native, "message": message}


def _price_rule_page(request, db, user, res, rules, *, selected=None, probe=None, draft=None, error=""):
    sources = price_rules.source_choices(db, res) if "laws" in enabled_modules() else {}
    rooms = price_rules.room_choices(res)
    preview, probe_error = None, ""
    comparison = None
    applied_rent = None
    booking_base = bool(probe and probe.get("probe_mode") == "booking_base")
    # The current source still has to be checked on every request.
    fingerprints: dict[int, str] = {}
    if probe and "am" in probe:
        try:
            if booking_base:
                room_fields = probe.getlist("room_key")
                tariff_fields = probe.getlist("tariff_id")
                if len(room_fields) != 1 or len(tariff_fields) != 1 or not room_fields[0]:
                    raise ValueError("Bitte genau eine Raumoption und eine Tarifgruppe wählen.")
                if (probe.get("folge_nutzung") or "").strip():
                    raise ValueError("Für mehrere Nutzungstage bitte „Tagessätze prüfen“ wählen.")
                whole = room_fields[0] == "all"
                data = {"mode": "day", "date_from": probe.get("am"), "date_to": probe.get("bis"),
                        "room_scope": "whole" if whole else "unit", "units": [] if whole else room_fields,
                        "tariff": tariff_fields[0], "usage": probe.get("usage")}
                preview = price_rules.booking_base_preview(res, data, rules, sources, fingerprints=fingerprints)
                comparison = _native_price_comparison(db, res, data, preview)
                prepared = price_rules.quote_reviewed_day(db, res, data, rules, sources,
                                                          fingerprints=fingerprints)
                if prepared and prepared["ok"]:
                    rents = [row for row in prepared["lines"] if row["kind"] == "rent"]
                    if len(rents) == 1:
                        applied_rent = rents[0]["cents"]
            else:
                preview = price_rules.preview_days(res, probe, rules, sources, fingerprints=fingerprints)
        except ValueError as exc:
            probe_error = str(exc)
    if draft is None:
        draft = {} if selected is None else {
            **{name: getattr(selected, name) for name in ("room_key", "usage", "state", "valid_from",
                                                          "valid_until", "source_locator")},
            "tariff_id": str(selected.tariff_id), "source": f"{selected.law_id}:{selected.source_anchor}",
            "amount": rs.money_input(selected.amount_cents) if selected.state == "fixed" else "",
            **price_rules.policies.form_values(selected.policy_json),
        }
    return render(request, "resource_price_rules.html", user, res=res, rules=rules, selected=selected, form=draft,
                  rooms=rooms, sources=sources, error=error, probe=probe or {}, probe_error=probe_error, quote=preview,
                  booking_base=booking_base, comparison=comparison, applied_rent=applied_rent,
                  states=price_rules.EDITOR_STATES, extra_choices={str(x.id):x.name for x in res.extras if x.active}, tariffs={tariff.id: tariff.name for tariff in res.tariffs},
                  statuses={row.id: price_rules.row_status(row, sources, rooms, fingerprints=fingerprints)
                            for row in rules},
                  money=pay.money)


@app.post("/resources/{rid:int}/preisregeln", dependencies=[Depends(check_csrf)])
async def resource_price_rule_save(request: Request, rid: int, user: User = Depends(current_user),
                                    db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 3)
    raw = await request.form()
    # Eine Datei kann kein Preisregel-Feld sein.
    data = {key: value for key, value in raw.items() if isinstance(value, str)}
    if any(len(raw.getlist(key)) != 1 for key in raw):
        raise HTTPException(422, "Bitte jedes Preisfeld genau einmal ausfüllen.")
    db.execute(update(Resource).where(Resource.id == rid).values(id=Resource.id).execution_options(synchronize_session=False))
    db.expire(res)
    res, _ = _res(db, rid, user, 3)
    rules = price_rules.list_rules(db, res)
    rule_id = data.get("rule_id", "")
    selected = next((row for row in rules if str(row.id) == rule_id), None)
    if rule_id and selected is None:
        raise HTTPException(404, "Preisregel nicht gefunden.")
    if data.get("action") == "delete" and selected is not None:
        if selected.policy_json and data.get("policy_revision") != price_rules.policies.digest(selected.policy_json):
            db.rollback()
            return _price_rule_page(request, db, user, res, rules, selected=selected, error="Die komplexe Preisregel wurde inzwischen geändert. Bitte neu öffnen.")
        db.delete(selected)
        db.commit()
        flash(request, "Preisregel entfernt. Buchungspreise sind unverändert.", "success")
        return redirect(f"/resources/{rid}/preisregeln")
    sources = price_rules.source_choices(db, res) if "laws" in enabled_modules() else {}
    try:
        if selected is None and len(rules) >= price_rules.MAX_RULES:
            raise ValueError("Für diese Ressource sind bereits zu viele Preisregeln hinterlegt.")
        values = price_rules.validate(res, data, sources, rules, editing_id=selected.id if selected else None)
        if selected is None:
            db.add(price_rules.ResourcePriceRule(resource_id=rid, **values))
        else:
            for key, value in values.items():
                setattr(selected, key, value)
        db.commit()
    except (ValueError, IntegrityError) as exc:
        db.rollback()
        reason = "Diese Preisregel wurde zwischenzeitlich geändert. Bitte erneut prüfen." if isinstance(exc, IntegrityError) else str(exc)
        return _price_rule_page(request, db, user, res, rules, selected=selected, draft=data, error=reason)
    flash(request, "Preisregel gespeichert. Buchungspreise sind unverändert.", "success")
    return redirect(f"/resources/{rid}/preisregeln")


BUNDLE_PRICE_PATH = "/resources/{rid:int}/raumbuendelpreise"
BUNDLE_PRICE_FIELDS = {"tariff_id", "usage", "state", "amount", "valid_from", "valid_until",
                       "source", "source_locator"}
BUNDLE_POLICY_FIELDS = price_rules.policies.POLICY_FORM_KEYS


def _bundle_price_page(request, db, user, res, *, data=None, selected_rooms=(), error="", probe=None):
    sources = price_rules.source_choices(db, res) if "laws" in enabled_modules() else {}
    names = {room.id: room.name for room in res.parts}
    tariff_names = {tariff.id: tariff.name for tariff in res.tariffs}
    rules = db.scalars(select(price_rules.ResourceBundlePriceRule).where(
        price_rules.ResourceBundlePriceRule.resource_id == res.id
    ).order_by(price_rules.ResourceBundlePriceRule.valid_from,
               price_rules.ResourceBundlePriceRule.id)).all()
    bundles = {}
    fingerprints = {}
    saved = []
    for rule in rules:
        if rule.bundle_id not in bundles:
            try:
                bundle = load_bundle(db, res.id, rule.bundle_id)
            except ValueError:
                bundle = None
            bundles[rule.bundle_id] = (
                [names[unit] for unit in bundle.room_unit_ids]
                if bundle and set(bundle.room_unit_ids) <= names.keys() else []
            )
        rooms = bundles[rule.bundle_id]
        source_url = price_rules.current_source(rule, sources, fingerprints=fingerprints) if rooms else ""
        saved.append({"rule": rule, "rooms": rooms, "source_url": source_url,
                      "policy_revision": price_rules.policies.digest(rule.policy_json),
                      "status": ("Raumbündel erneut prüfen" if not rooms else
                                 "Rechtsquelle erneut prüfen" if not source_url else
                                 price_rules.row_status(rule, sources, {rule.room_key}, fingerprints=fingerprints))})
    choices = {key: " + ".join(rooms) for key, rooms in bundles.items() if rooms}
    outcome = None
    if probe:
        try:
            keys = {"bundle", "tariff_id", "usage", "am"}
            allowed = keys | {"bis", "folge_nutzung"}
            if (not keys <= set(probe) <= allowed or any(len(probe.getlist(key)) != 1 for key in probe)
                    or not re.fullmatch(r"[1-9][0-9]{0,18}", probe["bundle"])
                    or any(len(probe.get(key, "")) > 80 for key in ("usage", "folge_nutzung"))):
                raise ValueError("Bitte genau ein Bündel, eine Tarifgruppe, eine Nutzungsart und einen gültigen Zeitraum wählen.")
            outcome = price_rules.probe_bundle_days(db, res, int(probe["bundle"]), dict(probe), sources)
        except ValueError as exc:
            outcome = {"label": str(exc)}
    response = render(request, "resource_bundle_prices.html", user, res=res, room_names=names,
                      tariffs=tariff_names, sources=sources, saved=saved, states=price_rules.EDITOR_STATES, extra_choices={str(x.id):x.name for x in res.extras if x.active},
                      data=data or {}, selected_rooms=selected_rooms, error=error, money=pay.money,
                      bundle_choices=choices, bundle_probe=probe or {}, bundle_outcome=outcome)
    response.headers["Cache-Control"] = "no-store"
    if error:
        response.status_code = 422
    return response


@app.get(BUNDLE_PRICE_PATH)
def resource_bundle_prices(request: Request, rid: int, user: User = Depends(current_user),
                           db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 3)
    return _bundle_price_page(request, db, user, res, probe=request.query_params)


@app.post(BUNDLE_PRICE_PATH, dependencies=[Depends(check_csrf)])
async def resource_bundle_prices_save(request: Request, rid: int, user: User = Depends(current_user),
                                     db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 3)
    raw = await request.form()
    fields = {key: value for key, value in raw.items() if isinstance(value, str) and key in BUNDLE_PRICE_FIELDS | BUNDLE_POLICY_FIELDS}
    room_values = raw.getlist("rooms")
    selected = {value for value in room_values if isinstance(value, str)}
    deleting = "remove_rule" in raw
    try:
        if deleting:
            value = raw.get("remove_rule")
            if (not {"csrf","remove_rule"} <= set(raw) <= {"csrf","remove_rule","policy_revision"} or len(raw.getlist("remove_rule")) != 1
                    or not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", value)
                    or int(value) >= 2**63):
                raise ValueError("Bitte genau eine vorhandene Bündelpreisregel wählen.")
        else:
            if (not BUNDLE_PRICE_FIELDS | {"csrf", "rooms"} <= set(raw) <= BUNDLE_PRICE_FIELDS | BUNDLE_POLICY_FIELDS | {"csrf", "rooms"}
                    or not BUNDLE_PRICE_FIELDS <= set(fields)
                    or any(len(raw.getlist(key)) != 1 or key not in fields for key in set(raw) - {"csrf","rooms"})):
                raise ValueError("Bitte eine Regel mit genau einer Angabe je Preisfeld ausfüllen.")
            if "laws" not in enabled_modules():
                raise ValueError("Für Bündelpreise muss das Ortsrecht verfügbar sein.")
            if (not 2 <= len(room_values) <= 50 or any(not isinstance(room, str)
                    or not re.fullmatch(r"[1-9][0-9]{0,18}", room) for room in room_values)):
                raise ValueError("Bitte zwei bis 50 verschiedene Teilräume dieser Ressource auswählen.")
        # Serialize the write with other bundle and rule operations, then check live rights again.
        lock = db.execute(update(Resource).where(Resource.id == rid).values(id=Resource.id)
                          .execution_options(synchronize_session=False))
        if lock.rowcount != 1:
            raise HTTPException(404, "Ressource nicht gefunden.")
        db.expire(res)
        res, _ = _res(db, rid, user, 3)
        if deleting:
            rule = db.scalar(select(price_rules.ResourceBundlePriceRule).where(
                price_rules.ResourceBundlePriceRule.id == int(value),
                price_rules.ResourceBundlePriceRule.resource_id == rid,
            ))
            if rule is None:
                raise HTTPException(404, "Bündelpreisregel nicht gefunden.")
            if rule.policy_json and raw.get("policy_revision") != price_rules.policies.digest(rule.policy_json):
                raise ValueError("Die komplexe Preisregel wurde inzwischen geändert. Bitte neu öffnen.")
            bundle_id = rule.bundle_id
            db.delete(rule)
            db.flush()
            if db.scalar(select(price_rules.ResourceBundlePriceRule.id).where(
                price_rules.ResourceBundlePriceRule.resource_id == rid,
                price_rules.ResourceBundlePriceRule.bundle_id == bundle_id,
            ).limit(1)) is None:
                bundle = db.get(ResourceRoomBundle, bundle_id)
                if bundle is not None:
                    db.delete(bundle)
        else:
            bundle = create_bundle(db, rid, [int(room) for room in room_values])
            price_rules.store_bundle_rule(db, res, bundle.id, fields)
        db.commit()
    except (ValueError, IntegrityError) as exc:
        db.rollback()
        reason = "Bündelpreis zwischenzeitlich geändert. Bitte nochmals prüfen." if isinstance(exc, IntegrityError) else str(exc)
        return _bundle_price_page(request, db, user, res, data=fields, selected_rooms=selected, error=reason)
    except HTTPException:
        db.rollback()
        raise
    flash(request, ("Bündelpreis entfernt." if deleting else "Bündelpreis gespeichert.")
          + " Buchungspreise sind unverändert.", "success")
    return redirect(f"/resources/{rid}/raumbuendelpreise")


def _clean_list(raw: str, limit: int = 100) -> list:
    try:
        data = json.loads(raw or "[]")
    except ValueError:
        return []
    return data[:limit] if isinstance(data, list) else []


def _int(v, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return default


@app.post("/resources/{rid:int}/edit", dependencies=[Depends(check_csrf)])
async def resource_save(request: Request, rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    res, lvl = _res(db, rid, user, 3)
    data = await request.form()
    parts = _clean_list(str(data.get("units_json", "")), 50)
    tariffs = _clean_list(str(data.get("tariffs_json", "")), 20)
    live_part_ids, live_tariff_ids = _retained_ids(parts), _retained_ids(tariffs)
    rules = price_rules.list_rules(db, res)
    missing_parts = {row.room_unit_id for row in rules if row.room_unit_id is not None} - live_part_ids
    missing_tariffs = {row.tariff_id for row in rules} - live_tariff_ids
    missing_bundled = price_rules.bundled_tariff_ids(db, res) - live_tariff_ids
    if missing_bundled:
        used_names = [t.name for t in res.tariffs if t.id in missing_bundled]
        flash(request, "Nicht gespeichert: Bündelpreisregeln verweisen noch auf " + ", ".join(used_names[:8])
              + ". Solange die Verknüpfung besteht, können diese Tarife nicht entfernt werden.", "error")
        return redirect(f"/resources/{rid}/edit")
    if missing_parts or missing_tariffs:
        used_names = [p.name for p in res.parts if p.id in missing_parts] + [t.name for t in res.tariffs if t.id in missing_tariffs]
        flash(request, "Nicht gespeichert: Preisregeln verweisen noch auf " + ", ".join(used_names[:8])
              + ". Bitte zuerst die betroffenen Preisregeln prüfen und umstellen oder entfernen.", "error")
        return redirect(f"/resources/{rid}/edit")
    original, desired = data.get("online_price_review_original"), data.get("online_price_review")
    revision = data.get("online_price_review_revision")
    requested_rule_mode = res.price_rule_mode
    if (original in ("0", "1", "2") and desired in ("0", "1", "2") and original != desired
            and isinstance(revision, str) and re.fullmatch(r"[0-9]{1,18}", revision)
            and all(len(data.getlist(key)) == 1 for key in (
                "online_price_review_original", "online_price_review", "online_price_review_revision"))):
        # Rule requests remain paused in an older binary. A deliberate stop
        # is required before switching back to the legacy percentage model.
        if original == "2" and desired == "0":
            flash(request, "Bitte Regelpreise zunächst pausieren und den Altpreisstand getrennt prüfen.", "error")
            return redirect(f"/resources/{rid}/edit#preise")
        requested_rule_mode = "rules" if desired == "2" else "legacy"
        changed = db.execute(update(Resource).where(
            Resource.id == rid, Resource.online_price_review.is_(original != "0"),
            Resource.price_rule_mode == ("rules" if original == "2" else "legacy"),
            Resource.online_price_review_revision == int(revision)
        ).values(online_price_review=desired != "0", price_rule_mode=requested_rule_mode,
                 online_price_review_revision=Resource.online_price_review_revision + 1
                 ).execution_options(synchronize_session=False))
        if changed.rowcount != 1:
            db.rollback()
            flash(request, "Nicht gespeichert: Der Status der Online-Anfragen wurde inzwischen geändert. "
                  "Bitte den aktuellen Stand prüfen.", "error")
            return redirect(f"/resources/{rid}/edit#preise")
    rule_units=data.getlist("units")
    if requested_rule_mode == "rules" and (
            data.get("mode") != "request" or not rule_units or len(rule_units)!=len(set(rule_units))
            or not set(rule_units)<=set(rs.MODES)):
        db.rollback()
        flash(request, "Belegte Regelpreise benötigen eine eindeutige Buchungsart mit Freigabe durch die Verwaltung.", "error")
        return redirect(f"/resources/{rid}/edit#preise")
    if requested_rule_mode=="rules" and "block" in rule_units:
        block_rows=_clean_list(str(data.get("blocks_json","")),20)
        if not block_rows or any(not isinstance(b,dict) or not isinstance(b.get("start"),str) or not isinstance(b.get("end"),str)
                or not rs.TIME_RE.fullmatch(b["start"]) or not rs.TIME_RE.fullmatch(b["end"]) or b["start"]==b["end"]
                or not isinstance(b.get("id",""),str) for b in block_rows):
            db.rollback()
            flash(request,"Bitte mindestens einen eindeutigen Zeitblock mit Beginn und Ende anlegen.","error")
            return redirect(f"/resources/{rid}/edit#preise")
        supplied_ids=[b["id"][:12] for b in block_rows if b.get("id")]
        if len(supplied_ids)!=len(set(supplied_ids)):
            db.rollback()
            flash(request,"Zeitblock-Zuordnungen sind doppelt. Bitte einzeln prüfen.","error")
            return redirect(f"/resources/{rid}/edit#preise")
    strict_extras=requested_rule_mode=="rules"
    extra_rows=_clean_list(str(data.get("extras_json","")),60)
    referenced_extra_ids=price_rules.overridable_extra_ids(price_rules.native_rule_rows(db,res))
    if "extras_json" in data or not strict_extras:
        retained_extra_ids={row["id"] for row in extra_rows if isinstance(row,dict) and type(row.get("id")) is int
                           and str(row.get("name","")).strip() and row.get("active",True) is not False}
        if referenced_extra_ids-retained_extra_ids:
            db.rollback()
            flash(request,"Nicht gespeichert: Eine belegte Preisregel benötigt noch die entfernte oder deaktivierte Zusatzleistung.","error")
            return redirect(f"/resources/{rid}/edit#extras")
    if strict_extras and "extras_json" in data:
        try:
            if not isinstance(json.loads(str(data["extras_json"])),list):
                raise ValueError("Zusatzleistungen erneut prüfen.")
            for row in extra_rows:
                if isinstance(row,dict) and str(row.get("name","")).strip() and row.get("active",True) is not False:
                    _validate_rule_extra_form(row)
        except (ValueError,TypeError) as exc:
            db.rollback()
            flash(request,"Nicht gespeichert: "+str(exc),"error")
            return redirect(f"/resources/{rid}/edit#extras")
    text = lambda k, n=255: " ".join(str(data.get(k, "")).split())[:n]  # noqa: E731
    res.name = text("name", 200) or res.name
    res.category = text("category", 80)
    if "provider_id" in data:
        pid = str(data.get("provider_id", "") or "")
        from .db import Organization
        res.provider_id = int(pid) if pid.isdigit() and db.get(Organization, int(pid)) else None
    res.description = str(data.get("description", "")).replace("\r\n", "\n").strip()[:10000]
    res.equipment = str(data.get("equipment", "")).replace("\r\n", "\n").strip()[:5000]
    res.location = text("location")
    for key in ("lat", "lon"):
        try:
            v = float(str(data.get(key, "")).replace(",", "."))
            setattr(res, key, round(v, 6) if (-90 <= v <= 90 if key == "lat" else -180 <= v <= 180) else None)
        except ValueError:
            setattr(res, key, None)
    res.capacity = _int(data.get("capacity"), 0, 100000, 0)
    new_slug = rs.slug(text("slug", 80) or res.name)
    res.slug = rs.unique_slug(db, new_slug, res.id)
    res.active, res.public = data.get("active") == "1", data.get("public") == "1"
    res.mode = "instant" if data.get("mode") == "instant" else "request"
    res.units = ",".join(m for m in rs.MODES if m in data.getlist("units")) or "day"
    res.slot_minutes = _int(data.get("slot_minutes"), 5, 1440, 60)
    res.min_minutes = _int(data.get("min_minutes"), 0, 10080, 60)
    res.max_minutes = _int(data.get("max_minutes"), 0, 10080, 0)
    res.max_days = _int(data.get("max_days"), 1, 60, 3)
    res.min_notice_hours = _int(data.get("min_notice_hours"), 0, 24 * 365, 48)
    res.max_advance_days = _int(data.get("max_advance_days"), 1, 3650, 365)
    res.buffer_before = _int(data.get("buffer_before"), 0, 1440, 0)
    res.buffer_after = _int(data.get("buffer_after"), 0, 1440, 0)
    for key in ("price_day", "price_block", "price_hour", "wkd_day", "wkd_block", "wkd_hour", "deposit_cents"):
        setattr(res, key, rs.parse_cents(data.get(key, "")))
    if data.get("price_hour_started_present") == "1":
        res.price_hour_started = data.get("price_hour_started") == "1"
    res.pay_methods = ",".join(m for m in ("paypal", "transfer", "cash", "epaybl") if m in data.getlist("pay_methods")) or "transfer"
    deposit_methods = [m for m in ("cash", "transfer", "paypal", "epaybl") if m in data.getlist("deposit_methods")]
    preferred = str(data.get("deposit_method", "cash"))
    if preferred not in ("cash", "transfer", "paypal", "epaybl"):
        preferred = "cash"
    res.deposit_guest_choice = data.get("deposit_guest_choice") == "1"
    res.deposit_methods = ",".join([preferred] + [m for m in deposit_methods if m != preferred])
    res.pay_days = _int(data.get("pay_days"), 1, 90, 7)
    res.cost_center = text("cost_center", 120)
    res.self_cancel = data.get("self_cancel") == "1"
    res.cancel_free_days = _int(data.get("cancel_free_days"), 0, 365, 14)
    res.cancel_fee_percent = _int(data.get("cancel_fee_percent"), 0, 100, 0)
    res.terms_text = str(data.get("terms_text", "")).replace("\r\n", "\n").strip()[:20000]
    if "legal_law" in data:
        res.legal_json = json.dumps(rs.clean_legal(db, data.getlist("legal_law"), data.getlist("legal_para"),
                                                   data.getlist("legal_role"), data.getlist("legal_accept")))
    res.remind_days = _int(data.get("remind_days"), 0, 30, 2)
    res.remind_staff_days = _int(data.get("remind_staff_days"), 0, 30, 1)
    res.remind_text = str(data.get("remind_text", "")).replace("\r\n", "\n").strip()[:5000]
    res.waitlist = data.get("waitlist") == "1"
    if data.get("caretakers_present"):
        for key in ("deposit_release", "protocol_to_booker", "protocol_to_staff", "caretaker_public", "caretaker_remind"):
            setattr(res, key, data.get(key) == "1")
        ids = {int(x) for x in data.getlist("caretakers") if str(x).isdigit()}
        res.caretakers = list(db.scalars(select(ResourceCaretaker).where(ResourceCaretaker.id.in_(ids)))) if ids else []
    uid, gid = str(data.get("manager_user_id", "")), str(data.get("manager_group_id", ""))
    res.manager_user_id = int(uid) if uid.isdigit() and db.get(User, int(uid)) else None
    res.manager_group_id = int(gid) if gid.isdigit() and db.get(Group, int(gid)) else None
    mailbox = str(data.get("mailbox", "")).strip().lower()[:255]
    res.mailbox = mailbox if re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", mailbox) else ""
    aid = str(data.get("dms_area_id", ""))
    res.dms_area_id = int(aid) if aid.isdigit() else None
    # Zeitblöcke und Buchungszeiten
    blocks = []
    for b in _clean_list(str(data.get("blocks_json", "")), 20):
        if isinstance(b, dict) and rs.TIME_RE.match(str(b.get("start", ""))) and rs.TIME_RE.match(str(b.get("end", ""))):
            blocks.append({"id": str(b.get("id") or secrets.token_hex(3))[:12], "label": " ".join(str(b.get("label", "")).split())[:60]
                           or f"{b['start']}–{b['end']}", "start": b["start"], "end": b["end"]})
    res.blocks_json = json.dumps(blocks, ensure_ascii=False)
    try:
        raw_hours = json.loads(str(data.get("hours_json", "{}")))
    except ValueError:
        raw_hours = {}
    clean_hours = {}
    if isinstance(raw_hours, dict):
        for day, ranges in raw_hours.items():
            if day in [str(i) for i in range(7)] and isinstance(ranges, list):
                clean_hours[day] = [[a, b] for a, b in (r for r in ranges if isinstance(r, list) and len(r) == 2)
                                    if rs.TIME_RE.match(str(a)) and (rs.TIME_RE.match(str(b)) or b == "24:00")][:4]
    res.hours_json = json.dumps(clean_hours)
    # Teilräume, Tarife, Zusatzleistungen
    _sync_children(db, res, "parts", ResourceUnit, parts, _unit)
    _sync_children(db, res, "tariffs", ResourceTariff, tariffs, _tariff)
    if not res.tariffs:
        res.tariffs.append(ResourceTariff(name="Standard", percent=100))
    if not strict_extras or "extras_json" in data:
        _sync_children(db, res, "extras", ResourceExtra, extra_rows, lambda x,row:_extra(x,row,strict=strict_extras))
    from .workflow import clean_request_items
    try:
        res.fields_json = json.dumps(clean_request_items(json.loads(str(data.get("fields_json", "[]")))), ensure_ascii=False)
    except ValueError:
        pass
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # Eine zwischenzeitlich erfasste Preisregel kann die Änderung am Fremdschlüssel stoppen.
        flash(request, "Nicht gespeichert: Teile der Ressource werden noch verwendet. Bitte Preisregeln und Tarifgruppen prüfen.", "error")
        return redirect(f"/resources/{rid}/edit")
    flash(request, "Ressource gespeichert." + ("" if res.active else " Sie ist noch nicht freigeschaltet (Schalter „aktiv“)."))
    return redirect(f"/resources/{res.id}/edit" + ("#" + str(data.get("tab", "")) if data.get("tab") else ""))


def _retained_ids(rows) -> set[int]:
    """Dieselbe Erhaltungsbedingung wie im Listen-Editor."""
    return {row["id"] for row in rows if isinstance(row, dict) and isinstance(row.get("id"), int)
            and " ".join(str(row.get("name", "")).split())}


def _sync_children(db, res: Resource, attr: str, model, rows: list, apply) -> None:
    existing = {c.id: c for c in getattr(res, attr)}
    keep = []
    for pos, row in enumerate(rows):
        if not isinstance(row, dict) or not " ".join(str(row.get("name", "")).split()):
            continue
        child = existing.pop(row.get("id"), None) if isinstance(row.get("id"), int) else None
        if child is None:
            child = model(name="")
            getattr(res, attr).append(child)
        apply(child, row)
        child.position = pos
        keep.append(child)
    for child in existing.values():
        getattr(res, attr).remove(child)


def _unit(u: ResourceUnit, row: dict) -> None:
    u.name = " ".join(str(row.get("name", "")).split())[:200]
    u.description = str(row.get("description", "")).strip()[:2000]
    u.capacity = _int(row.get("capacity"), 0, 100000, 0)
    for k in ("price_day", "price_block", "price_hour", "wkd_day", "wkd_block", "wkd_hour"):
        setattr(u, k, rs.parse_cents(row.get(k, "")))


def _tariff(t: ResourceTariff, row: dict) -> None:
    t.name = " ".join(str(row.get("name", "")).split())[:120]
    t.percent = _int(row.get("percent"), 0, 1000, 100)
    t.description = str(row.get("description", "")).strip()[:500]
    t.needs_proof = bool(row.get("needs_proof"))


def _validate_rule_extra_form(row):
    name=str(row.get("name","")).strip()
    per=row.get("per")
    if per not in rs.EXTRA_PER:
        raise ValueError(f"{name}: Abrechnungsart erneut prüfen.")
    if per=="tier":
        rs.strict_tiers_input(row.get("tiers",""))
    elif pay.parse_amount(row.get("price")) is None:
        raise ValueError(f"{name}: Ausdrücklich einen gültigen Preis (ggf. 0,00) angeben.")
    for key in ("min","max"):
        value=str(row.get(key) or "").strip()
        if value and pay.parse_amount(value) is None:
            raise ValueError(f"{name}: Mindest-/Höchstbetrag erneut prüfen.")
    lo,hi=pay.parse_amount(row.get("min")) or 0,pay.parse_amount(row.get("max")) or 0
    if hi and lo>hi:
        raise ValueError(f"{name}: Mindestbetrag darf den Höchstbetrag nicht überschreiten.")
    if per=="persons" and not re.fullmatch(r"[1-9][0-9]{0,5}",str(row.get("per_n",""))) or (
            per=="persons" and int(row["per_n"])>100000):
        raise ValueError(f"{name}: Gültige Gruppengröße angeben.")


def _extra(x: ResourceExtra, row: dict, *, strict=False) -> None:
    x.name = " ".join(str(row.get("name", "")).split())[:200]
    x.description = str(row.get("description", "")).strip()[:500]
    x.price_cents = rs.parse_cents(row.get("price", ""))
    x.per = row.get("per") if row.get("per") in rs.EXTRA_PER else "once"
    stock = str(row.get("stock", "")).strip()
    x.stock = int(stock) if stock.isdigit() else None
    x.max_qty = _int(row.get("max_qty"), 1, 10000, 1)
    x.mandatory, x.active = bool(row.get("mandatory")), row.get("active", True) is not False
    x.per_n = _int(row.get("per_n"), 0, 100000, 0) if x.per == "persons" else 0
    x.tiers_json = json.dumps((rs.strict_tiers_input(row.get("tiers","")) if strict and x.active
                               else rs.parse_tiers(str(row.get("tiers", "")))) if x.per == "tier" else [])
    x.min_cents, x.max_cents = rs.parse_cents(row.get("min", "")), rs.parse_cents(row.get("max", ""))
    if x.max_cents and x.min_cents > x.max_cents:
        x.min_cents, x.max_cents = x.max_cents, x.min_cents
    x.cancel_rule = row.get("cancel_rule") if row.get("cancel_rule") in rs.CANCEL_RULES else ""
    x.cancel_days = _int(row.get("cancel_days"), 0, 3650, 0) if x.cancel_rule in ("keep", "only") else 0


def _photo_list(res: Resource) -> list[dict]:
    return [{"id": p.id, "src": f"/r/{res.slug}/photo/{p.id}", "thumb": f"/r/{res.slug}/photo/{p.id}?s=thumb",
             "caption": p.caption, "name": p.name} for p in sorted(res.photos, key=lambda x: x.position)]


def _photo_json(res: Resource, **extra) -> JSONResponse:
    return JSONResponse({**extra, "photos": _photo_list(res)})


def _wants_json(request: Request) -> bool:
    return "application/json" in request.headers.get("accept", "")


def _renumber(res: Resource) -> None:
    for i, p in enumerate(sorted(res.photos, key=lambda x: x.position)):
        p.position = i


@app.post("/resources/{rid:int}/photos", dependencies=[Depends(check_csrf)])
async def resource_photo(request: Request, rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Fotos hochladen (auch mehrere): werden verkleinert (max. 1600 px), richtig gedreht, ohne EXIF/GPS als JPEG
    gespeichert und bekommen ein Vorschaubild. Aus dem Editor per fetch (JSON), sonst klassisch mit Weiterleitung."""
    res, _ = _res(db, rid, user, 3)
    data = await request.form()
    added, skipped = 0, []
    target = files_dir(res.id)
    for f in data.getlist("photos"):
        if not isinstance(f, UploadFile) or not f.filename:
            continue
        if len(res.photos) >= MAX_PHOTOS:
            skipped.append(f"„{f.filename}“: höchstens {MAX_PHOTOS} Fotos je Ressource")
            continue
        content = await f.read(MAX_PHOTO + 1)
        if len(content) > MAX_PHOTO or _image_type(content) is None:
            skipped.append(f"„{f.filename}“: nur JPG, PNG oder WebP bis {MAX_PHOTO // 1024 // 1024} MB")
            continue
        try:
            full, thumb, _size = await run_in_threadpool(photos.process, content)
        except ValueError as exc:
            skipped.append(f"„{f.filename}“: {exc}")
            continue
        target.mkdir(parents=True, exist_ok=True)
        stem = secrets.token_hex(10)
        (target / f"{stem}.jpg").write_bytes(full)
        (target / f"{stem}-t.jpg").write_bytes(thumb)
        res.photos.append(ResourcePhoto(file=f"{stem}.jpg", thumb=f"{stem}-t.jpg", name=f.filename[:200],
                                        position=len(res.photos)))
        added += 1
    db.commit()
    db.refresh(res)
    if _wants_json(request):
        return _photo_json(res, added=added, skipped=skipped)
    for msg in skipped:
        flash(request, msg + " – übersprungen.", "error")
    if added:
        flash(request, f"{added} Foto(s) hinzugefügt.")
    return redirect(f"/resources/{res.id}/edit#fotos")


def _image_type(content: bytes) -> str | None:
    if content[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if content[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return ".webp"
    return None


@app.post("/resources/{rid:int}/photos/{pid:int}/delete", dependencies=[Depends(check_csrf)])
def resource_photo_delete(request: Request, rid: int, pid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 3)
    photo = db.get(ResourcePhoto, pid)
    if photo and photo.resource_id == res.id:
        names = (photo.file, photo.thumb)
        res.photos.remove(photo)
        db.delete(photo)
        _renumber(res)
        db.commit()
        _cleanup_removed_resource_files(rid, names)
    if _wants_json(request):
        return _photo_json(res)
    return redirect(f"/resources/{res.id}/edit#fotos")


@app.post("/resources/{rid:int}/photos/order", dependencies=[Depends(check_csrf)])
async def resource_photo_order(request: Request, rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Reihenfolge (ids=3,1,2); das erste Foto ist das Titelbild."""
    res, _ = _res(db, rid, user, 3)
    ids = [int(x) for x in str((await request.form()).get("ids", "")).split(",") if x.strip().isdigit()]
    rank = {pid: i for i, pid in enumerate(ids)}
    for p in res.photos:
        p.position = rank.get(p.id, len(ids) + p.position)
    _renumber(res)
    db.commit()
    db.refresh(res)
    if _wants_json(request):
        return _photo_json(res)
    return redirect(f"/resources/{res.id}/edit#fotos")


@app.post("/resources/{rid:int}/photos/{pid:int}/caption", dependencies=[Depends(check_csrf)])
async def resource_photo_caption(request: Request, rid: int, pid: int, user: User = Depends(current_user),
                                 db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 3)
    photo = db.get(ResourcePhoto, pid)
    if photo is None or photo.resource_id != res.id:
        raise HTTPException(404)
    photo.caption = " ".join(str((await request.form()).get("caption", "")).split())[:300]
    db.commit()
    if _wants_json(request):
        return _photo_json(res)
    return redirect(f"/resources/{res.id}/edit#fotos")


@app.post("/resources/{rid:int}/terms", dependencies=[Depends(check_csrf)])
async def resource_terms(request: Request, rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 3)
    data = await request.form()
    f = data.get("file")
    removed_name = ""
    if data.get("remove") == "1":
        removed_name = res.terms_file
        res.terms_file = ""
    elif isinstance(f, UploadFile) and f.filename:
        content = await f.read(20 * 1024 * 1024 + 1)
        if not content.startswith(b"%PDF") or len(content) > 20 * 1024 * 1024:
            flash(request, "Bitte eine PDF-Datei bis 20 MB.", "error")
            return redirect(f"/resources/{res.id}/edit#bedingungen")
        files_dir(res.id).mkdir(parents=True, exist_ok=True)
        name = secrets.token_hex(10) + ".pdf"
        (files_dir(res.id) / name).write_bytes(content)
        res.terms_file = name
    db.commit()
    if removed_name:
        _cleanup_removed_resource_files(rid, (removed_name,))
    flash(request, "Nutzungsordnung gespeichert.")
    return redirect(f"/resources/{res.id}/edit#bedingungen")


@app.post("/resources/{rid:int}/closures", dependencies=[Depends(check_csrf)])
def resource_closure_add(request: Request, rid: int, date_from: str = Form(...), date_to: str = Form(""),
                         unit_id: str = Form(""), reason: str = Form(""), user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 3)
    d1, d2 = rs._date(date_from), rs._date(date_to) or rs._date(date_from)
    if not d1:
        flash(request, "Bitte ein Datum angeben.", "error")
        return redirect(f"/resources/{res.id}/edit#zeiten")
    if d2 < d1:
        d1, d2 = d2, d1
    unit = int(unit_id) if unit_id.isdigit() and any(u.id == int(unit_id) for u in res.parts) else None
    res.closures.append(ResourceClosure(unit_id=unit, reason=" ".join(reason.split())[:255],
                                        starts_at=rs._utc(datetime.combine(d1, datetime.min.time())),
                                        ends_at=rs._utc(datetime.combine(d2 + timedelta(days=1), datetime.min.time()))))
    db.commit()
    flash(request, "Sperrzeit eingetragen.")
    return redirect(f"/resources/{res.id}/edit#zeiten")


@app.post("/resources/{rid:int}/closures/{cid:int}/delete", dependencies=[Depends(check_csrf)])
def resource_closure_delete(request: Request, rid: int, cid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 3)
    c = db.get(ResourceClosure, cid)
    if c and c.resource_id == res.id:
        db.delete(c)
        db.commit()
    return redirect(f"/resources/{res.id}/edit#zeiten")


PRIORITY_REVIEW_PATH="/resources/{rid:int}/waits/{wid:int}/vorrang"
PRIORITY_REVIEW_FIELDS={"authority","reference","reason"}


def _priority_wait(db,rid,wid,user):
    res,_=_res(db,rid,user,3)
    w=db.get(ResourceWait,wid)
    if w is None or w.resource_id!=rid or not res_wait.is_priority(w):
        raise HTTPException(404)
    return res,w


def _priority_page(request,db,user,res,w,*,raw=None,draft=None,revision="",error="",status=200):
    from . import resource_priority as priority
    info=None
    try:info=priority.context(db,w,user)
    except ValueError as exc:error=error or str(exc);status=409
    page=render(request,"resource_priority_review.html",user,res=res,w=w,info=info,
                when=res_wait.when(w),raw=raw or {},draft=draft,revision=revision,error=error)
    page.status_code=status;page.headers["Cache-Control"]="no-store";page.headers["Referrer-Policy"]="no-referrer"
    return page


@app.get(PRIORITY_REVIEW_PATH)
def resource_priority_page(request:Request,rid:int,wid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    res,w=_priority_wait(db,rid,wid,user)
    return _priority_page(request,db,user,res,w)


def _priority_form(form,settling=False):
    meta={"csrf"}|({"revision","confirm"} if settling else set())
    if not meta<=set(form)<=meta|PRIORITY_REVIEW_FIELDS or any(len(form.getlist(k))!=1 or not isinstance(form[k],str) for k in form):
        raise HTTPException(422,"Ungültige Vorrangentscheidung.")
    return {k:form.get(k,"") for k in PRIORITY_REVIEW_FIELDS}


@app.post(PRIORITY_REVIEW_PATH+"/pruefen",dependencies=[Depends(check_csrf)])
async def resource_priority_preview(request:Request,rid:int,wid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_priority as priority
    res,w=_priority_wait(db,rid,wid,user)
    raw=_priority_form(await request.form())
    try:draft,revision,_=priority.preview(db,w,user,raw)
    except ValueError as exc:return _priority_page(request,db,user,res,w,raw=raw,error=str(exc),status=422)
    return _priority_page(request,db,user,res,w,raw=raw,draft=draft,revision=revision)


@app.post(PRIORITY_REVIEW_PATH+"/anbieten",dependencies=[Depends(check_csrf)])
async def resource_priority_offer(request:Request,rid:int,wid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_priority as priority
    _priority_wait(db,rid,wid,user)
    form=await request.form();raw=_priority_form(form,settling=True);revision=form["revision"]
    if form["confirm"]!="1" or not re.fullmatch(r"[a-f0-9]{64}",revision):
        raise HTTPException(422,"Bitte die aktuelle Entscheidung ausdrücklich bestätigen.")
    connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all();res,w=_priority_wait(db,rid,wid,user)
    if w.status=="offered" and res_wait.data_of(w).get("_priority_decision",{}).get("revision")==revision:
        flash(request,"Das Angebot wurde bereits gespeichert.")
        return redirect(f"/resources/{rid}#warteliste")
    try:
        priority.offer(db,w,user,raw,revision);db.commit()
    except ValueError as exc:
        db.rollback();res,w=_priority_wait(db,rid,wid,user)
        return _priority_page(request,db,user,res,w,raw=raw,error=str(exc),status=409)
    flash(request,"Vorrangentscheidung dokumentiert und Angebot vorbereitet. Keine Buchung oder Zahlungsforderung.")
    return redirect(f"/resources/{rid}#warteliste")


@app.post(PRIORITY_REVIEW_PATH+"/schliessen",dependencies=[Depends(check_csrf)])
async def resource_priority_close(request:Request,rid:int,wid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_priority as priority
    _priority_wait(db,rid,wid,user)
    form=await request.form();raw=_priority_form(form)
    connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all();res,w=_priority_wait(db,rid,wid,user)
    try:
        priority.close(db,w,user,raw);db.commit()
    except ValueError as exc:
        db.rollback();res,w=_priority_wait(db,rid,wid,user)
        return _priority_page(request,db,user,res,w,raw=raw,error=str(exc),status=409)
    flash(request,"Vorrangprüfung mit Entscheidungsnachweis beendet.")
    return redirect(f"/resources/{rid}#warteliste")


@app.post("/resources/{rid:int}/waits/{wid:int}/delete", dependencies=[Depends(check_csrf)])
def resource_wait_delete(request: Request, rid: int, wid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 3)
    w = db.get(ResourceWait, wid)
    if w and w.resource_id==res.id and w.status=="priority" and res_wait.is_priority(w):
        flash(request,"Bitte die Vorrangprüfung mit dokumentierter Entscheidung schließen.","error")
        return redirect(f"/resources/{rid}/waits/{wid}/vorrang")
    if w and w.resource_id == res.id and w.status in ("unconfirmed", "waiting", "offered"):
        was_offered = w.status == "offered"
        w.status = "cancelled"
        if was_offered:
            res_wait.offer_next(db, res, w.starts_at, w.ends_at)
        db.commit()
        flash(request, "Eintrag von der Warteliste genommen.")
    return redirect(f"/resources/{res.id}#warteliste")


@app.post("/resources/{rid:int}/copy", dependencies=[Depends(check_csrf)])
def resource_copy(request: Request, rid: int, user: User = Depends(res_user), db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 3)
    clone = res_admin.copy(db, res, user)
    db.commit()
    flash(request, "Kopie angelegt (ohne Buchungen, Sperrzeiten und Freigaben) – bitte Namen anpassen und freischalten.")
    return redirect(f"/resources/{clone.id}/edit")


@app.get("/resources/{rid:int}/export.json")
def resource_export(rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 3)
    return Response(res_admin.export(res), media_type="application/json",
                    headers={"Content-Disposition": f'attachment; filename="ressource-{res.slug}.json"'})


@app.post("/resources/import", dependencies=[Depends(check_csrf)])
async def resource_import(request: Request, user: User = Depends(res_user), db: Session = Depends(get_db)):
    _module_on()
    data = await request.form()
    f = data.get("file")
    try:
        if not isinstance(f, UploadFile):
            raise res_admin.ResImportError("Bitte eine Datei wählen.")
        res = res_admin.import_(db, await f.read(200 * 1024 * 1024), user)
    except res_admin.ResImportError as exc:
        db.rollback()
        flash(request, str(exc), "error")
        return redirect("/resources")
    db.commit()
    flash(request, "Ressource importiert. Zuständigkeit, Ablage und Freischaltung bitte prüfen.")
    return redirect(f"/resources/{res.id}/edit?neu=1")


# --- Auswertung ------------------------------------------------------------------------------

@app.get("/resources/stats")
def resource_stats(request: Request, year: int = 0, format: str = "", user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    _module_on()
    items = [r for r, lvl in rs.visible(db, user) if lvl >= 2]
    if not items:
        raise HTTPException(403, "Keine Ressourcen freigegeben.")
    year = year if 2000 <= year <= 2100 else to_local(utcnow()).year
    data = res_admin.stats(db, items, year)
    if format == "csv":
        return Response(res_admin.stats_csv(data, year), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="auswertung-ressourcen-{year}.csv"'})
    return render(request, "resource_stats.html", user, data=data, year=year, money=pay.money,
                  months=["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"])


# --- Vereine und Dauernutzer ---------------------------------------------------------------

@app.get("/resources/clubs")
def clubs_list(request: Request, user: User = Depends(res_user), db: Session = Depends(get_db)):
    _module_on()
    clubs = db.scalars(select(ResourceClub).order_by(ResourceClub.pending.desc(), ResourceClub.name)).all()
    tariffs = sorted({t.name for t in db.scalars(select(ResourceTariff))})
    cfg = get_settings(db)
    return render(request, "resource_clubs.html", user, clubs=clubs, billing=res_clubs.BILLING, tariffs=tariffs,
                  signup=cfg.get("res_club_signup") == "1", mailbox=cfg.get("res_club_mailbox", ""),
                  open_months={c.id: res_clubs.months_with_items(db, c) for c in clubs if c.billing == "monthly"},
                  base=links.base("resources"))


@app.post("/resources/clubs", dependencies=[Depends(check_csrf)])
async def clubs_save(request: Request, user: User = Depends(res_user), db: Session = Depends(get_db)):
    _module_on()
    data = await request.form()
    action = data.get("action", "save")
    cid = str(data.get("id", ""))
    club = db.get(ResourceClub, int(cid)) if cid.isdigit() else None
    if action == "settings":
        set_setting(db, "res_club_signup", "1" if data.get("signup") == "1" else "0")
        mailbox = str(data.get("mailbox", "")).strip().lower()[:255]
        set_setting(db, "res_club_mailbox", mailbox if re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", mailbox) else "")
        db.commit()
        flash(request, "Einstellungen gespeichert.")
        return redirect("/resources/clubs")
    if action == "delete" and club:
        from . import resource_club_actual as actual_batch
        if db.scalar(select(actual_batch.ResourceClubActualBatch.id).where(actual_batch.ResourceClubActualBatch.club_id==club.id).limit(1)) or db.scalar(select(ResourceBooking.id).where(
            ResourceBooking.club_id==club.id,ResourceBooking.pricing_basis.in_(("rules","native_rules"))).limit(1)):
            flash(request,"Zu diesem Verein bestehen dokumentierte Buchungs- oder Abrechnungsvorgänge. Bitte nur deaktivieren.","error")
            return redirect("/resources/clubs")
        from . import resource_periodic_agreements as agreements
        if db.scalar(select(agreements.ResourcePeriodicAgreement.id).where(agreements.ResourcePeriodicAgreement.club_id==club.id).limit(1)):
            flash(request,"Zu diesem Verein bestehen dokumentierte Nutzungsverträge. Bitte nur deaktivieren.","error")
            return redirect("/resources/clubs")
        if db.scalar(select(price_rules.quotas.ResourceAnnualQuota.id).where(price_rules.quotas.ResourceAnnualQuota.club_id==club.id).limit(1)):
            flash(request,"Zu diesem Verein bestehen dokumentierte Jahreskontingente. Bitte nur deaktivieren.","error")
            return redirect("/resources/clubs")
        db.delete(club)
        db.commit()
        flash(request, f"„{club.name}“ gelöscht. Die Buchungen bleiben erhalten.")
        return redirect("/resources/clubs")
    if action == "approve" and club:
        club.pending, club.active = False, True
        res_clubs.send_login(db, club.email)
        db.commit()
        flash(request, f"„{club.name}“ freigegeben – der Anmeldelink ist unterwegs.")
        return redirect("/resources/clubs")
    if action == "logout_all" and club:
        res_clubs.logout_everywhere(club)
        db.commit()
        flash(request, f"„{club.name}“ ist auf allen Geräten abgemeldet.")
        return redirect("/resources/clubs")
    if action == "login" and club:
        flash(request, "Anmeldelink verschickt." if res_clubs.send_login(db, club.email) else "Nicht möglich (inaktiv oder nicht freigegeben).")
        db.commit()
        return redirect("/resources/clubs")
    values, errors = res_clubs.clean(data, club)
    monthly=None
    if "monthly_due_days" in data or "monthly_due_reference" in data:
        try:
            if any(len(data.getlist(k))!=1 for k in ("monthly_due_days","monthly_due_reference")):raise ValueError("Bitte die Monatsfälligkeit eindeutig angeben.")
            monthly=res_clubs.monthly_due(data)
        except ValueError as exc:errors.append(str(exc))
    other = res_clubs.by_email(db, values["email"])
    if other is not None and other is not club:
        errors.append("Diese E-Mail-Adresse gehört schon zu einem anderen Verein.")
    if errors:
        for e in errors:
            flash(request, e, "error")
        return redirect("/resources/clubs")
    if club is None:
        club = ResourceClub(**values)
        db.add(club)
    else:
        if values.get("email") != club.email:
            res_clubs.logout_everywhere(club)   # neue Adresse: alte Anmeldungen gelten nicht mehr
        for k, v in values.items():
            setattr(club, k, v)
    club.tariff_name = " ".join(str(data.get("tariff_name", "")).split())[:120]
    club.billing = data.get("billing") if data.get("billing") in res_clubs.BILLING else "instant"
    if monthly is not None:club.monthly_due_days,club.monthly_due_reference=monthly
    club.note = str(data.get("note", "")).strip()[:5000]
    if club.active and data.get("active") != "1":
        res_clubs.logout_everywhere(club)
    club.active = data.get("active") == "1"
    db.commit()
    flash(request, f"„{club.name}“ gespeichert.")
    return redirect("/resources/clubs")


@app.post("/resources/clubs/{cid:int}/bill", dependencies=[Depends(check_csrf)])
def club_bill(request: Request, cid: int, month: str = Form(...),group_key:str=Form(""),revision:str=Form(""), user: User = Depends(res_user), db: Session = Depends(get_db)):
    _module_on()
    club = db.get(ResourceClub, cid)
    if club is None:
        raise HTTPException(404)
    try:
        if group_key and not re.fullmatch(r"[a-f0-9]{64}",group_key) or revision and not re.fullmatch(r"[a-f0-9]{64}",revision):
            raise ValueError("Ungültiger Abrechnungsstand.")
        p = res_clubs.bill(db, club, month, user,group_key=group_key,revision=revision)
        queued=getattr(p,"_club_mail_queued",False)
        db.commit()
    except ValueError as exc:
        db.rollback();flash(request,str(exc),"error")
    else:
        flash(request,f"Sammelrechnung {p.ref} über {pay.money(p.amount_cents)} erstellt. "+("Versand vorbereitet." if queued else "E-Mail-Versand nicht verfügbar.") if p else "Für diesen Monat ist nichts abzurechnen.","ok" if p else "error")
    return redirect(f"/resources/clubs/{club.id}")


@app.get("/resources/vereinszusatzrechnungen/{batch_id:int}")
def club_actual_detail(request:Request,batch_id:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_club_actual as batch
    _module_on()
    record=db.get(batch.ResourceClubActualBatch,batch_id)
    payment=batch.batch_payment(db,record) if record is not None else None
    if not payment:raise HTTPException(404)
    if not pay.can_manage(db,user,payment):raise HTTPException(403)
    return render(request,"resource_club_actual_detail.html",user,record=record,state=batch.snapshot(record),payment=payment,money=pay.money)


@app.post("/resources/clubs/{cid:int}/istkosten-abrechnen",dependencies=[Depends(check_csrf)])
def club_actual_bill(request:Request,cid:int,group_key:str=Form(...),revision:str=Form(...),user:User=Depends(res_user),db:Session=Depends(get_db)):
    from . import resource_club_actual as batch
    _module_on()
    if not re.fullmatch(r"[a-f0-9]{64}",group_key) or not re.fullmatch(r"[a-f0-9]{64}",revision):raise HTTPException(422)
    actor_id=user.id
    connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all();actor=db.get(User,actor_id);club=db.get(ResourceClub,cid)
    if not actor or not actor.active or not club:raise HTTPException(404)
    try:
        _,payment,queued=batch.settle(db,club,actor,group_key,revision)
        db.commit()
    except ValueError as exc:
        db.rollback();flash(request,str(exc),"error")
    else:
        flash(request,f"Sammelzusatzrechnung {payment.ref} über {pay.money(payment.amount_cents)} erstellt. "+("Versand vorbereitet." if queued else "E-Mail-Versand nicht verfügbar."))
    return redirect(f"/resources/clubs/{cid}")


@app.get("/resources/clubs/{cid:int}")
def club_detail(request: Request, cid: int, user: User = Depends(res_user), db: Session = Depends(get_db)):
    _module_on()
    club = db.get(ResourceClub, cid)
    if club is None:
        raise HTTPException(404)
    from .db import Payment
    statements = db.scalars(select(Payment).where(Payment.kind == "resource_club", Payment.subject_id == club.id)
                            .order_by(Payment.created_at.desc())).all()
    months = res_clubs.months_with_items(db, club)
    from . import resource_periodic_assessments as assess,resource_club_actual as actual_batch
    return render(request, "resource_club.html", user, club=club, upcoming=res_clubs.bookings(db, club),
                  past=res_clubs.bookings(db, club, upcoming=False), statements=statements,periodic_statements=assess.for_club(db,club,user),actual_groups=actual_batch.groups(db,club,user),
                  actual_statements=actual_batch.for_club(db,club,user), months=months,
                  monthly_groups={m:res_clubs.monthly_groups(db,club,m) for m in months},billing=res_clubs.BILLING,
                  statuses=rs.STATUSES, when=rs.when_text, money=pay.money, pay_statuses=pay.STATUSES)


@app.post("/resources/{rid:int}/delete", dependencies=[Depends(check_csrf)])
def resource_delete(request: Request, rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 4)
    if db.scalar(select(ResourceBooking.id).where(ResourceBooking.resource_id == res.id, ResourceBooking.status.in_(rs.ACTIVE),
                                                  ResourceBooking.ends_at > utcnow()).limit(1)):
        flash(request, "Es gibt noch anstehende Buchungen – bitte zuerst stornieren oder die Ressource nur deaktivieren.", "error")
        return redirect(f"/resources/{res.id}/edit")
    if db.scalar(select(ResourceBooking.id).where(ResourceBooking.resource_id==res.id,
                       or_(ResourceBooking.deferred_extra_json!="[]",ResourceBooking.cancellation_record_json!="{}")).limit(1)):
        flash(request,"Zu dieser Ressource bestehen dokumentierte Istkosten- oder Absagevorgänge. Bitte nur deaktivieren.","error")
        return redirect(f"/resources/{res.id}/edit")
    from . import resource_periodic_agreements as agreements
    if db.scalar(select(agreements.ResourcePeriodicAgreement.id).where(agreements.ResourcePeriodicAgreement.resource_id==res.id).limit(1)):
        flash(request,"Zu dieser Ressource bestehen dokumentierte Nutzungsverträge. Bitte nur deaktivieren.","error")
        return redirect(f"/resources/{res.id}/edit")
    if db.scalar(select(price_rules.quotas.ResourceAnnualQuota.id).where(price_rules.quotas.ResourceAnnualQuota.resource_id==res.id).limit(1)):
        flash(request,"Zu dieser Ressource bestehen dokumentierte Jahreskontingente. Bitte nur deaktivieren.","error")
        return redirect(f"/resources/{res.id}/edit")
    import shutil
    shutil.rmtree(files_dir(res.id), ignore_errors=True)
    db.delete(res)
    db.commit()
    flash(request, "Ressource gelöscht.")
    return redirect("/resources")


@app.post("/resources/{rid:int}/shares", dependencies=[Depends(check_csrf)])
async def resource_share_add(request: Request, rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 4)
    added, lv = sh.add(db, "resource", res, await request.form())
    db.commit()
    flash(request, f"{added} Freigabe(n): {sh.LEVELS['resource'][lv][0]}." if added else "Bitte Personen oder Gruppen wählen.")
    return redirect(f"/resources/{res.id}#teilen")


@app.post("/resources/{rid:int}/shares/{share_id:int}", dependencies=[Depends(check_csrf)])
def resource_share_update(request: Request, rid: int, share_id: int, action: str = Form("save"), level: int = Form(1),
                          user: User = Depends(current_user), db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 4)
    msg = sh.update(db, "resource", res, share_id, action, level)
    db.commit()
    flash(request, msg or "Freigabe nicht gefunden.")
    return redirect(f"/resources/{res.id}#teilen")


# --- Buchungen (Verwaltung) ------------------------------------------------------------------

@app.get("/resources/bookings")
def bookings_list(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    _module_on()
    items = {r.id: (r, lvl) for r, lvl in rs.visible(db, user)}
    if not items:
        raise HTTPException(403, "Keine Ressourcen freigegeben.")
    f = {k: request.query_params.get(k, "").strip()[:100] for k in ("status", "resource", "q", "when", "from", "to", "club", "pay", "organization")}
    q = select(ResourceBooking).where(ResourceBooking.resource_id.in_(list(items)))
    staff_ids=[rid for rid,(_,level) in items.items() if level>=3]
    if f["status"] in rs.NO_SETTLEMENT_STATES:
        q = q.where(ResourceBooking.resource_id.in_(staff_ids))
    else:
        q = q.where(or_(ResourceBooking.status.not_in(rs.NO_SETTLEMENT_STATES),
                        and_(ResourceBooking.status.in_(rs.INDIVIDUAL_STATES),ResourceBooking.resource_id.in_(staff_ids))))
    if f["organization"]:
        q = q.where(ResourceBooking.resource_id.in_([rid for rid, (r, _) in items.items()
                                                      if str(r.provider_id or "") == f["organization"]] or [-1]))
    if f["resource"].isdigit():
        q = q.where(ResourceBooking.resource_id == int(f["resource"]))
    if f["club"].isdigit():
        q = q.where(ResourceBooking.club_id == int(f["club"]))
    if f["status"] in rs.STATUSES:
        q = q.where(ResourceBooking.status == f["status"])
    elif f["status"] != "all":
        q = q.where(or_(ResourceBooking.status.in_(rs.ACTIVE),
                        and_(ResourceBooking.status.in_((rs.INDIVIDUAL_INQUIRY,rs.INDIVIDUAL_OFFERED)),
                             ResourceBooking.resource_id.in_(staff_ids))))
    d1, d2 = rs._date(f["from"]), rs._date(f["to"])
    if d1 or d2:
        if d1:
            q = q.where(ResourceBooking.ends_at > rs._utc(datetime.combine(d1, datetime.min.time())))
        if d2:
            q = q.where(ResourceBooking.starts_at < rs._utc(datetime.combine(d2 + timedelta(days=1), datetime.min.time())))
    elif f["when"] == "past":
        q = q.where(ResourceBooking.ends_at <= utcnow())
    elif f["when"] != "all":
        q = q.where(ResourceBooking.ends_at > utcnow() - timedelta(days=1))
    if f["q"]:
        like = f"%{f['q']}%"
        q = q.where(or_(ResourceBooking.ref.ilike(like), ResourceBooking.name.ilike(like), ResourceBooking.email.ilike(like),
                        ResourceBooking.title.ilike(like), ResourceBooking.organizer.ilike(like)))
    newest_first = f["when"] == "past"
    rows = db.scalars(q.order_by(ResourceBooking.starts_at.desc() if newest_first else ResourceBooking.starts_at)
                      .limit(5000 if request.query_params.get("format") == "csv" else 500)).all()
    if f["pay"] in ("open", "paid"):
        states = ("open", "pending") if f["pay"] == "open" else ("paid", "partially_refunded", "refunded")
        rows = [b for b in rows if b.payment is not None and b.payment.status in states]
    if request.query_params.get("format") == "csv":
        contact = {rid: lvl >= 2 for rid, (_, lvl) in items.items()}
        stamp = to_local(utcnow()).strftime("%Y-%m-%d")
        return Response(res_admin.bookings_csv(rows, contact), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="buchungen-{stamp}.csv"'})
    clubs = db.scalars(select(ResourceClub).order_by(ResourceClub.name)).all()
    organizations = sorted({r.provider_id: r.provider.name for r, _ in items.values() if r.provider_id and r.provider}.items(), key=lambda pair: pair[1].casefold())
    return render(request, "resource_bookings.html", user, rows=rows, items=items, f=f, statuses=rs.STATUSES,
                  when=rs.when_text, unit_label=rs.unit_label, unit_ids=rs.unit_ids, money=pay.money,
                  pay_statuses=pay.STATUSES, clubs=clubs, organizations=organizations, query=request.url.query,
                  price_draft_filters=any(level >= 3 for _, level in items.values()), price_draft_states=rs.NO_SETTLEMENT_STATES,individual_states=rs.INDIVIDUAL_STATES,
                  actual_open=rs.open_actual_extras)


@app.post("/resources/bookings/bulk", dependencies=[Depends(check_csrf)])
async def bookings_bulk(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Mehrere Anfragen auf einmal bestätigen oder ablehnen."""
    _module_on()
    data = await request.form()
    action = data.get("action")
    done, failed, drafts = 0, 0, 0
    for raw in data.getlist("ids")[:200]:
        b = db.get(ResourceBooking, int(raw)) if str(raw).isdigit() else None
        if b is None or rs.level(db, user, b.resource) < 3 or action not in ("accept", "reject"):
            failed += 1
            continue
        if action == "accept" and b.status in rs.PRICE_DRAFT_STATES:
            drafts += 1
            continue
        if rs.decide(db, b, user, action == "accept", str(data.get("message", ""))):
            done += 1
        else:
            failed += 1
    db.commit()
    flash(request, f"{done} Anfrage(n) {'bestätigt' if action == 'accept' else 'abgelehnt'}."
          + (f" {failed} nicht möglich (schon entschieden, belegt oder keine Berechtigung)." if failed else "")
          + (f" {drafts} interne Mehrtagesentwürfe nicht bestätigt; keine Abrechnung." if drafts else ""),
          "error" if (failed or drafts) and not done else "ok")
    return redirect("/resources/bookings" + (f"?{data.get('back')}" if data.get("back") else ""))


# --- Wochenplaner über alle Ressourcen -----------------------------------------------------

@app.get("/resources/planner")
def planner(request: Request, start: str = "", category: str = "", organization: str = "", user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    _module_on()
    items = [(r, lvl) for r, lvl in rs.visible(db, user) if r.active or lvl >= 3]
    if not items:
        raise HTTPException(403, "Keine Ressourcen freigegeben.")
    categories = sorted({r.category for r, _ in items if r.category})
    organizations = sorted({r.provider_id: r.provider.name for r, _ in items if r.provider_id and r.provider}.items(), key=lambda pair: pair[1].casefold())
    organization = organization.strip()[:100]
    if organization:
        items = [(r, lvl) for r, lvl in items if str(r.provider_id or "") == organization]
    if category:
        items = [(r, lvl) for r, lvl in items if r.category == category]
    first = rs._date(start) or to_local(utcnow()).date()
    first -= timedelta(days=first.weekday())
    days = [first + timedelta(days=i) for i in range(7)]
    s, e = rs._utc(datetime.combine(days[0], datetime.min.time())), rs._utc(datetime.combine(days[-1] + timedelta(days=1), datetime.min.time()))
    rows = db.scalars(select(ResourceBooking).where(
        ResourceBooking.resource_id.in_([r.id for r, _ in items] or [-1]), ResourceBooking.status.in_(rs.ACTIVE),
        ResourceBooking.starts_at < e, ResourceBooking.ends_at > s).order_by(ResourceBooking.starts_at)).all()
    closures = db.scalars(select(ResourceClosure).where(ResourceClosure.resource_id.in_([r.id for r, _ in items] or [-1]),
                                                        ResourceClosure.starts_at < e, ResourceClosure.ends_at > s)).all()
    grid: dict = {}
    for b in rows:
        bs, be = to_local(b.starts_at).date(), (to_local(b.ends_at) - timedelta(seconds=1)).date()
        for d in days:
            if bs <= d <= be:
                grid.setdefault((b.resource_id, d), []).append(b)
    closed = {}
    for c in closures:
        cs, ce = to_local(c.starts_at).date(), (to_local(c.ends_at) - timedelta(seconds=1)).date()
        for d in days:
            if cs <= d <= ce:
                closed[(c.resource_id, d)] = c.reason or "gesperrt"
    return render(request, "resource_planner.html", user, items=items, days=days, grid=grid, closed=closed,
                  statuses=rs.STATUSES, categories=categories, category=category, organizations=organizations, organization=organization, today=to_local(utcnow()).date(),
                  prev=(first - timedelta(days=7)).isoformat(), next=(first + timedelta(days=7)).isoformat(),
                  unit_label=rs.unit_label, unit_ids=rs.unit_ids)


def _fixed_booking_total_error(q: dict, price: int | None) -> str:
    if price is None:
        return ""
    deposit = q["deposit"]
    if price < deposit:
        return f"Der Gesamtpreis muss mindestens die Kaution von {pay.money(deposit)} enthalten."
    return ""


NATIVE_PRICE_LOCK = ("Diese Anfrage hat einen belegten Preisstand. Termin, Raum und Tarif können nicht über den "
                     "Standardeditor neu berechnet werden. Kontaktdaten lassen sich getrennt korrigieren.")


@app.post("/resources/bookings/{bid:int}/move", dependencies=[Depends(check_csrf)])
async def booking_move(request: Request, bid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    """Verschieben per Drag & Drop im Planer: auf einen anderen Tag und/oder eine andere Ressource."""
    b, _ = _booking(db, bid, user, 3)
    if price_rules.has_native_request_price(db, b):
        return JSONResponse({"ok": False, "error": NATIVE_PRICE_LOCK}, status_code=409)
    data = await request.form()
    target = rs._date(data.get("date"))
    rid = str(data.get("resource", ""))
    res = db.get(Resource, int(rid)) if rid.isdigit() else b.resource
    if target is None or res is None or rs.level(db, user, res) < 3:
        return JSONResponse({"ok": False, "error": "Ziel ungültig oder keine Berechtigung."}, status_code=400)
    if b.status not in rs.ACTIVE:
        return JSONResponse({"ok": False, "error": "Nur offene und bestätigte Buchungen lassen sich verschieben."}, status_code=400)
    shift = (target - to_local(b.starts_at).date()).days
    q_data = _transfer(rs.form_data_of(b, shift), b, res)
    q = rs.quote(db, res, q_data, staff=True, exclude_id=b.id)
    if not q["ok"]:
        return JSONResponse({"ok": False, "error": " ".join(q["errors"]) or "Nicht möglich."}, status_code=409)
    price = b.total_cents if data.get("keep_price") == "1" else None
    if error := _fixed_booking_total_error(q, price):
        return JSONResponse({"ok": False, "error": error}, status_code=409)
    info = rs.change(db, b, res, q, user, price_cents=price,
                     notify_person=data.get("notify", "1") == "1", reason=str(data.get("reason", "")).strip()[:500])
    db.commit()
    return JSONResponse({"ok": True, "when": rs.when_text(b), "info": info})


def _transfer(data: "rs.FormData", b: ResourceBooking, res: Resource) -> "rs.FormData":
    """Eingaben auf eine andere Ressource übertragen: Tarif und Zusatzleistungen über den Namen, Räume entfallen."""
    if res.id == b.resource_id:
        return data
    data["units"] = []
    tariff = next((t for t in res.tariffs if t.name == b.tariff_name), None)
    data["tariff"] = str(tariff.id) if tariff else ""
    for key in [k for k in data if k.startswith("extra_")]:
        del data[key]
    names = {x["name"]: x.get("qty", 1) for x in rs.extras_of(b)}
    for x in res.extras:
        if x.name in names:
            data[f"extra_{x.id}"] = str(names[x.name])
    if data.get("mode") not in rs.modes(res):
        target = data.get("date") or data.get("date_from") or to_local(b.starts_at).date().isoformat()
        data["mode"] = "day" if "day" in rs.modes(res) else rs.modes(res)[0]
        data.update(date_from=target, date_to=target, date=target)
    return data


@app.get("/resources/bookings/{bid:int}/edit")
def booking_edit(request: Request, bid: int, resource: int = 0, user: User = Depends(current_user),
                 db: Session = Depends(get_db)):
    b, _ = _booking(db, bid, user, 3)
    if price_rules.has_native_request_price(db, b):
        raise HTTPException(409, NATIVE_PRICE_LOCK)
    res = db.get(Resource, resource) if resource else b.resource
    if res is None or rs.level(db, user, res) < 3:
        raise HTTPException(404)
    from .routes_resources_public import booking_ctx
    draft = _transfer(rs.form_data_of(b), b, res)
    draft.update(name=b.name, email=b.email, phone=b.phone, street=b.street, zip=b.zip, city=b.city)
    targets = [r for r, lvl in rs.visible(db, user) if lvl >= 3]
    return render(request, "resource_booking_edit.html", user, **booking_ctx(db, res), staff=True, edit=b, draft=draft,
                  targets=targets, when=rs.when_text, statuses=rs.STATUSES)


@app.post("/resources/bookings/{bid:int}/edit", dependencies=[Depends(check_csrf)])
async def booking_edit_save(request: Request, bid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, _ = _booking(db, bid, user, 3)
    if price_rules.has_native_request_price(db, b):
        raise HTTPException(409, NATIVE_PRICE_LOCK)
    data = await request.form()
    rid = str(data.get("resource_id", ""))
    res = db.get(Resource, int(rid)) if rid.isdigit() else b.resource
    if res is None or rs.level(db, user, res) < 3:
        raise HTTPException(403)
    if b.status not in rs.ACTIVE:
        flash(request, "Nur offene und bestätigte Buchungen lassen sich ändern.", "error")
        return redirect(f"/resources/bookings/{b.id}")
    q = rs.quote(db, res, data, staff=True, exclude_id=b.id)
    contact, errors = rs.contact_from(data)
    errors = [e for e in errors if "E-Mail" not in e or str(data.get("email", "")).strip()]
    if not contact["email"]:
        contact["email"] = ""
    if errors or not q["ok"]:
        for e in errors + q["errors"]:
            flash(request, e, "error")
        return redirect(f"/resources/bookings/{b.id}/edit?resource={res.id}")
    raw_price = str(data.get("price", "")).strip()
    try:
        price = pay.parse_amount(raw_price) if raw_price else None
    except OverflowError:
        price = None
    error = ("Bitte einen gültigen Gesamtpreis eingeben oder das Feld für die Neuberechnung leer lassen."
             if raw_price and price is None else _fixed_booking_total_error(q, price))
    if error:
        flash(request, error, "error")
        return redirect(f"/resources/bookings/{b.id}/edit?resource={res.id}")
    info = rs.change(db, b, res, q, user, contact=contact, price_cents=price, notify_person=data.get("notify") == "1",
                     reason=str(data.get("reason", "")).strip()[:1000])
    db.commit()
    flash(request, "Buchung geändert. " + info)
    return redirect(f"/resources/bookings/{b.id}")


BOOKING_CONTACT_PATH = "/resources/bookings/{bid:int}/kontakt"


def _booking_for_contact(db, bid, user):
    booking, _ = _booking(db, bid, user, 3)
    if booking.status not in rs.CONTACT_EDIT_STATUSES:
        raise HTTPException(409, "Kontaktdaten nur bei angefragten oder bestätigten Buchungen ändern.")
    return booking


def _booking_contact_page(request, user, booking, draft, *, errors=()):
    response = render(request, "resource_booking_contact.html", user, booking=booking, draft=draft, errors=errors,
                      when=rs.when_text)
    response.headers["Cache-Control"] = "no-store"
    if errors:
        response.status_code = 422
    return response


@app.get(BOOKING_CONTACT_PATH)
def booking_contact_edit(request: Request, bid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    booking = _booking_for_contact(db, bid, user)
    return _booking_contact_page(request, user, booking, {key: getattr(booking, key) for key in rs.CONTACT_FIELDS})


@app.post(BOOKING_CONTACT_PATH, dependencies=[Depends(check_csrf)])
async def booking_contact_save(request: Request, bid: int, user: User = Depends(current_user),
                               db: Session = Depends(get_db)):
    booking = _booking_for_contact(db, bid, user)
    form = await request.form()
    draft = {key: form.get(key, "") for key in rs.CONTACT_FIELDS}
    if any(len(form.getlist(key)) != 1 or not isinstance(draft[key], str) for key in rs.CONTACT_FIELDS):
        raise HTTPException(422, "Unvollständige Kontaktdaten. Bitte die Buchung neu öffnen.")
    contact, errors = rs.booking_contact_from(draft, email_optional=True)
    if errors:
        return _booking_contact_page(request, user, booking, contact, errors=errors)
    rs.change_contact(db, booking, contact, user)
    db.commit()
    flash(request, "Kontaktdaten gespeichert. Termin und Preis bleiben unverändert.")
    return redirect(f"/resources/bookings/{booking.id}")


@app.get("/resources/bookings/{bid:int}")
def booking_detail(request: Request, bid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, lvl = _booking(db, bid, user, 1)
    if b.status in rs.INDIVIDUAL_STATES:
        return redirect(f"/resources/bookings/{b.id}/einzelfallangebot")
    res = b.resource
    items = fm.questions(rs.fields(res))
    answers = rs.answers_of(b)
    series = db.scalars(select(ResourceBooking).where(ResourceBooking.series_id == b.series_id,
                                                      ResourceBooking.id != b.id).order_by(ResourceBooking.starts_at)).all() if b.series_id else []
    group = [m for m in rs.group_members(db, b) if m.id != b.id] if b.group_ref else []
    extra_payments = [p for p in rs.payments_of(db, b) if p.id not in (b.payment_id, b.deposit_payment_id) and p.kind not in ("resource_actual","resource_cancellation")]
    native_checks = price_rules.native_request_saved_checks(db, b) if lvl >= 3 else ()
    deposit_evidence = rs._json(b.deposit_evidence_json, {}) if lvl >= 3 else {}
    extra_rule_evidence=rs._json(b.extra_rule_evidence_json, []) if lvl>=3 else []
    individual_evidence=rs._json(b.individual_evidence_json,{}) if lvl>=3 else {}
    from . import resource_tariff_proof
    proof_required = lvl >= 3 and resource_tariff_proof.required(b)
    proof_receipt = resource_tariff_proof.current_receipt(b) if proof_required and b.status == "requested" else None
    tariff_proof = rs._json(b.tariff_proof_json, {}) if lvl>=3 else {}
    from . import resource_actual_costs,resource_payment_terms,resource_priority
    priority_decision=resource_priority.reviewed_for_view(db,b) if lvl>=3 else None
    terms_rows,terms_condition=resource_payment_terms.rows_for_view(db,b)
    terms_error=resource_payment_terms.view_error(db,b,terms_rows)
    actual_records=resource_actual_costs.rows_for_view(db,b) if lvl>=3 else []
    for row in actual_records:
        if row["payment"] and row["payment"].kind=="resource_club_actual" and not pay.can_manage(db,user,row["payment"]):row["payment"]=None
    from . import resource_cancellation
    cancellation=resource_cancellation.decision_of(b) if lvl>=3 else None
    correction_available=False;correction_error=""
    if cancellation:
        from . import resource_cancellation_correction as correction
        try:
            snapshot=resource_cancellation.source_policy(b)
            if snapshot and snapshot["policy"].get("corrections"):
                try:correction.context(db,b,user);correction_available=True
                except ValueError as exc:correction_error=str(exc)
        except ValueError:pass
    cancellation_payment=resource_cancellation.payment_for(db,b) if cancellation else None
    refund_records=resource_cancellation.refunds_for_view(db,b) if cancellation else []
    from . import resource_deposit_settlement
    deposit_review,deposit_review_error=resource_deposit_settlement.view(db,b) if lvl>=3 else (None,"")
    return render(request, "resource_booking.html", user, b=b, res=res, level=lvl, statuses=rs.STATUSES, when=rs.when_text,
                  units=rs.unit_label(res, rs.unit_ids(b)), lines=rs.lines_of(b), extras=rs.extras_of(b), money=pay.money,
                  questions=items, answers=answers, display=fm.display, handover=rs.handover(b), series=series,
                  proof_required=proof_required, proof_receipt=proof_receipt, tariff_proof=tariff_proof,
                  deferred_extras=rs.open_actual_extras(b),actual_records=actual_records,deferred_rent=rs.has_deferred_rent(b),
                  terms_rows=terms_rows,terms_condition=terms_condition,terms_error=terms_error,terms_edit=lvl>=3 and b.status=="confirmed",
                  priority_decision=priority_decision,
                  cancellation=cancellation,cancellation_payment=cancellation_payment,
                  correction_available=correction_available,correction_error=correction_error,
                  corrections=resource_cancellation.corrections_of(b) if cancellation else [],
                  notice_proof=rs._json(b.notice_proof_json,{}),
                  quota_proof=rs._json(b.annual_quota_proof_json,{}),
                  periodic_proof=rs._json(b.periodic_proof_json,{}),
                  person_evidence=rs._json(b.person_evidence_json,{}),event_price_evidence=rs._json(b.event_price_evidence_json,{}),
                  refund_records=refund_records,deposit_review=deposit_review,deposit_review_error=deposit_review_error,
                  actual_can_settle=lvl>=3 and b.status=="confirmed" and b.ends_at<=utcnow(),
                  can_edit_contact=lvl >= 3 and b.status in rs.CONTACT_EDIT_STATUSES,
                  native_price_locked=bool(native_checks) or b.pricing_basis in ("rules", "native_rules"), native_price_checks=native_checks, deposit_evidence=deposit_evidence, extra_rule_evidence=extra_rule_evidence, day_window_label=rs.day_window_source_label(b) if lvl>=3 else "", individual_evidence=individual_evidence,
                  period_draft=b.status in rs.PRICE_DRAFT_STATES, open_period_draft=b.status == rs.PRICE_DRAFT,
                  can_review_price=lvl >= 3 and "laws" in enabled_modules() and price_rules.can_review_request(b),
                  group=group, extra_payments=extra_payments, billing=b.billing, deposit_box=pay.box(db, user, b.deposit_payment, f"/resources/bookings/{b.id}"),
                  manage_link=rs.manage_link(b), **pay.box(db, user, b.payment, f"/resources/bookings/{b.id}"))


def _individual_offer_booking(db,bid,user):
    b,_=_booking(db,bid,user,3)
    if b.pricing_basis!="individual" or b.status not in rs.INDIVIDUAL_STATES:
        raise HTTPException(404,"Preisanfrage nicht gefunden.")
    return b


def _individual_offer_page(request,db,user,b,*,draft=None,decision_data=None,error="",status=200):
    from . import resource_individual_requests as ind

    context=None
    if b.individual_verified_at is not None and b.status in (rs.INDIVIDUAL_INQUIRY,rs.INDIVIDUAL_OFFERED):
        try:
            intent,q=ind.verify_intent(db,b)
            individual=q.get("individual_proof") or {}
            deposit=q.get("deposit_proof") or {}
            context={"policy":individual.get("policy"),"source_locator":individual.get("source_locator") or q["day_proof"][0]["source_locator"],
                     "usage":q["usage"],"day":q["day"],"deposit_order":deposit if deposit.get("pending") else None}
        except ValueError as exc:
            error=error or str(exc)
    page=render(request,"resource_individual_offer.html",user,b=b,res=b.resource,when=rs.when_text,
                units=rs.unit_label(b.resource,rs.unit_ids(b)),money=pay.money,
                context=context,draft=draft,draft_revision=ind.draft_revision(draft) if draft else "",
                decision_data=decision_data or {},error=error,
                questions=fm.questions(rs.fields(b.resource)),answers=rs.answers_of(b),display=fm.display)
    page.status_code=status
    page.headers["Cache-Control"]="no-store"
    page.headers["Referrer-Policy"]="no-referrer"
    return page


@app.get("/resources/bookings/{bid:int}/einzelfallangebot")
def individual_offer_page(request: Request,bid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    return _individual_offer_page(request,db,user,_individual_offer_booking(db,bid,user))


def _offer_decision_form(form,*,sending=False):
    keys={"csrf"}
    if sending: keys|={"offer_revision","confirm_offer"}
    rent=set(price_rules.policies.DECISION_FIELDS)
    deposit=set(price_rules.policies.DEPOSIT_DECISION_FIELDS)
    received=set(form)-keys
    if received not in (rent,deposit,rent|deposit) or not keys<=set(form) or any(
            len(form.getlist(key))!=1 or not isinstance(form[key],str) for key in form):
        raise HTTPException(422,"Ungültige Einzelfall- oder Kautionsentscheidung.")
    return {key:form[key] for key in received}


def _offer_decisions(raw,actor_id):
    rent=price_rules.policies.decision_from_form(raw,actor_id) if "decision_state" in raw else None
    deposit=price_rules.policies.deposit_decision_from_form(raw,actor_id) if "deposit_order" in raw else None
    return rent,deposit


@app.post("/resources/bookings/{bid:int}/einzelfallangebot/pruefen",dependencies=[Depends(check_csrf)])
async def individual_offer_preview(request:Request,bid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_individual_requests as ind
    b=_individual_offer_booking(db,bid,user)
    raw=_offer_decision_form(await request.form())
    try:
        decision,deposit=_offer_decisions(raw,user.id)
        draft,_=ind.prepare_offer(db,b,decision,user.id,deposit_decision=deposit)
    except ValueError as exc:
        return _individual_offer_page(request,db,user,b,decision_data=raw,error=str(exc),status=422)
    return _individual_offer_page(request,db,user,b,draft=draft,decision_data=raw)


@app.post("/resources/bookings/{bid:int}/einzelfallangebot/senden",dependencies=[Depends(check_csrf)])
async def individual_offer_send(request:Request,bid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_individual_requests as ind
    _individual_offer_booking(db,bid,user)
    form=await request.form()
    raw=_offer_decision_form(form,sending=True)
    if form["confirm_offer"]!="1" or not re.fullmatch(r"[a-f0-9]{64}",form["offer_revision"]):
        raise HTTPException(422,"Bitte die Vorlage des aktuellen Preisangebots bestätigen.")
    connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all()
    b=_individual_offer_booking(db,bid,user)
    try:
        decision,deposit=_offer_decisions(raw,user.id)
        _,changed=ind.record_offer(db,b,decision,user.id,form["offer_revision"],deposit_decision=deposit)
        if changed and not ind.send_offer(db,b):
            raise ValueError("Das Preisangebot konnte nicht per E-Mail vorbereitet werden.")
    except ValueError as exc:
        db.rollback()
        return _individual_offer_page(request,db,user,b,decision_data=raw,error=str(exc),status=409)
    db.commit()
    flash(request,"Preisangebot vorgelegt. Es besteht noch keine Reservierung oder Forderung." if changed else "Dieses Preisangebot wurde bereits vorgelegt.")
    return redirect(f"/resources/bookings/{b.id}/einzelfallangebot")


@app.post("/resources/bookings/{bid:int}/einzelfallangebot/schliessen",dependencies=[Depends(check_csrf)])
def individual_offer_close(request:Request,bid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    _individual_offer_booking(db,bid,user)
    connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all()
    b=_individual_offer_booking(db,bid,user)
    if b.status==rs.INDIVIDUAL_WITHDRAWN:
        raise HTTPException(409,"Diese Preisanfrage wurde bereits geschlossen.")
    b.status=rs.INDIVIDUAL_WITHDRAWN
    db.commit()
    flash(request,"Preisanfrage geschlossen. Keine Buchung oder Abrechnung ausgelöst.")
    return redirect(f"/resources/bookings/{b.id}/einzelfallangebot")


BOOKING_RENT_REVIEW_PATH = "/resources/bookings/{bid:int}/preispruefung"
BOOKING_RENT_OFFER_PATH = BOOKING_RENT_REVIEW_PATH + "/vorschlag"


def _booking_for_price_review(db, bid, user):
    b, _ = _booking(db, bid, user, 3)
    if "laws" not in enabled_modules() or not price_rules.can_review_request(b):
        raise HTTPException(404, "Für diese Anfrage ist die interne Preisprüfung nicht verfügbar.")
    return b


def _booking_rent_review_page(request, db, user, b, usage="", checked=None, error="", status=200):
    proposal = price_rules.propose_request_rent(b, checked) if checked is not None else None
    saved = price_rules.latest_request_check(db, b)
    offer = (price_rules.request_rent_offer(b, checked)
             if checked and saved and saved.revision == checked.revision else None)
    prepared = price_rules.latest_request_offer(db, b)
    response = render(request, "resource_booking_price_review.html", user, b=b, usage=usage, checked=checked,
                      proposal=proposal, saved=saved, offer=offer, prepared=prepared, error=error, money=pay.money,
                      room=rs.unit_label(b.resource, rs.unit_ids(b)), when=rs.when_text, to_local=to_local)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.status_code = status
    return response


@app.get(BOOKING_RENT_REVIEW_PATH)
def booking_price_review(request: Request, bid: int, user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    b = _booking_for_price_review(db, bid, user)
    requested = request.query_params.getlist("nutzung")
    usage = requested[0].strip() if len(requested) == 1 and len(requested[0]) <= 80 else ""
    checked, error = None, ""
    if requested:
        try:
            if not usage:
                raise ValueError("Bitte genau eine Nutzungsart mit höchstens 80 Zeichen angeben.")
            checked = price_rules.check_request_rent(db, b, usage, price_rules.source_choices(db, b.resource))
        except ValueError as exc:
            error = str(exc)
    return _booking_rent_review_page(request, db, user, b, usage, checked, error)


def _lock_booking_for_price_work(db, bid, user):
    _booking_for_price_review(db, bid, user)
    actor_id = user.id
    # Re-read request, permissions and rule after acquiring the SQLite writer
    # lock. No update, approval or money operation is made on the booking.
    connection = db.connection()
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all()
    user = db.get(User, actor_id, populate_existing=True)
    if user is None or not user.active:
        raise HTTPException(403, "Ihre Freigabe ist nicht mehr verfügbar.")
    b = _booking_for_price_review(db, bid, user)
    cfg = get_settings(db)
    if any(cfg.get(key, "1") != "1" for key in ("module_resources", "module_laws")):
        raise HTTPException(404, "Für diese Anfrage ist die interne Preisprüfung nicht verfügbar.")
    return b, user


def _remember_booking_rent_review(request, db, bid, user, usage, revision):
    b, user = _lock_booking_for_price_work(db, bid, user)
    try:
        checked = price_rules.check_request_rent(db, b, usage, price_rules.source_choices(db, b.resource))
    except ValueError:
        checked = None
    if checked is None or checked.revision != revision:
        db.rollback()
        return _booking_rent_review_page(request, db, user, b, usage, error=(
            "Anfrage oder Preisregel hat sich geändert. Bitte den Grundpreis erneut prüfen."), status=409)
    saved = price_rules.remember_request_check(db, b, checked, user.id)
    db.commit()
    flash(request, "Prüfstand gespeichert. Die Buchung bleibt unverändert." if saved else
          "Dieser Prüfstand ist bereits gespeichert. Die Buchung bleibt unverändert.")
    return redirect(f"/resources/bookings/{bid}/preispruefung")


@app.post(BOOKING_RENT_REVIEW_PATH, dependencies=[Depends(check_csrf)])
async def booking_price_review_save(request: Request, bid: int, user: User = Depends(current_user),
                                    db: Session = Depends(get_db)):
    form = await request.form()
    fields = {"nutzung", "revision"}
    if (set(form) - fields - {"csrf"} or
        any(len(form.getlist(key)) != 1 or not isinstance(form[key], str) for key in fields) or
        not re.fullmatch(r"[a-f0-9]{64}", form["revision"]) or not 1 <= len(form["nutzung"].strip()) <= 80):
        raise HTTPException(422, "Ungültiger Prüfstand. Bitte Grundpreis erneut prüfen.")
    return await run_in_threadpool(_remember_booking_rent_review, request, db, bid, user,
                                   form["nutzung"].strip(), form["revision"])


def _remember_booking_rent_offer(request, db, bid, user, usage, revision):
    b, user = _lock_booking_for_price_work(db, bid, user)
    saved = price_rules.latest_request_check(db, b)
    try:
        checked = price_rules.check_request_rent(db, b, usage, price_rules.source_choices(db, b.resource))
    except ValueError:
        checked = None
    offer = (price_rules.request_rent_offer(b, checked)
             if checked and saved and saved.revision == checked.revision else None)
    if offer is None or offer.baseline_revision != revision:
        db.rollback()
        return _booking_rent_review_page(request, db, user, b, usage, error=(
            "Prüfstand oder gespeicherte Preispositionen haben sich geändert. Bitte erneut prüfen."), status=409)
    changed = price_rules.remember_request_offer(db, saved, offer, user.id)
    db.commit()
    flash(request, "Interner Preisvorschlag gespeichert." if changed else "Dieser interne Preisvorschlag ist bereits gespeichert.")
    return redirect(f"/resources/bookings/{bid}/preispruefung")


@app.post(BOOKING_RENT_OFFER_PATH, dependencies=[Depends(check_csrf)])
async def booking_price_offer_save(request: Request, bid: int, user: User = Depends(current_user),
                                   db: Session = Depends(get_db)):
    form = await request.form()
    fields = {"nutzung", "vorschlagsstand"}
    if (set(form) - fields - {"csrf"} or
        any(len(form.getlist(key)) != 1 or not isinstance(form[key], str) for key in fields) or
        not re.fullmatch(r"[a-f0-9]{64}", form["vorschlagsstand"]) or not 1 <= len(form["nutzung"].strip()) <= 80):
        raise HTTPException(422, "Ungültiger Vorschlagsstand. Bitte Grundpreis erneut prüfen.")
    return await run_in_threadpool(_remember_booking_rent_offer, request, db, bid, user,
                                   form["nutzung"].strip(), form["vorschlagsstand"])


PAYMENT_TERMS_PATH="/resources/bookings/{bid:int}/faelligkeit/{part}"
PAYMENT_TERMS_FIELDS={"event_at","reference","reason"}


def _payment_terms_page(request,db,user,b,part,*,raw=None,draft=None,revision="",error="",status=200):
    from . import resource_payment_terms as terms
    row=None;amount=0
    try:
        snap,_,row=terms.context(db,b,part,user)
        amount=snap[f"{part}_cents"]
    except ValueError as exc:
        status=409;error=error or str(exc)
    page=render(request,"resource_payment_terms.html",user,b=b,part=part,row=row,amount=amount,raw=raw or {},draft=draft,
                revision=revision,error=error,money=pay.money,rule_text=terms.rule_text,
                due_label=to_local(datetime.fromisoformat(draft["due_at"])).strftime("%d.%m.%Y %H:%M Uhr") if draft else "",
                today=to_local(utcnow()).strftime("%Y-%m-%dT%H:%M"))
    page.status_code=status;page.headers["Cache-Control"]="no-store";page.headers["Referrer-Policy"]="no-referrer"
    return page


@app.get(PAYMENT_TERMS_PATH)
def payment_terms_page(request:Request,bid:int,part:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    b,_=_booking(db,bid,user,3)
    return _payment_terms_page(request,db,user,b,part)


def _payment_terms_form(form,*,settling=False):
    meta={"csrf"}|({"assessment_revision","confirm_assessment"} if settling else set())
    if not meta<=set(form)<=meta|PAYMENT_TERMS_FIELDS or any(len(form.getlist(k))!=1 or not isinstance(form[k],str) for k in form):
        raise HTTPException(422,"Ungültige Fälligkeitsfestsetzung.")
    return {k:form.get(k,"") for k in PAYMENT_TERMS_FIELDS}


@app.post(PAYMENT_TERMS_PATH+"/pruefen",dependencies=[Depends(check_csrf)])
async def payment_terms_preview(request:Request,bid:int,part:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_payment_terms as terms
    b,_=_booking(db,bid,user,3)
    raw=_payment_terms_form(await request.form())
    try:draft,revision=terms.preview(db,b,part,user,raw)
    except ValueError as exc:return _payment_terms_page(request,db,user,b,part,raw=raw,error=str(exc),status=422)
    return _payment_terms_page(request,db,user,b,part,raw=raw,draft=draft,revision=revision)


@app.post(PAYMENT_TERMS_PATH+"/festsetzen",dependencies=[Depends(check_csrf)])
async def payment_terms_settle(request:Request,bid:int,part:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_payment_terms as terms
    _booking(db,bid,user,3)
    form=await request.form();raw=_payment_terms_form(form,settling=True);revision=form["assessment_revision"]
    if form["confirm_assessment"]!="1" or not re.fullmatch(r"[a-f0-9]{64}",revision):
        raise HTTPException(422,"Bitte den aktuellen Prüfstand ausdrücklich festsetzen.")
    connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all()
    b,_=_booking(db,bid,user,3)
    existing=terms.entry_for(db,b,part)
    if existing and existing["revision"]==revision:
        flash(request,"Diese Forderung wurde bereits angelegt.")
        return redirect(f"/resources/bookings/{bid}")
    written=[]
    try:
        entry,payment=terms.settle(db,b,part,user,raw,revision,written_paths=written)
        db.commit()
    except Exception as exc:
        db.rollback()
        for path in written:path.unlink(missing_ok=True)
        b,_=_booking(db,bid,user,3)
        return _payment_terms_page(request,db,user,b,part,raw=raw,error=str(exc) if isinstance(exc,ValueError) else "Fälligkeit konnte nicht gespeichert werden. Bitte erneut prüfen.",status=409)
    flash(request,"Fälligkeit und Forderung dokumentiert. Keine automatische Zahlung oder Benachrichtigung ausgelöst.")
    return redirect(f"/resources/bookings/{bid}")


ACTUAL_COST_PATH="/resources/bookings/{bid:int}/istkosten/{eid:int}"
ACTUAL_COST_FIELDS={"amount","reading_start","reading_end","reference","reason","due_date","due_reason","zero_confirm","collection","billing_month"} | {
    f"ticket_{key}_{i}" for i in range(1,9) for key in ("qty","price")}


def _actual_cost_page(request,db,user,b,eid,*,raw=None,draft=None,revision="",error="",status=200):
    from . import resource_actual_costs as actual
    item=None
    try:
        _,item,_=actual.context(db,b,eid,user)
    except ValueError as exc:
        error=error or str(exc)
        status=409
    page=render(request,"resource_actual_cost.html",user,b=b,eid=eid,item=item,raw=raw or {},draft=draft,
                revision=revision,error=error,money=pay.money,quantity_text=actual.quantity_text,
                today=to_local(utcnow()).date().isoformat())
    page.status_code=status
    page.headers["Cache-Control"]="no-store"
    page.headers["Referrer-Policy"]="no-referrer"
    return page


@app.get(ACTUAL_COST_PATH)
def actual_cost_page(request:Request,bid:int,eid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    b,_=_booking(db,bid,user,3)
    return _actual_cost_page(request,db,user,b,eid)


def _actual_form(form,*,settling=False):
    meta={"csrf"} | ({"assessment_revision","confirm_assessment"} if settling else set())
    if not meta<=set(form)<=meta|ACTUAL_COST_FIELDS or any(
            len(form.getlist(k))!=1 or not isinstance(form[k],str) for k in form):
        raise HTTPException(422,"Ungültige Istkostenfestsetzung.")
    return {k:form.get(k,"") for k in ACTUAL_COST_FIELDS}


@app.post(ACTUAL_COST_PATH+"/pruefen",dependencies=[Depends(check_csrf)])
async def actual_cost_preview(request:Request,bid:int,eid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_actual_costs as actual
    b,_=_booking(db,bid,user,3)
    raw=_actual_form(await request.form())
    try:
        draft,revision,_=actual.preview(db,b,eid,user,raw)
    except ValueError as exc:
        return _actual_cost_page(request,db,user,b,eid,raw=raw,error=str(exc),status=422)
    return _actual_cost_page(request,db,user,b,eid,raw=raw,draft=draft,revision=revision)


@app.post(ACTUAL_COST_PATH+"/festsetzen",dependencies=[Depends(check_csrf)])
async def actual_cost_settle(request:Request,bid:int,eid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_actual_costs as actual
    _booking(db,bid,user,3)
    form=await request.form()
    raw=_actual_form(form,settling=True)
    revision=form["assessment_revision"]
    if form["confirm_assessment"]!="1" or not re.fullmatch(r"[a-f0-9]{64}",revision):
        raise HTTPException(422,"Bitte den aktuellen Prüfstand ausdrücklich festsetzen.")
    connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all()
    b,_=_booking(db,bid,user,3)
    existing=next((x for x in actual.records(b) if x["extra_id"]==eid),None)
    if existing and existing["revision"]==revision:
        flash(request,"Diese Istkostenposition wurde bereits festgesetzt.")
        return redirect(f"/resources/bookings/{b.id}")
    written=[]
    try:
        entry,notified=actual.settle(db,b,eid,user,raw,revision,written_paths=written)
        db.commit()
    except Exception as exc:
        db.rollback()
        for path in written:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                import logging
                logging.getLogger(__name__).exception("Nicht abgeschlossene Istkosten-Datei konnte nicht bereinigt werden.")
        if not isinstance(exc,ValueError):
            import logging
            logging.getLogger(__name__).exception("Istkostenfestsetzung fehlgeschlagen.")
        return _actual_cost_page(request,db,user,b,eid,raw=raw,
            error=str(exc) if isinstance(exc,ValueError) else "Die Festsetzung konnte nicht sicher gespeichert werden.",
            status=409)
    message=("Istkosten festgesetzt und zur gesonderten Sammelzusatzrechnung vorgemerkt." if entry["assessment"].get("collection")=="monthly" else "Istkosten festgesetzt. Zahlungsaufforderung vorbereitet." if notified
             else "Istkosten festgesetzt. Zahlungsaufforderung bitte bei Bedarf gesondert übermitteln." if entry["amount_cents"]
             else "Nachgewiesener Nullbetrag dokumentiert; keine Zahlungsforderung.")
    flash(request,message)
    return redirect(f"/resources/bookings/{b.id}")


CORRECTION_PATH="/resources/bookings/{bid:int}/absage-berichtigen"
CORRECTION_FIELDS={"kind","authority","reference","reason","replacement_id","replacement_reference","new_amount","due_date","due_reason","cash_confirm"}


def _correction_page(request,db,user,b,raw=None,draft=None,revision="",error="",status=200):
    from . import resource_cancellation_correction as correction
    options=[];paid=False
    try:original,current,p=correction.context(db,b,user);options=original["policy"]["corrections"];paid=p.status=="paid"
    except ValueError as exc:error=error or str(exc);status=409
    page=render(request,"resource_cancellation_correction.html",user,b=b,options=options,titles=correction.TITLES,
                  raw=raw or {},draft=draft,revision=revision,error=error,money=pay.money,paid=paid)
    page.status_code=status;page.headers["Cache-Control"]="no-store"
    return page


@app.get(CORRECTION_PATH)
def cancellation_correction_page(request:Request,bid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    b,_=_booking(db,bid,user,3)
    return _correction_page(request,db,user,b)


@app.post(CORRECTION_PATH,dependencies=[Depends(check_csrf)])
async def cancellation_correction_save(request:Request,bid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_cancellation_correction as correction
    b,_=_booking(db,bid,user,3)
    form=await request.form()
    if set(form)-CORRECTION_FIELDS-{"csrf","action","revision","confirm_correction"} or any(
        len(form.getlist(k))!=1 or not isinstance(form[k],str) for k in form):
        raise HTTPException(422,"Ungültige Absageberichtigung.")
    raw={k:form.get(k,"") for k in CORRECTION_FIELDS}
    if form.get("action")=="preview":
        try:draft,revision=correction.preview(db,b,user,raw)
        except ValueError as exc:return _correction_page(request,db,user,b,raw,error=str(exc),status=422)
        return _correction_page(request,db,user,b,raw,draft,revision)
    if form.get("action")!="settle" or form.get("confirm_correction")!="1" or not re.fullmatch(r"[a-f0-9]{64}",form.get("revision","")):
        raise HTTPException(422,"Bitte den geprüften Berichtigungsstand ausdrücklich bestätigen.")
    actor_id=user.id;connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all();actor=db.get(User,actor_id)
    if not actor or not actor.active:raise HTTPException(403)
    b,_=_booking(db,bid,actor,3);written=[]
    try:
        _,queued,corrected=correction.settle(db,b,actor,raw,form["revision"],written_paths=written)
        db.commit()
    except Exception as exc:
        db.rollback()
        for path in written:path.unlink(missing_ok=True)
        return _correction_page(request,db,actor,b,raw,error=str(exc) if isinstance(exc,ValueError) else "Die Berichtigung konnte nicht sicher gespeichert werden.",status=409)
    flash(request,"Absagegebühr berichtigt. Zahlungsstand und gegebenenfalls offene Erstattung bitte prüfen. "+("Berichtigungsmitteilung vorbereitet." if corrected else "Mitteilung bitte ggf. gesondert übermitteln."))
    return redirect(f"/resources/bookings/{bid}")


@app.get("/resources/bookings/{bid:int}/uebernehmen")
def period_promotion_page(request:Request,bid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_period_promotion as promotion
    b,_=_booking(db,bid,user,3)
    try:
        _,revision,q=promotion.preview(db,b)
        error=""
    except ValueError as exc:
        revision,q,error="",None,str(exc)
    response=render(request,"resource_period_promotion.html",user,b=b,q=q,revision=revision,error=error,money=pay.money)
    response.status_code=409 if error else 200
    response.headers["Cache-Control"]="no-store"
    return response


@app.post("/resources/bookings/{bid:int}/uebernehmen",dependencies=[Depends(check_csrf)])
def period_promotion_save(request:Request,bid:int,revision:str=Form(...),confirm_promotion:str=Form(""),
                          user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_period_promotion as promotion
    _booking(db,bid,user,3)
    if confirm_promotion!="1" or not re.fullmatch(r"[a-f0-9]{64}",revision):
        raise HTTPException(422,"Bitte die Übernahme des aktuellen Prüfstands ausdrücklich bestätigen.")
    connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all()
    b,_=_booking(db,bid,user,3)
    if b.status=="requested" and rs._json(b.period_promotion_json,{}).get("revision")==revision and price_rules.native_rule_evidence_current(db,b):
        return redirect(f"/resources/bookings/{b.id}")
    try:
        promotion.promote(db,b,user,revision)
    except ValueError as exc:
        db.rollback()
        flash(request,str(exc),"error")
        return redirect(f"/resources/bookings/{bid}/uebernehmen")
    db.commit()
    flash(request,"Mehrtagesentwurf als Nutzungsanfrage übernommen. Noch nicht bestätigt; keine Zahlungsanforderung ausgelöst.")
    return redirect(f"/resources/bookings/{b.id}")


@app.post("/resources/bookings/{bid:int}/decide", dependencies=[Depends(check_csrf)])
def booking_decide(request: Request, bid: int, accept: str = Form(...), message: str = Form(""),
                   proof_checked: str = Form(""), proof_digest: str = Form(""), proof_reason: str = Form(""),
                   user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, _ = _booking(db, bid, user, 3)
    if b.status in rs.INDIVIDUAL_STATES:
        raise HTTPException(409,"Für eine Preisanfrage muss zuerst das Angebot angenommen werden.")
    if b.status in rs.PRICE_DRAFT_STATES:
        if accept == "1":
            flash(request, rs.PERIOD_DRAFT_NO_SETTLEMENT, "error")
        elif rs.decide(db, b, user, False, message):
            flash(request, "Interner Mehrtagesentwurf verworfen. Keine Nachricht an die buchende Person verschickt.")
        else:
            flash(request, "Der interne Mehrtagesentwurf ist bereits abgeschlossen.", "error")
        db.commit()
        return redirect(f"/resources/bookings/{b.id}")
    proof_review = {"checked":proof_checked,"digest":proof_digest,"reason":proof_reason}
    from . import resource_tariff_proof
    if accept == "1" and resource_tariff_proof.required(b):
        try:
            resource_tariff_proof.review(b,user,proof_review)
        except ValueError as exc:
            flash(request,str(exc),"error")
            return redirect(f"/resources/bookings/{b.id}")
    if rs.decide(db, b, user, accept == "1", message, proof_review=proof_review):
        flash(request, "Buchung bestätigt – Bestätigung und Zahlungsaufforderung sind unterwegs." if accept == "1" else "Anfrage abgelehnt.")
    else:
        flash(request, ("Nicht möglich: Der belegte Preisstand ist veraltet, unvollständig oder der Zeitraum nicht verfügbar."
                        if b.pricing_basis in ("rules", "native_rules") and accept == "1"
                        else "Nicht möglich – der Zeitraum ist inzwischen anderweitig belegt oder die Anfrage ist schon entschieden."), "error")
    db.commit()
    return redirect(f"/resources/bookings/{b.id}")


REFUND_PATH="/resources/bookings/{bid:int}/absage-erstattung/{pid:int}"


@app.get(REFUND_PATH)
def cancellation_refund_page(request:Request,bid:int,pid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_cancellation
    b,_=_booking(db,bid,user,3)
    try:
        row,revision=resource_cancellation.refund_preview(db,b,pid)
        error=""
    except ValueError as exc:
        row,revision,error=None,"",str(exc)
    response=render(request,"resource_cancel_refund.html",user,b=b,row=row,revision=revision,error=error,money=pay.money,
                    today=to_local(utcnow()).date().isoformat())
    response.status_code=409 if error else 200
    response.headers["Cache-Control"]="no-store"
    return response


@app.post(REFUND_PATH,dependencies=[Depends(check_csrf)])
def cancellation_refund_save(request:Request,bid:int,pid:int,revision:str=Form(...),confirm_refund:str=Form(""),
                            actual_datetime:str=Form(""),reference:str=Form(""),user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_cancellation
    from datetime import time,timezone
    from .db import LOCAL_TZ
    _booking(db,bid,user,3)
    if confirm_refund!="1" or not re.fullmatch(r"[a-f0-9]{64}",revision):
        raise HTTPException(422,"Bitte die aktuelle Erstattung ausdrücklich bestätigen.")
    connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all()
    b,_=_booking(db,bid,user,3)
    try:
        row,expected=resource_cancellation.refund_preview(db,b,pid)
        if expected!=revision:raise ValueError("Der Erstattungsstand hat sich geändert. Bitte erneut prüfen.")
        p=row["payment"]
        occurred=None
        if p.method in ("cash","transfer"):
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}",actual_datetime):
                raise ValueError("Bitte den Zeitpunkt der tatsächlich erfolgten Auszahlung angeben.")
            local=datetime.fromisoformat(actual_datetime)
            aware=local.replace(tzinfo=LOCAL_TZ,fold=0)
            if aware.utcoffset()!=local.replace(tzinfo=LOCAL_TZ,fold=1).utcoffset():
                raise ValueError("Der Auszahlungszeitpunkt ist wegen der Zeitumstellung nicht eindeutig. Bitte gesondert abgleichen.")
            occurred=aware.astimezone(timezone.utc).replace(tzinfo=None)
            minimum=max(b.cancelled_at,datetime.fromisoformat(resource_cancellation.decision_of(b)["at"]),p.paid_at or b.cancelled_at) if p.kind=="resource_cancellation" else b.cancelled_at
            if occurred>utcnow() or occurred<minimum:
                raise ValueError("Bitte den tatsächlichen Auszahlungszeitpunkt seit der Absage angeben.")
            reference=price_rules.policies.decision_text(reference,200,"Auszahlungsnachweis")
        elif actual_datetime:
            raise ValueError("Eine PayPal-Erstattung ist ein neuer Auftrag, keine bereits erfolgte Auszahlung.")
        note=f"Erstattung aufgrund Absage {b.ref}"
        message=pay.refund(db,p,row["remaining"],user.name,note,occurred_at=occurred,cancellation_revision=expected)
        if not message and occurred is not None:
            resource_cancellation.remember_refund_evidence(db,b,p,user,reference,occurred,row["remaining"])
        db.commit()
        flash(request,message or "Erstattung verarbeitet. Zahlungsstand bitte prüfen.","error" if message else "success")
    except ValueError as exc:
        db.rollback()
        flash(request,str(exc),"error")
    return redirect(f"/resources/bookings/{bid}")


@app.get("/resources/bookings/{bid:int}/absage-pruefen")
def booking_cancel_preview(request:Request,bid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_cancellation
    b,_=_booking(db,bid,user,3)
    try:
        draft,revision=resource_cancellation.preview(db,b)
        error=""
    except ValueError as exc:
        draft,revision,error=None,"",str(exc)
    response=render(request,"resource_cancel_preview.html",user,b=b,draft=draft,revision=revision,error=error,money=pay.money)
    response.status_code=409 if error else 200
    response.headers["Cache-Control"]="no-store"
    return response


@app.post("/resources/bookings/{bid:int}/cancel", dependencies=[Depends(check_csrf)])
def booking_cancel(request: Request, bid: int, reason: str = Form(""), cancel_revision:str=Form(""),confirm_cancel:str=Form(""),
                    user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, _ = _booking(db, bid, user, 3)
    if b.status in rs.NO_SETTLEMENT_STATES:
        raise HTTPException(409, "Preisangebote bitte über die gesonderte Anfrage abschließen.")
    if b.pricing_basis in ("rules","native_rules"):
        if confirm_cancel!="1" or not re.fullmatch(r"[a-f0-9]{64}",cancel_revision):
            return redirect(f"/resources/bookings/{b.id}/absage-pruefen")
        connection=db.connection()
        if not connection.connection.driver_connection.in_transaction:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        db.expire_all()
        b,_=_booking(db,bid,user,3)
    written=[]
    info = rs.cancel(db, b, user.name, reason.strip()[:1000], staff=True,revision=cancel_revision,written_paths=written)
    try:
        db.commit()
    except Exception:
        db.rollback()
        for path in written:path.unlink(missing_ok=True)
        raise
    flash(request, ("Buchung storniert. " + info) if b.status=="cancelled" else info,"success" if b.status=="cancelled" else "error")
    return redirect(f"/resources/bookings/{b.id}")


@app.post("/resources/bookings/{bid:int}/handover", dependencies=[Depends(check_csrf)])
async def booking_handover(request: Request, bid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, _ = _booking(db, bid, user, 3)
    if b.status in rs.NO_SETTLEMENT_STATES:
        raise HTTPException(409, "Offene Preisangebote haben keine Übergabe oder Abnahme.")
    data = await request.form()
    part = "back" if data.get("part") == "back" else "out"
    try:info = rs.record_handover(db, b, user.name, part, data)
    except ValueError as exc:
        db.rollback();flash(request,str(exc),"error")
        return redirect(f"/resources/bookings/{b.id}#uebergabe")
    db.commit()
    flash(request, ("Abnahme gespeichert. " if part == "back" else "Übergabe gespeichert. ") + info)
    return redirect(f"/resources/bookings/{b.id}#uebergabe")


@app.post("/resources/bookings/{bid:int}/note", dependencies=[Depends(check_csrf)])
def booking_note(request: Request, bid: int, note: str = Form(""), user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, _ = _booking(db, bid, user, 3)
    if note.strip():
        rs._note(b, f"{user.name}: {note.strip()[:2000]}")
        db.commit()
    return redirect(f"/resources/bookings/{b.id}")


@app.get("/resources/bookings/{bid:int}/pdf")
def booking_pdf(bid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    b, _ = _booking(db, bid, user, 2)
    if b.status in rs.NO_SETTLEMENT_STATES:
        raise HTTPException(409, "Für einen offenen Preisentwurf gibt es keine Buchungsbestätigung.")
    return Response(rs.confirmation_pdf(db, b), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="Buchung-{b.ref}.pdf"'})


@app.get("/resources/bookings/{bid:int}/files/{name}")
def booking_file(bid: int, name: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    from fastapi.responses import FileResponse
    b, level = _booking(db, bid, user, 2)
    if b.pricing_basis == "individual" and not b.individual_verified_at:
        raise HTTPException(404)
    if not re.fullmatch(r"[0-9a-f]{16}(\.[a-z0-9]{1,10})?", name):
        raise HTTPException(404)
    path = settings.data_dir / "resources" / "bookings" / str(b.id) / name
    if not path.is_file():
        raise HTTPException(404)
    from . import resource_tariff_proof
    if b.pricing_basis in ("rules","native_rules","individual"):
        if not any(isinstance(v,list) and any(isinstance(f,dict) and f.get("file")==name for f in v)
                   for v in rs.answers_of(b).values()):
            raise HTTPException(404)
        if resource_tariff_proof.is_proof_file(b,name):
            if (level < 3 or b.status == "unconfirmed"
                    or not resource_tariff_proof.download_matches_receipt(b,name,path)):
                raise HTTPException(404)
    label = next((f["name"] for v in rs.answers_of(b).values() if isinstance(v, list) for f in v
                  if isinstance(f, dict) and f.get("file") == name), name)
    # Dateiname stammt aus dem Upload: Starlette kodiert ihn korrekt (RFC 5987); Inhalt nie im Portal ausführen
    return FileResponse(path, filename=label, media_type="application/octet-stream",
                        headers={"Content-Security-Policy": "default-src 'none'; sandbox", "X-Content-Type-Options": "nosniff",
                                 "Cache-Control":"no-store", "Referrer-Policy":"no-referrer"})


# --- Interne Buchung / Serie ---------------------------------------------------------------

PRICED_REQUEST_PATH = "/resources/{rid:int}/buchungsanfrage-mit-preis"
PRICED_REQUEST_FIELDS = ("am", "tariff_id", "room_key", "usage", "persons")
PRICED_REQUEST_OPTIONAL_FIELDS = ("bis", "folge_nutzung", "daily_usages", "price_choice","quota_club_id",*price_rules.DURATION_INPUT_FIELDS)


def _supports_priced_request(res):
    # This first path is intentionally not the public form, instant booking,
    # an import of past bookings, or a shortcut around extra choices/conditions.
    return (res.active and res.mode == "request" and bool(rs.modes(res)) and bool(res.tariffs)
            and not (rs.fields(res) or res.terms_text or res.terms_file
                     or any(ref.get("accept") for ref in rs.legal_raw(res))))


def _priced_request_resource(db, rid, user):
    res, _ = _res(db, rid, user, 3)
    if "laws" not in enabled_modules() or not _supports_priced_request(res):
        raise HTTPException(404, "Die interne Nutzungsanfrage mit geprüftem Preis ist hier nicht verfügbar.")
    return res


def _priced_request_page(request, db, user, res, values, *, quote=None, error="", status=200,
                         individual_needed=None, decision_data=None, deposit_needed=None, deposit_data=None):
    response = render(request, "resource_priced_request.html", user, res=res, values=values, quote=quote,
                      error=error, money=pay.money, rooms=price_rules.native_request_rooms(db, res),
                      individual_needed=individual_needed, decision_data=decision_data or {},
                      deposit_needed=deposit_needed,deposit_data=deposit_data or {},
                      has_person_price=rs.needs_persons(res), has_event_choice=price_rules.includes_event_choice(price_rules.native_rule_rows(db,res)),
                      rule_extra_ids=price_rules.overridable_extra_ids(price_rules.native_rule_rows(db,res)),extra_price=rs.extra_price_text,when=rs.when_text,
                      rule_modes=rs.modes(res),duration_blocks=price_rules.duration_block_options(res) if "block" in rs.modes(res) else [],
                      rule_usages=sorted({row.usage for row in price_rules.native_rule_rows(db,res)}),
                      quota_clubs=price_rules.quotas.verified_clubs(db),participant_groups=price_rules.participant_groups(db,res))
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.status_code = status
    return response


def _periodic_legal_agreement(db,aid,user):
    from . import resource_periodic_agreements as agreements
    agreement=db.get(agreements.ResourcePeriodicAgreement,aid)
    if agreement is None:raise HTTPException(404)
    res,_=_res(db,agreement.resource_id,user,3)
    if "laws" not in enabled_modules():raise HTTPException(404)
    return agreement,res


def _periodic_assessment_page(request,db,user,agreement,res,raw=None,draft=None,revision="",error="",status=200):
    from . import resource_periodic_assessments as assess
    from . import resource_periodic_agreements as agreements
    try:state=agreements.current_snapshot(db,agreement)
    except ValueError as exc:
        state={};error=error or str(exc);status=409
    rows=list(db.scalars(select(assess.ResourcePeriodicAssessment).where(assess.ResourcePeriodicAssessment.agreement_id==agreement.id).order_by(assess.ResourcePeriodicAssessment.period_start)))
    page=render(request,"resource_periodic_assessment.html",user,agreement=agreement,res=res,state=state,
         raw=raw or {},draft=draft,revision=revision,error=error,rows=rows,money=pay.money,
         can_archive=assess.archive_area(db,res,user) is not None)
    page.status_code=status;page.headers["Cache-Control"]="no-store"
    return page


@app.get("/resources/nutzungsvertraege/{aid:int}/abrechnung")
def periodic_assessment_page(request:Request,aid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    agreement,res=_periodic_legal_agreement(db,aid,user)
    return _periodic_assessment_page(request,db,user,agreement,res)


@app.post("/resources/nutzungsvertraege/{aid:int}/abrechnung",dependencies=[Depends(check_csrf)])
async def periodic_assessment_submit(request:Request,aid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_periodic_assessments as assess
    agreement,res=_periodic_legal_agreement(db,aid,user)
    form=await request.form()
    fields={"period_start","credit_days","reference","reason","due_date","due_reason","complete","zero_confirm","archive","report_received","report_reference","report_confirm","report_late_reason"}
    if set(form)-{"csrf","action","revision","confirm_assessment"}-fields or any(len(form.getlist(k))!=1 or not isinstance(form[k],str) for k in form):
        raise HTTPException(422,"Ungültige Abrechnungsdaten.")
    raw={k:form.get(k,"") for k in fields}
    if form.get("action")=="preview":
        try:draft,revision=assess.preview(db,agreement,user,raw)
        except ValueError as exc:return _periodic_assessment_page(request,db,user,agreement,res,raw,error=str(exc),status=422)
        return _periodic_assessment_page(request,db,user,agreement,res,raw,draft,revision)
    if form.get("action")!="settle" or form.get("confirm_assessment")!="1" or not re.fullmatch(r"[a-f0-9]{64}",form.get("revision","")):
        raise HTTPException(422,"Bitte den geprüften Abrechnungsstand ausdrücklich festsetzen.")
    actor_id=user.id;connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all();actor=db.get(User,actor_id)
    if not actor or not actor.active:raise HTTPException(403)
    agreement,res=_periodic_legal_agreement(db,aid,actor)
    paths=[]
    try:
        row,payment=assess.settle(db,agreement,actor,raw,form["revision"],written_paths=paths)
        db.commit()
    except (ValueError,OSError) as exc:
        db.rollback()
        for path in paths:path.unlink(missing_ok=True)
        return _periodic_assessment_page(request,db,actor,agreement,res,raw,error=str(exc) if isinstance(exc,ValueError) else "Die Dokumentablage ist fehlgeschlagen.",status=409)
    except Exception:
        db.rollback()
        for path in paths:path.unlink(missing_ok=True)
        raise
    flash(request,"Periodenabrechnung festgesetzt. Keine E-Mail versandt.")
    return redirect(f"/resources/periodenabrechnungen/{row.id}")


def _periodic_assessment_row(db,arid,user):
    from . import resource_periodic_assessments as assess
    row=db.get(assess.ResourcePeriodicAssessment,arid)
    if not row:raise HTTPException(404)
    agreement,res=_periodic_legal_agreement(db,row.agreement_id,user)
    try:state=assess.assessment_of(row);payment=assess.payment_for(db,row)
    except ValueError as exc:raise HTTPException(409,str(exc)) from None
    return row,agreement,res,state,payment


@app.get("/resources/periodenabrechnungen/{arid:int}")
def periodic_assessment_detail(request:Request,arid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    row,agreement,res,state,payment=_periodic_assessment_row(db,arid,user)
    return render(request,"resource_periodic_assessment_detail.html",user,row=row,agreement=agreement,res=res,state=state,payment=payment,money=pay.money)


@app.get("/resources/periodenabrechnungen/{arid:int}/pdf")
def periodic_assessment_pdf(arid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from hashlib import sha256
    from . import resource_periodic_assessments as assess
    row,agreement,res,state,payment=_periodic_assessment_row(db,arid,user)
    content=assess.pdf_bytes(agreement,state,row.payment_ref)
    if sha256(content).hexdigest()!=row.pdf_sha256:raise HTTPException(409,"Der historische Dokumentnachweis stimmt nicht überein.")
    return Response(content,media_type="application/pdf",headers={"Content-Disposition":f'attachment; filename="Periodenabrechnung-{row.id}.pdf"',"Cache-Control":"no-store"})


@app.get("/resources/{rid:int}/nutzungsvertraege")
def periodic_agreements_page(request:Request,rid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_periodic_agreements as agreements
    res,_=_res(db,rid,user,3)
    if "laws" not in enabled_modules():raise HTTPException(404)
    rows=list(db.scalars(select(agreements.ResourcePeriodicAgreement).where(
        agreements.ResourcePeriodicAgreement.resource_id==rid).order_by(agreements.ResourcePeriodicAgreement.starts_on)))
    clubs={c.id:c for c in db.scalars(select(ResourceClub))}
    listing=[]
    for row in rows:
        try:
            stored=agreements.read_snapshot(row)
            agreements.current_snapshot(db,row)
            status=""
        except ValueError as exc:
            status=str(exc)
            try:stored=agreements.read_snapshot(row)
            except ValueError:stored={}
        listing.append({"row":row,"club":clubs.get(row.club_id),"snapshot":stored,"error":status})
    return render(request,"resource_periodic_agreements.html",user,res=res,rows=listing,
          options=agreements.rule_options(db,res),clubs=price_rules.quotas.verified_clubs(db),money=pay.money)


@app.post("/resources/{rid:int}/nutzungsvertraege",dependencies=[Depends(check_csrf)])
async def periodic_agreements_save(request:Request,rid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_periodic_agreements as agreements
    _res(db,rid,user,3)
    if "laws" not in enabled_modules():raise HTTPException(404)
    form=await request.form()
    fields={"rule_key","club_id","starts_on","ends_before","reference","confirmed"}
    if set(form)-{"csrf"}!=fields or any(len(form.getlist(k))!=1 or not isinstance(form[k],str) for k in fields) or form["confirmed"]!="1":
        raise HTTPException(422,"Bitte den geprüften Nutzungsvertrag vollständig bestätigen.")
    actor_id=user.id
    connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all()
    actor=db.get(User,actor_id)
    if actor is None or not actor.active:raise HTTPException(403)
    res,_=_res(db,rid,actor,3)
    try:
        club=price_rules.quotas.club_by_value(db,form["club_id"])
        agreements.create(db,res,club,form["rule_key"],agreements.exact_date(form["starts_on"]),
                          agreements.exact_date(form["ends_before"]),form["reference"],actor_id)
        db.commit()
    except ValueError as exc:
        db.rollback();flash(request,str(exc),"error")
    else:
        flash(request,"Geprüfter Nutzungsvertrag dokumentiert. Keine Buchung oder Zahlungsanforderung ausgelöst.")
    return redirect(f"/resources/{rid}/nutzungsvertraege")


@app.get("/resources/{rid:int}/jahreskontingente")
def annual_quota_page(request:Request,rid:int,year:str="",user:User=Depends(current_user),db:Session=Depends(get_db)):
    res,_=_res(db,rid,user,3)
    if "laws" not in enabled_modules():raise HTTPException(404)
    year=int(year) if re.fullmatch(r"[0-9]{4}",year) else to_local(utcnow()).year
    if not 1900<=year<=9998:raise HTTPException(422)
    qs=price_rules.quotas
    items=list(db.scalars(select(qs.ResourceAnnualQuota).where(qs.ResourceAnnualQuota.resource_id==rid,
                            qs.ResourceAnnualQuota.year==year).order_by(qs.ResourceAnnualQuota.quota_key)))
    clubs={c.id:c for c in db.scalars(select(ResourceClub))}
    return render(request,"resource_annual_quota.html",user,res=res,year=year,
                  policies=qs.policy_options(db,res,year),clubs=qs.verified_clubs(db),
                  grants=[{"row":g,"club":clubs.get(g.club_id),"used":qs.consumed(db,g)} for g in items])


@app.post("/resources/{rid:int}/jahreskontingente",dependencies=[Depends(check_csrf)])
async def annual_quota_save(request:Request,rid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    _res(db,rid,user,3)
    if "laws" not in enabled_modules():raise HTTPException(404)
    form=await request.form()
    fields={"year","club_id","quota_key","external_used","identity","reference","confirmed"}
    if set(form)-{"csrf"}!=fields or any(len(form.getlist(k))!=1 or not isinstance(form[k],str) for k in fields):
        raise HTTPException(422,"Ungültige Kontingentangaben.")
    if not re.fullmatch(r"[0-9]{4}",form["year"]) or not re.fullmatch(r"[0-9]{1,3}",form["external_used"]) or form["confirmed"]!="1":
        raise HTTPException(422,"Bitte den geprüften bisherigen Verbrauch ausdrücklich bestätigen.")
    year=int(form["year"])
    if not 1900<=year<=9998:raise HTTPException(422)
    actor_id=user.id
    connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all()
    actor=db.get(User,actor_id)
    if actor is None or not actor.active:raise HTTPException(403)
    res,_=_res(db,rid,actor,3)
    try:
        qs=price_rules.quotas
        club=qs.club_by_value(db,form["club_id"])
        qs.create_grant(db,res,club,form["quota_key"],year,int(form["external_used"]),form["identity"],form["reference"],actor_id)
        db.commit()
    except ValueError as exc:
        db.rollback()
        flash(request,str(exc),"error")
    else:
        flash(request,"Geprüfter Jahresbestand gespeichert. Keine Buchung oder Zahlungsanforderung ausgelöst.")
    return redirect(f"/resources/{rid}/jahreskontingente?year={year}")


@app.get(PRICED_REQUEST_PATH)
def priced_request(request: Request, rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    res = _priced_request_resource(db, rid, user)
    required = set(PRICED_REQUEST_FIELDS)
    optional = set(PRICED_REQUEST_OPTIONAL_FIELDS) | {f"extra_{x.id}" for x in res.extras if x.active} | price_rules.participant_fields(db,res)
    given = set(request.query_params)
    values = {key: request.query_params.get(key, "") for key in (*PRICED_REQUEST_FIELDS, *PRICED_REQUEST_OPTIONAL_FIELDS)}
    values.update({key:request.query_params[key] for key in given & optional if key.startswith(("extra_","participant_"))})
    if not request.query_params:
        return _priced_request_page(request, db, user, res, values)
    try:
        if not required <= given <= required | optional or any(
                len(request.query_params.getlist(key)) != 1 for key in given):
            raise ValueError("Bitte Datum, Raum, Tarif und Nutzungsart im Formular wählen.")
        quote = price_rules.quote_native_request(db, res, values, user.id)
    except price_rules.IndividualDecisionRequired as exc:
        return _priced_request_page(request, db, user, res, values, individual_needed=exc.context)
    except price_rules.policies.DepositDecisionRequired as exc:
        return _priced_request_page(request,db,user,res,values,deposit_needed=exc.context)
    except ValueError as exc:
        return _priced_request_page(request, db, user, res, values, error=str(exc), status=422)
    return _priced_request_page(request, db, user, res, values, quote=quote)


def _individual_context(db,res,values,actor_id):
    try:
        price_rules.quote_native_request(db,res,values,actor_id)
    except price_rules.IndividualDecisionRequired as exc:
        return exc.context
    except ValueError:
        pass
    return None


@app.post(PRICED_REQUEST_PATH + "/pruefen", dependencies=[Depends(check_csrf)])
async def priced_request_decision_preview(request: Request, rid: int, user: User = Depends(current_user),
                                          db: Session = Depends(get_db)):
    res=_priced_request_resource(db,rid,user)
    form=await request.form()
    required=set(PRICED_REQUEST_FIELDS)
    rent_fields=set(price_rules.policies.DECISION_FIELDS)
    deposit_fields=set(price_rules.policies.DEPOSIT_DECISION_FIELDS)
    optional=set(PRICED_REQUEST_OPTIONAL_FIELDS) | {f"extra_{x.id}" for x in res.extras if x.active} | price_rules.participant_fields(db,res)
    chosen=set(form)-{"csrf"}
    has_rent=bool(chosen & rent_fields)
    has_deposit=bool(chosen & deposit_fields)
    if (not (has_rent or has_deposit) or not required<=chosen<=required|optional|rent_fields|deposit_fields
            or has_rent and not rent_fields<=chosen or has_deposit and not deposit_fields<=chosen
            or any(len(form.getlist(key))!=1 or not isinstance(form[key],str) for key in chosen)):
        raise HTTPException(422,"Ungültige Preis- oder Kautionsentscheidung.")
    values={k:form.get(k,"") for k in (*PRICED_REQUEST_FIELDS,*PRICED_REQUEST_OPTIONAL_FIELDS)}
    values.update({k:form[k] for k in chosen & optional if k.startswith(("extra_","participant_"))})
    raw={k:form[k] for k in rent_fields} if has_rent else {}
    deposit_raw={k:form[k] for k in deposit_fields} if has_deposit else {}
    decision=None
    try:
        decision=price_rules.policies.decision_from_form(raw,user.id) if raw else None
        deposit=price_rules.policies.deposit_decision_from_form(deposit_raw,user.id) if deposit_raw else None
        quote=price_rules.quote_native_request(db,res,values,user.id,individual_decision=decision,deposit_decision=deposit)
    except price_rules.policies.DepositDecisionRequired as exc:
        return _priced_request_page(request,db,user,res,values,deposit_needed=exc.context,
                                    decision_data=raw,deposit_data=deposit_raw)
    except price_rules.IndividualDecisionRequired as exc:
        return _priced_request_page(request,db,user,res,values,individual_needed=exc.context,
                                    decision_data=raw,deposit_data=deposit_raw)
    except ValueError as exc:
        return _priced_decision_error(request,db,user,res,values,raw,deposit_raw,decision,str(exc),422)
    return _priced_request_page(request,db,user,res,values,quote=quote,decision_data=raw,deposit_data=deposit_raw)


def _priced_decision_error(request,db,user,res,values,raw,deposit_raw,decision,error,status):
    individual=None
    deposit_needed=None
    try:
        price_rules.quote_native_request(db,res,values,user.id,individual_decision=decision)
    except price_rules.policies.DepositDecisionRequired as exc:
        deposit_needed=exc.context
    except price_rules.IndividualDecisionRequired as exc:
        individual=exc.context
    except ValueError:
        individual=_individual_context(db,res,values,user.id)
    return _priced_request_page(request,db,user,res,values,error=error,status=status,
                                individual_needed=individual,decision_data=raw,
                                deposit_needed=deposit_needed,deposit_data=deposit_raw)


def _save_priced_request(request, db, rid, user, values, revision, name, decision_data=None, proof_files=(), deposit_data=None, accept_deferred="",accept_periodic="",proof_paper=None):
    actor_id = user.id
    _priced_request_resource(db, rid, user)
    connection = db.connection()
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all()
    user = db.get(User, actor_id, populate_existing=True)
    if user is None or not user.active:
        raise HTTPException(403)
    res = _priced_request_resource(db, rid, user)
    cfg = get_settings(db)
    if any(cfg.get(key, "1") != "1" for key in ("module_resources", "module_laws")):
        raise HTTPException(404)
    decision=None
    try:
        decision=price_rules.policies.decision_from_form(decision_data,user.id) if decision_data else None
        deposit=price_rules.policies.deposit_decision_from_form(deposit_data,user.id) if deposit_data else None
        application_at = utcnow()
        quote = price_rules.quote_native_request(db, res, values, user.id, individual_decision=decision,deposit_decision=deposit,request_at=application_at)
        if not secrets.compare_digest(quote["revision"], revision):
            raise ValueError("Der geprüfte Preisstand hat sich geändert. Bitte erneut prüfen.")
        if quote.get("periodic_proof") and accept_periodic!="1":
            return _priced_request_page(request,db,user,res,values,quote=quote,
                error="Bitte die getrennte Vertragsgebühr ausdrücklich zur Kenntnis nehmen.",status=409,
                decision_data=decision_data,deposit_data=deposit_data)
        if quote.get("deferred_extras") and accept_deferred!="1":
            return _priced_request_page(request,db,user,res,values,quote=quote,
                error="Bitte die spätere Istkostenfestsetzung ausdrücklich zur Kenntnis nehmen.",status=409,
                decision_data=decision_data,deposit_data=deposit_data)
        if quote.get("day_proof") and price_rules.existing_period_draft(db, rid, quote, user.id):
            raise ValueError("Dieser Preisstand ist bereits als offener Mehrtagesentwurf gespeichert.")
    except ValueError as exc:
        db.rollback()
        return _priced_decision_error(request,db,user,res,values,decision_data,deposit_data,decision,str(exc),409)
    club=price_rules.quotas.club_by_value(db,values.get("quota_club_id"))
    contact=(res_clubs.contact(club) if club else {"name":name,"email":""})|{"title":quote["usage"],"persons":quote["persons"]}
    booking = rs.create(db, res, quote, contact, {}, internal=True, by=user.name, pending_internal=True,club=club,
                        price_draft=bool(quote.get("day_proof")))
    booking.created_at = application_at
    booking.pricing_basis = "native_rules"
    from . import resource_tariff_proof
    try:
        if proof_paper:resource_tariff_proof.save_paper(booking,user,proof_paper)
        else:resource_tariff_proof.save_uploads(booking, proof_files)
    except (ValueError, OSError) as exc:
        db.rollback()
        return _priced_request_page(request, db, user, res, values, quote=quote,
                                    error=str(exc) if isinstance(exc, ValueError) else "Der Nachweis konnte nicht gespeichert werden.",
                                    status=422, decision_data=decision_data,deposit_data=deposit_data)
    price_rules.remember_booking_inputs(booking, quote)
    for checked in price_rules.native_request_checks(booking, quote):
        price_rules.remember_request_check(db, booking, checked, user.id)
    db.commit()
    flash(request, "Interner Mehrtagesentwurf gespeichert. Er kann derzeit nicht bestätigt oder abgerechnet werden."
          if quote.get("day_proof") else
          "Interne Anfrage mit geprüftem Buchungspreis gespeichert. Nicht bestätigt; keine Zahlung oder Nachricht ausgelöst.")
    return redirect(f"/resources/bookings/{booking.id}")


@app.post(PRICED_REQUEST_PATH, dependencies=[Depends(check_csrf)])
async def priced_request_save(request: Request, rid: int, user: User = Depends(current_user),
                              db: Session = Depends(get_db)):
    res=_priced_request_resource(db, rid, user)
    form = await request.form()
    keys = set(PRICED_REQUEST_FIELDS) | {"revision", "name"}
    chosen = set(form) - {"csrf", "proof", "accept_deferred","accept_periodic","proof_mode","proof_reference","proof_description","proof_paper_confirm"}
    if any(len(form.getlist(k))>1 for k in ("accept_deferred","accept_periodic","proof_mode","proof_reference","proof_description","proof_paper_confirm")):
        raise HTTPException(422,"Ungültige Kenntnisnahme.")
    optional=set(PRICED_REQUEST_OPTIONAL_FIELDS) | {f"extra_{x.id}" for x in res.extras if x.active} | price_rules.participant_fields(db,res)
    decision_fields=set(price_rules.policies.DECISION_FIELDS)
    deposit_fields=set(price_rules.policies.DEPOSIT_DECISION_FIELDS)
    has_decision=bool(chosen & decision_fields)
    has_deposit=bool(chosen & deposit_fields)
    if (has_decision and not decision_fields<=chosen or has_deposit and not deposit_fields<=chosen
            or not keys <= chosen <= keys | optional | decision_fields | deposit_fields or any(
            len(form.getlist(key)) != 1 or not isinstance(form[key], str) for key in chosen)
            or not re.fullmatch(r"[a-f0-9]{64}", form["revision"])):
        raise HTTPException(422, "Ungültiger Preisstand. Bitte erneut prüfen.")
    name = " ".join(form["name"].split())
    if not 1 <= len(name) <= 255:
        raise HTTPException(422, "Bitte einen Namen mit höchstens 255 Zeichen angeben.")
    from . import resource_tariff_proof
    tariff = next((t for t in res.tariffs if str(t.id) == form["tariff_id"]), None)
    files = [f for f in form.getlist("proof") if getattr(f, "filename", "")]
    try:
        paper=resource_tariff_proof.paper_from_form(form,mandatory=bool(tariff and tariff.needs_proof))
        if paper and files:raise ValueError("Bitte entweder einen Aktennachweis oder Dateien einreichen, nicht beides.")
        proof_files = await resource_tariff_proof.read_uploads(files, mandatory=bool(tariff and tariff.needs_proof and not paper))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return await run_in_threadpool(_save_priced_request, request, db, rid, user,
                                   {key: form.get(key, "") for key in (*PRICED_REQUEST_FIELDS, *PRICED_REQUEST_OPTIONAL_FIELDS)}
                                   | {key:form[key] for key in chosen & optional if key.startswith(("extra_","participant_"))},
                                   form["revision"], name, {k:form[k] for k in decision_fields} if has_decision else None,
                                   proof_files,{k:form[k] for k in deposit_fields} if has_deposit else None,
                                   form.get("accept_deferred",""),form.get("accept_periodic",""),paper)


SERIES_FIELDS={"series_count","series_step","series_name","proof_mode","proof_reference","proof_description",
    "proof_paper_confirm","series_accept_periodic","series_accept_deferred"}


def _priced_series_page(request,user,res,values,raw,*,result=None,error="",status=200):
    page=render(request,"resource_rule_series.html",user,res=res,values=values,raw=raw,result=result,
                error=error,money=pay.money,when=rs.when_text)
    page.status_code=status;page.headers["Cache-Control"]="no-store";page.headers["Referrer-Policy"]="no-referrer"
    return page


@app.post(PRICED_REQUEST_PATH+"/serie",dependencies=[Depends(check_csrf)])
async def priced_series(request:Request,rid:int,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from . import resource_rule_series as series
    res=_priced_request_resource(db,rid,user)
    form=await request.form()
    required=set(PRICED_REQUEST_FIELDS)
    optional=set(PRICED_REQUEST_OPTIONAL_FIELDS)|{f"extra_{x.id}" for x in res.extras if x.active}|price_rules.participant_fields(db,res)
    given=set(form)-{"csrf","action","revision","confirm_series"}-SERIES_FIELDS
    if not required<=given<=required|optional or any(len(form.getlist(k))!=1 or not isinstance(form[k],str) for k in form):
        raise HTTPException(422,"Ungültige Serienanfrage.")
    values={k:form.get(k,"") for k in (*PRICED_REQUEST_FIELDS,*PRICED_REQUEST_OPTIONAL_FIELDS)}
    values.update({k:form[k] for k in given&optional if k.startswith(("extra_","participant_"))})
    raw={k:form.get(k,"") for k in SERIES_FIELDS}
    if form.get("action")=="preview":
        try:result=series.preview(db,res,user,values,raw)
        except ValueError as exc:return _priced_series_page(request,user,res,values,raw,error=str(exc),status=422)
        return _priced_series_page(request,user,res,values,raw,result=result)
    if form.get("action")!="save" or form.get("confirm_series")!="1" or not re.fullmatch(r"[a-f0-9]{64}",form.get("revision","")):
        raise HTTPException(422,"Bitte den geprüften Serienstand ausdrücklich bestätigen.")
    actor_id=user.id;connection=db.connection()
    if not connection.connection.driver_connection.in_transaction:connection.exec_driver_sql("BEGIN IMMEDIATE")
    db.expire_all();actor=db.get(User,actor_id)
    if not actor or not actor.active:raise HTTPException(403)
    res=_priced_request_resource(db,rid,actor)
    cfg=get_settings(db)
    if any(cfg.get(k,"1")!="1" for k in ("module_resources","module_laws")):raise HTTPException(404)
    try:
        bookings=series.save(db,res,actor,values,raw,form["revision"])
        db.commit()
    except ValueError as exc:
        db.rollback()
        return _priced_series_page(request,actor,res,values,raw,error=str(exc),status=409)
    except Exception:
        db.rollback()
        return _priced_series_page(request,actor,res,values,raw,error="Die Serie konnte nicht vollständig gespeichert werden. Keine Anfrage wurde übernommen.",status=409)
    flash(request,f"{len(bookings)} einzeln geprüfte Anfragen als Serie gespeichert. Keine Bestätigung, Zahlungsanforderung oder Nachricht ausgelöst.")
    return redirect(f"/resources/bookings/{bookings[0].id}")


@app.get("/resources/{rid:int}/book")
def internal_book(request: Request, rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 3)
    if res.price_rule_mode == "rules":
        return redirect(f"/resources/{rid}/buchungsanfrage-mit-preis")
    from .routes_resources_public import booking_ctx
    context=booking_ctx(db,res)
    seminar_session=request.query_params.get('seminar_session','')
    if seminar_session.isdigit():
        from .db import SeminarSession,Seminar
        from . import seminars
        term=db.get(SeminarSession,int(seminar_session))
        row=db.get(Seminar,term.seminar_id) if term else None
        if term and term.resource_id==rid and not term.cancelled and seminars.may_plan(db,user,row):
            start,end=to_local(term.starts_at),to_local(term.ends_at)
            context['draft']={'mode':'hour' if 'hour' in context['res_modes'] else context['res_modes'][0], 'date':start.strftime('%Y-%m-%d'),'date_from':start.strftime('%Y-%m-%d'),'date_to':end.strftime('%Y-%m-%d'),'time_from':start.strftime('%H:%M'),'time_to':end.strftime('%H:%M'),'title':row.title,'name':user.name,'email':user.email,'persons':row.capacity}
    priced_request = (_supports_priced_request(res) and "laws" in enabled_modules()
                      and bool(price_rules.list_rules(db, res)))
    return render(request, "resource_book.html", user, **context, staff=True, priced_request=priced_request)


@app.post("/resources/{rid:int}/book", dependencies=[Depends(check_csrf)])
async def internal_book_save(request: Request, rid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    res, _ = _res(db, rid, user, 3)
    if res.price_rule_mode == "rules":
        raise HTTPException(409, "Bitte eine Anfrage mit belegtem Preis erfassen.")
    data = await request.form()
    contact, errors = rs.contact_from(data)
    errors = [e for e in errors if "E-Mail" not in e or str(data.get("email", "")).strip()]
    contact["email"] = contact["email"] if "@" in contact["email"] else ""
    if not contact["name"]:
        contact["name"] = user.name
        errors = [e for e in errors if "Namen" not in e]
    free = data.get("free") == "1"
    repeat = _int(data.get("repeat_weeks"), 0, 52, 0)
    until = rs._date(data.get("repeat_until"))
    series_id = secrets.token_hex(6) if repeat and until else ""
    q = rs.quote(db, res, data, staff=True)
    if errors or not q["ok"]:
        for e in errors + q["errors"]:
            flash(request, e, "error")
        return redirect(f"/resources/{res.id}/book")
    made, skipped = [], []
    shift = timedelta(0)
    while True:
        qq = q if not shift else rs.quote(db, res, _shifted(data, shift), staff=True)
        if qq["ok"]:
            b = rs.create(db, res, qq, contact, {}, internal=True, by=user.name, free=free, series_id=series_id)
            b.decided_at, b.decided_by = utcnow(), user.name
            if b.total_cents and b.email:
                rs._finalize(db, b)
            made.append(b)
        else:
            skipped.append(rs.when_text(ResourceBooking(starts_at=qq["start"], ends_at=qq["end"], mode=qq["mode"])) if qq["start"] else "?")
        if not series_id:
            break
        shift += timedelta(weeks=repeat)
        if (to_local(q["start"]).date() + shift) > until or len(made) + len(skipped) >= 200:
            break
    db.commit()
    msg = f"{len(made)} Buchung(en) eingetragen."
    if skipped:
        msg += f" Übersprungen (belegt): {', '.join(skipped[:8])}{' …' if len(skipped) > 8 else ''}"
    flash(request, msg, "error" if skipped and not made else "ok")
    return redirect(f"/resources/bookings/{made[0].id}" if made else f"/resources/{res.id}")


class _Shifted(dict):
    def getlist(self, key):
        v = self.get(key, [])
        return v if isinstance(v, list) else [v]


def _shifted(data, delta: timedelta):
    out = _Shifted({k: (data.getlist(k) if len(data.getlist(k)) > 1 or k in ("units", "blocks") else data.get(k)) for k in data.keys()})
    for key in ("date", "date_from", "date_to"):
        d = rs._date(out.get(key))
        if d:
            out[key] = (d + delta).isoformat()
    return out


# --- Geteilte Kalender ---------------------------------------------------------------------

@app.get("/resources/calendars")
def calendars(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    _module_on()
    items = [(r, lvl) for r, lvl in rs.visible(db, user)]
    if not items:
        raise HTTPException(403)
    own = db.scalars(select(ResourceCalendar).order_by(ResourceCalendar.created_at.desc())).all()
    own = [c for c in own if user.is_admin or c.created_by_id == user.id]
    names = {r.id: r.name for r, _ in items}
    return render(request, "resource_calendars.html", user, items=items, calendars=own, names=names,
                  base=links.base("resources"))


@app.post("/resources/calendars", dependencies=[Depends(check_csrf)])
async def calendar_create(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    _module_on()
    data = await request.form()
    allowed = {r.id: lvl for r, lvl in rs.visible(db, user)}
    level_name = data.get("level") if data.get("level") in ("busy", "title", "full") else "busy"
    need = {"busy": 1, "title": 1, "full": 2}[level_name]
    ids = [int(x) for x in data.getlist("resources") if str(x).isdigit() and allowed.get(int(x), 0) >= need]
    if not ids:
        flash(request, "Bitte mindestens eine Ressource wählen, für die Sie diese Detailstufe teilen dürfen.", "error")
        return redirect("/resources/calendars")
    cal = ResourceCalendar(name=" ".join(str(data.get("name", "")).split())[:200] or "Belegungskalender",
                           token=secrets.token_urlsafe(24), level=level_name, tentative=data.get("tentative") == "1",
                           resource_ids=",".join(map(str, ids)), created_by_id=user.id, embed=data.get("embed") == "1")
    db.add(cal)
    db.commit()
    flash(request, "Kalender-Link erstellt.")
    return redirect(f"/resources/calendars#cal-{cal.id}")


@app.post("/resources/calendars/{cid:int}/delete", dependencies=[Depends(check_csrf)])
def calendar_delete(request: Request, cid: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    cal = db.get(ResourceCalendar, cid)
    if cal is None or not (user.is_admin or cal.created_by_id == user.id):
        raise HTTPException(404)
    db.delete(cal)
    db.commit()
    flash(request, "Link widerrufen – Abos damit funktionieren nicht mehr.")
    return redirect("/resources/calendars")


# --- Feiertage ---------------------------------------------------------------------------------

@app.get("/resources/holidays")
def holidays_page(request: Request, year: int = 0, user: User = Depends(res_user), db: Session = Depends(get_db)):
    _module_on()
    year = year or to_local(utcnow()).year
    cfg = get_settings(db)
    custom = db.scalars(select(CustomHoliday).order_by(CustomHoliday.day)).all()
    return render(request, "resource_holidays.html", user, year=year, state=cfg.get("holiday_state", "RP"),
                  states=holidays.STATES, days=holidays.special_days(db, year), custom=custom)


@app.post("/resources/holidays", dependencies=[Depends(check_csrf)])
def holidays_save(request: Request, state: str = Form(""), day: str = Form(""), name: str = Form(""),
                  user: User = Depends(res_user), db: Session = Depends(get_db)):
    if state in holidays.STATES:
        if not user.is_admin and state != get_settings(db).get("holiday_state"):
            raise HTTPException(403, "Das Bundesland stellen Admins ein.")
        set_setting(db, "holiday_state", state)
    d = rs._date(day)
    if d and name.strip():
        db.add(CustomHoliday(day=d, name=" ".join(name.split())[:120]))
    db.commit()
    flash(request, "Gespeichert.")
    return redirect(f"/resources/holidays?year={d.year if d else date.today().year}")


@app.post("/resources/holidays/{hid:int}/delete", dependencies=[Depends(check_csrf)])
def holidays_delete(request: Request, hid: int, user: User = Depends(res_user), db: Session = Depends(get_db)):
    h = db.get(CustomHoliday, hid)
    if h:
        db.delete(h)
        db.commit()
    return redirect("/resources/holidays")


# --- Darstellung: Farben je Art (Karte und Katalog) -------------------------------------------

@app.get("/resources/darstellung")
def resources_look(request: Request, user: User = Depends(res_user), db: Session = Depends(get_db)):
    _module_on()
    from . import res_view
    cats = sorted({r.category for r in db.scalars(select(Resource)) if r.category})
    try:
        chosen = json.loads(get_settings(db).get("res_category_colors") or "{}")
    except ValueError:
        chosen = {}
    return render(request, "resource_look.html", user, cats=cats, colors=res_view.category_colors(db, cats), chosen=chosen)


@app.post("/resources/darstellung", dependencies=[Depends(check_csrf)])
async def resources_look_save(request: Request, user: User = Depends(res_user), db: Session = Depends(get_db)):
    _module_on()
    from . import res_view
    data = await request.form()
    out = {}
    if data.get("action") != "reset":
        for key in data.keys():
            if key.startswith("c_"):
                cat, color = key[2:][:80], str(data.get(key) or "")
                if res_view.COLOR_RE.match(color) and data.get("auto_" + key[2:]) != "1":
                    out[cat] = color
    set_setting(db, "res_category_colors", json.dumps(out, ensure_ascii=False))
    db.commit()
    flash(request, "Farben gespeichert." if data.get("action") != "reset" else "Alle Farben wieder automatisch.")
    return redirect("/resources/darstellung")
