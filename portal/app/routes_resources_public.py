"""Ressourcenbuchung – öffentlich: Katalog mit Karte und Verfügbarkeitssuche, Buchen (auch mehrere Ressourcen in
einer Buchung über die Merkliste), Warteliste, Vereinszugang, Buchung verwalten, geteilte Belegungskalender."""

import json
import re
import secrets
from datetime import datetime, time, timedelta
from urllib.parse import urlencode

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .resource_input_errors import ResourceInputError, public_message
from . import resource_price_rules as price_rules, resource_individual_requests as ind
from . import caretakers, forms as fm, links, notify, payments as pay, photos, res_clubs, res_wait, resources as rs
from .config import settings
from .db import (
    Resource, ResourceBooking, ResourceCalendar, ResourceClub, ResourcePhoto, ResourceWait, User, get_settings,
    to_local, utcnow,
)
from .main import app, check_csrf, enabled_modules, flash, get_db, rate_limit, redirect, render, session_user
from .routes_resources import VIEWS, _range, files_dir, list_view, remember_view

PRICE_REVIEW_MESSAGE = "Für diese Ressource sind derzeit keine neuen Online-Anfragen möglich."

CART = "res_cart"   # Sitzung: {"group": …, "contact": {…}} solange eine Sammelbuchung zusammengestellt wird


def _module_on() -> None:
    if "resources" not in enabled_modules():
        raise HTTPException(404, "Die Ressourcenbuchung ist auf diesem Server nicht eingeschaltet.")


def _public_res(db, slug: str) -> Resource:
    _module_on()
    res = db.scalar(select(Resource).where(Resource.slug == slug))
    if res is None or not res.active or not res.public:
        raise HTTPException(404, "Diese Ressource gibt es nicht oder sie ist nicht buchbar.")
    return res


def _cart(request, db) -> list[ResourceBooking]:
    """Vorgemerkte Teile der Sammelbuchung, die gerade zusammengestellt wird."""
    group = (request.session.get(CART) or {}).get("group")
    if not group:
        return []
    rows = db.scalars(select(ResourceBooking).where(ResourceBooking.group_ref == group,
                                                    ResourceBooking.status == "unconfirmed").order_by(ResourceBooking.id)).all()
    if not rows:
        request.session.pop(CART, None)
    return list(rows)


def _rules_available(res):
    return (res.price_rule_mode == "rules" and res.online_price_review and res.active and res.public
            and res.mode == "request" and bool(rs.modes(res)) and "laws" in enabled_modules())


def booking_ctx(db, res: Resource, request=None, club=None) -> dict:
    cart = _cart(request, db) if request is not None else []
    rule_public = _rules_available(res)
    choices = price_rules.native_request_rooms(db, res) if rule_public else {}
    rule_rows = price_rules.native_rule_rows(db, res) if rule_public else []
    rule_usages = sorted({row.usage for row in rule_rows if row.room_key in choices})
    quota_available=price_rules.includes_annual_quota(rule_rows)
    periodic_available=price_rules.includes_periodic(rule_rows)
    return {"rule_public": rule_public,"participant_groups":price_rules.participant_groups(db,res) if rule_public else [], "quota_available":quota_available,"periodic_available":periodic_available,"rule_rooms": choices, "rule_usages": rule_usages, "rule_has_choice": price_rules.includes_event_choice(rule_rows), "rule_extra_ids":price_rules.overridable_extra_ids(rule_rows),
            "individual_available":bool(ind.configured_rules(db,res)) if rule_public else False,
            "rule_modes":rs.modes(res),"duration_blocks":price_rules.duration_block_options(res) if rule_public and "block" in rs.modes(res) else [],
            "res": res, "modes": rs.MODES, "res_modes": rs.modes(res), "blocks": rs.blocks(res), "hours": rs.hours(res),
            "extra_per": rs.EXTRA_PER, "extra_price": rs.extra_price_text, "extra_cancel": rs.extra_cancel_text,
            "needs_persons": rs.needs_persons(res), "legal": rs.legal_refs(db, res), "money": pay.money, "items": rs.fields(res), "values": {}, "errors": {},
            "other": {}, "cancel_rules": rs.cancel_rules_text(res), "club": club, "cart": cart,
            "club_tariff": next((t for t in res.tariffs if club and club.tariff_name
                                 and t.name.strip().lower() == club.tariff_name.strip().lower()), None),
            "today": to_local(utcnow()).date().isoformat(),
            "min_date": (to_local(utcnow()) if rule_public else to_local(utcnow()) + timedelta(hours=res.min_notice_hours or 0)).date().isoformat(),
            "max_date": (to_local(utcnow()) + timedelta(days=res.max_advance_days or 365)).date().isoformat()}


def page_ctx(db, res: Resource, request) -> dict:
    """Zusätzliche Angaben für die öffentliche Ressourcenseite: Anbieter, Ausstattung als Symbole, Preise,
    Farbe der Art, Kartenpunkt."""
    from . import orgs, res_view
    cats = [c for (c,) in db.execute(select(Resource.category).where(Resource.active.is_(True), Resource.public.is_(True)))]
    colors = res_view.category_colors(db, cats)
    feature, geo = None, None
    if res.lat is not None and res.lon is not None:
        feature = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [res.lon, res.lat]},
                   "properties": {"name": res.name, "color": colors.get(res.category, colors[""])}}
        from .routes_maps import map_bundle
        geo = map_bundle(db, request, None, None, "forms")
    return {"provider": res.provider if res.provider and res.provider.active else None, "provider_logo": orgs.logo_url,
            "facts": res_view.facts(res), "price_rows": res_view.price_rows(res), "price_from": res_view.price_from(res),
            "price_unit": res_view.price_from_unit(res), "cat_color": colors.get(res.category, colors[""]),
            "feature": feature, "geo_bundle": geo, "extras_public": [x for x in res.extras if x.active]}


# --- Katalog -------------------------------------------------------------------------------

@app.get("/r")
def catalog(request: Request, db: Session = Depends(get_db)):
    _module_on()
    from . import orgs, res_view
    f = {k: request.query_params.get(k, "").strip()[:100] for k in ("q", "category", "date", "persons", "anbieter")}
    rows = db.scalars(select(Resource).where(Resource.active.is_(True), Resource.public.is_(True))
                      .order_by(Resource.position, Resource.name)).all()
    all_rows = rows
    if f["category"]:
        rows = [r for r in rows if r.category == f["category"]]
    if f["anbieter"].isdigit():
        rows = [r for r in rows if r.provider_id == int(f["anbieter"]) or (r.provider and r.provider.parent_id == int(f["anbieter"]))]
    for word in f["q"].lower().split():
        rows = [r for r in rows if word in f"{r.name} {r.location} {r.description} {r.category}".lower()]
    if f["persons"].isdigit():
        rows = [r for r in rows if not r.capacity or r.capacity >= int(f["persons"]) or any(u.capacity >= int(f["persons"]) for u in r.parts)]
    free = {}
    day = rs._date(f["date"])
    if day:
        start, end = rs._utc(datetime.combine(day, time())), rs._utc(datetime.combine(day + timedelta(days=1), time()))
        window_ids=price_rules.day_window_resource_ids(db,[r.id for r in rows if r.price_rule_mode=="rules"])
        for r in rows:
            if r.id in window_ids:
                free[r.id]="Zeitfenster prüfen";continue
            busy = rs.conflicts(db, r, None, start, end)
            if not busy:
                free[r.id] = "frei"
            elif r.parts and any(not rs.conflicts(db, r, {u.id}, start, end) for u in r.parts):
                free[r.id] = "teilweise frei"
            elif "hour" in rs.modes(r) or "block" in rs.modes(r):
                free[r.id] = "teilweise belegt"
            else:
                free[r.id] = "belegt"
    categories = sorted({r.category for r in db.scalars(select(Resource).where(Resource.active.is_(True), Resource.public.is_(True))) if r.category})
    colors = res_view.category_colors(db, [r.category for r in all_rows])
    providers = sorted({r.provider for r in all_rows if r.provider is not None and r.provider.active},
                       key=lambda o: (o.position, o.name))

    def props(r):
        return {"id": r.id, "name": r.name, "url": f"/r/{r.slug}", "color": colors.get(r.category, colors[""]),
                "category": r.category, "location": r.location, "capacity": r.capacity or "", "rooms": len(r.parts) or "",
                "price": res_view.public_price_label(r, with_unit=True), "pricing_paused": r.online_price_review,
                "provider": r.provider.name if r.provider else "", "logo": orgs.logo_url(r.provider) if r.provider else "",
                "photo": f"/r/{r.slug}/photo/{r.photos[0].id}?s=thumb" if r.photos else "", "free": free.get(r.id, ""),
                "teaser": (r.description or "").strip().split("\n")[0][:180]}
    features = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [r.lon, r.lat]}, "properties": props(r)}
                for r in rows if r.lat is not None and r.lon is not None]
    geo_bundle = None
    if features:
        from .routes_maps import map_bundle
        geo_bundle = map_bundle(db, request, None, None, "forms")
    embed = request.url.path.startswith("/r-embed")
    view, chosen = list_view(request, "jsm_res_catalog_view")
    keep = {k: v for k, v in f.items() if v}
    view_links = {v: "?" + urlencode({**keep, "ansicht": v}) for v in VIEWS}
    response = render(request, "res_catalog.html", None if embed else session_user(request, db), rows=rows, f=f, free=free,
                      categories=categories, features=features, geo_bundle=geo_bundle, price_label=res_view.public_price_label,
                      colors=colors, providers=providers, provider_logo=orgs.logo_url,
                      embed=embed, cart=[] if embed else _cart(request, db), club=None if embed else res_clubs.current(request, db),
                      signup=get_settings(db).get("res_club_signup") == "1", view=view, view_links=view_links)
    return remember_view(response, "jsm_res_catalog_view", view) if chosen else response


app.add_api_route("/r-embed", catalog, methods=["GET"], include_in_schema=False)


@app.get("/r/{slug}/photo/{pid:int}")
def resource_photo(request: Request, slug: str, pid: int, s: str = "", db: Session = Depends(get_db)):
    """Foto (max. 1600 px) bzw. mit ?s=thumb das Vorschaubild (480 px). Für Fotos aus älteren Versionen wird
    die Vorschau beim ersten Abruf erzeugt."""
    _module_on()
    res = db.scalar(select(Resource).where(Resource.slug == slug))
    user = session_user(request, db)
    if res is None or not (res.active and res.public or user is not None and rs.level(db, user, res) >= 3):
        raise HTTPException(404)
    photo = db.get(ResourcePhoto, pid)
    if photo is None or photo.resource_id != res.id:
        raise HTTPException(404)
    folder = files_dir(res.id)
    name = photo.file
    if s == "thumb":
        if not photo.thumb or not (folder / photo.thumb).is_file():
            try:
                thumb = photos.thumbnail((folder / photo.file).read_bytes())
            except (OSError, ValueError):
                thumb = None
            if thumb:
                photo.thumb = photo.file.rsplit(".", 1)[0] + "-t.jpg"
                (folder / photo.thumb).write_bytes(thumb)
                db.commit()
        name = photo.thumb or photo.file
    path = folder / name
    if not path.is_file():
        raise HTTPException(404)
    # Auch öffentliche Fotos dürfen nach dem Zurückziehen der Ressource nicht aus einem Cache abrufbar bleiben.
    return FileResponse(path, headers={"Cache-Control": "private, no-store"})


@app.get("/r/{slug}/nutzungsordnung.pdf")
def resource_terms(slug: str, db: Session = Depends(get_db)):
    res = _public_res(db, slug)
    if not res.terms_file:
        raise HTTPException(404)
    return FileResponse(files_dir(res.id) / res.terms_file, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="Nutzungsordnung-{res.slug}.pdf"'})


@app.get("/r/{slug}/busy.json")
def resource_busy(slug: str, start: str = "", end: str = "", db: Session = Depends(get_db)):
    res = _public_res(db, slug)
    s, e = _range(start, end)
    return JSONResponse(rs.fc_events(rs.calendar_events(db, [res], s, e, "busy", True)), headers={"Cache-Control": "no-store"})


@app.get("/r/{slug}/month.json")
def resource_month(request: Request, slug: str, m: str = "", mode: str = "", db: Session = Depends(get_db)):
    """Verfügbarkeit je Tag eines Monats (Monatskalender im Buchungsformular)."""
    rate_limit(request, "res-month", limit=120, window=60)
    user = session_user(request, db)
    _module_on()
    res = db.scalar(select(Resource).where(Resource.slug == slug))
    if res is None or not (res.active and res.public or user is not None and rs.level(db, user, res) >= 3):
        raise HTTPException(404)
    try:
        year, month = (int(x) for x in m.split("-")) if m else (to_local(utcnow()).year, to_local(utcnow()).month)
        if not (2000 <= year <= 2100 and 1 <= month <= 12):
            raise ValueError
    except ValueError:
        raise HTTPException(400) from None
    known = {u.id for u in res.parts}
    ids = {int(x) for x in request.query_params.getlist("units") if x.isdigit() and int(x) in known} or None
    if ids is not None and len(ids) == len(known):
        ids = None
    from . import res_view
    data = res_view.month_status(db, res, year, month, ids, mode)
    if user is not None and rs.level(db, user, res) >= 3 and request.query_params.get("staff") == "1":
        # Verwaltung trägt auch außerhalb von Vorlauf/Vorausbuchung ein
        data["days"] = {k: ("free" if v == "off" else v) for k, v in data["days"].items()}
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


@app.get("/r/{slug}/day.json")
def resource_day(request: Request, slug: str, date: str = "", wait: str = "", db: Session = Depends(get_db)):
    """Freie Zeiten eines Tages (zum Antippen im Buchungsformular)."""
    rate_limit(request, "res-day", limit=240, window=60)
    user = session_user(request, db)
    _module_on()
    res = db.scalar(select(Resource).where(Resource.slug == slug))
    if res is None or not (res.active and res.public or user is not None and rs.level(db, user, res) >= 3):
        raise HTTPException(404)
    day = rs._date(date)
    if day is None:
        raise HTTPException(400)
    known = {u.id for u in res.parts}
    ids = {int(x) for x in request.query_params.getlist("units") if x.isdigit() and int(x) in known} or None
    if ids is not None and len(ids) == len(known):
        ids = None
    return JSONResponse(rs.day_free(db, res, day, ids, wait), headers={"Cache-Control": "no-store"})


@app.post("/r/{slug}/quote", dependencies=[Depends(check_csrf)])
async def resource_quote(request: Request, slug: str, db: Session = Depends(get_db)):
    rate_limit(request, "res-quote", limit=120, window=60)
    _module_on()
    user = session_user(request, db)
    res = db.scalar(select(Resource).where(Resource.slug == slug))
    widget=getattr(request.state,"resource_widget",None) is not None or request.url.path.startswith("/r-embed")
    staff = not widget and res is not None and request.query_params.get("staff") == "1" and user is not None and rs.level(db, user, res) >= 3
    if staff and res.price_rule_mode=="rules":
        return JSONResponse({"ok":False,"errors":["Bitte die geprüfte interne Regelanfrage verwenden."],"pricing_paused":True,"waitlist":False},status_code=409)
    if not staff:
        res = _public_res(db, slug)
        if res.price_rule_mode == "rules":
            data = await request.form()
            if not _rules_available(res) or _cart(request, db):
                return JSONResponse({"ok": False, "errors": [PRICE_REVIEW_MESSAGE], "waitlist": False}, status_code=409)
            try:
                if widget and data.get("wait_token"):
                    raise ResourceInputError("Wartelistenangebote werden nur im Portal geöffnet.")
                q,_ = _rule_wait_quote(db,res,data,res_clubs.current(request,db),allow_busy=not widget)
            except ValueError as exc:
                return JSONResponse({"ok": False, "errors": [public_message(exc)], "waitlist": False}, status_code=422)
            visible_days=[]
            for row in q["day_proof"]:
                visible=dict(row)
                if visible.get("periodic_included"):
                    visible["rent_cents"]=None
                if visible.get("deferred_rent"):
                    visible["rent_cents"]=None
                    if visible.get("event_component"):
                        visible["event_component"]=visible["event_component"]|{"cents":None,"unit_cents":None}
                visible_days.append(visible)
            return JSONResponse(rs.quote_json(q) | {"revision": q["revision"],
                "form_revision": price_rules.public_form_revision(db, res), "day_proof": visible_days, "waitlist": bool(res.waitlist and price_rules.rule_waitlist_candidate(q)),
                "cancellation_policy":q["cancellation"]["policy"] if q.get("cancellation") else None,
                "notice_proof":q.get("notice_proof"),"quota_summary":q.get("quota_summary"),"person_evidence":q.get("person_evidence"),
                "priority_review":q.get("priority_review") if q.get("busy") and not widget else None,
                "event_price_evidence":price_rules.special_event_evidence(q)})
        if res.online_price_review:
            return JSONResponse({"ok": False, "pricing_paused": True, "errors": [PRICE_REVIEW_MESSAGE], "waitlist": False}, status_code=409)
    data = await request.form()
    exclude = request.query_params.get("exclude", "")
    q = rs.quote(db, res, data, staff=staff, exclude_id=int(exclude) if staff and exclude.isdigit() else None,
                 club=None if staff else res_clubs.current(request, db), wait_token=str(data.get("wait_token", "")))
    out = rs.quote_json(q)
    out["waitlist"] = bool(not staff and not widget and res.waitlist and q["busy"])
    return JSONResponse(out)


def fm_values(items, data) -> dict:
    out = {}
    for item in fm.questions(items):
        name = f"q_{item['id']}"
        vals = data.getlist(name)
        out[item["id"]] = vals if item["type"] == "checkbox" else (vals[0] if vals else "")
    return out


def _wait_of(db, token: str, res: Resource) -> ResourceWait | None:
    w = db.scalar(select(ResourceWait).where(ResourceWait.token == token)) if token else None
    if w is None or w.resource_id != res.id or w.status != "offered" or not w.offer_until or w.offer_until <= utcnow() or (res.price_rule_mode=="rules")!=res_wait.is_rule(w):
        return None
    return w


def _rule_wait(db,res,data,club):
    token=str(data.get("wait_token",""))
    if not token:return None
    w=_wait_of(db,token,res)
    if (not w or not res_wait.is_rule(w) or not res_wait.rule_available(db,res,priority=res_wait.is_priority(w))
        or not res_wait.rule_owner_matches(w,club)):
        raise ResourceInputError("Das Wartelistenangebot ist nicht mehr verfügbar oder gehört zu einem anderen Konto.")
    return w


def _rule_wait_quote(db,res,data,club,*,allow_busy=False,request_at=None):
    w=_rule_wait(db,res,data,club)
    q=price_rules.quote_rule_booking(db,res,data,club=club,allow_busy=bool(allow_busy and not w),
                                   request_at=request_at,wait_token=w.token if w else "")
    if q.get("busy") and not (res.waitlist or q.get("priority_review")):
        raise ResourceInputError("Der Zeitraum ist belegt.")
    if w and not res_wait.same_scope(w,q):
        raise ResourceInputError("Bitte genau den reservierten Raum und Zeitraum verwenden.")
    if w and res_wait.is_priority(w):
        from . import resource_priority
        if not resource_priority.decision_current(db,w,q):
            raise ResourceInputError("Die belegte Vorrangentscheidung ist nicht mehr eindeutig.")
    return q,w


def _public_price_review_page(request, db, res: Resource) -> Response:
    page = render(request, "res_public.html", session_user(request, db), staff=False,
                  **booking_ctx(db, res, request), **page_ctx(db, res, request))
    page.status_code = 409
    return page


def _lock_public_booking_write(db) -> None:
    connection = db.connection()
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")


def _public_conditions(db, res, club, wait):
    """Immutable form/approval conditions, not SQLAlchemy objects that may refresh."""
    return (
        res.online_price_review_revision, res.mode, res.waitlist,
        res.fields_json, res.terms_text, res.terms_file, res.legal_json,
        rs.legal_refs(db, res), res.self_cancel, res.cancel_free_days, res.cancel_fee_percent,
        res.pay_methods, res.pay_days, res.deposit_methods, res.deposit_guest_choice,
        res.deposit_release, res.cost_center,
        tuple((t.id, t.name, t.needs_proof, t.description) for t in res.tariffs),
        (club.id, club.login_gen, club.billing, club.tariff_name, res_clubs.contact(club)) if club else None,
        (wait.id, wait.status, wait.email, wait.offer_until) if wait else None,
    )


def _public_quote_identity(q):
    """Material facts and amounts from the validated candidate."""
    return (
        q["ok"], q["mode"], q["start"], q["end"], q["unit_ids"],
        q["tariff"].id if q["tariff"] else None, q["persons"],
        q["room_selection_valid"], q["tariff_selection_valid"], q["busy"],
        q["lines"], q["extras"], q["cancel_only"], q["total"], q["deposit"],
        q["errors"], q["warnings"],
    )


def _recheck_public_booking_under_lock(request, db, res: Resource, data, q, conditions) -> Response | None:
    # Re-read all material booking conditions and recalculate before any
    # row, hold, file or notification is created in the write transaction.
    rid, slug = res.id, res.slug
    old_quote = _public_quote_identity(q)
    _lock_public_booking_write(db)
    db.expire_all()
    current = db.scalar(select(Resource).where(
        Resource.id == rid, Resource.slug == slug, Resource.active.is_(True), Resource.public.is_(True)))
    _module_on()
    if current is None:
        raise HTTPException(404, "Diese Ressource gibt es nicht oder sie ist nicht buchbar.")
    if current.online_price_review or current.price_rule_mode == "rules":
        return _public_price_review_page(request, db, current)
    club = res_clubs.current(request, db)
    wait = _wait_of(db, str(data.get("wait_token", "")), current)
    if _public_conditions(db, current, club, wait) == conditions:
        fresh = rs.quote(db, current, data, club=club, wait_token=wait.token if wait else "")
        if _public_quote_identity(fresh) == old_quote:
            # From here onward use only the data recalculated inside the lock.
            q.clear()
            q.update(fresh)
            return None
    flash(request, "Der Preisstand oder die Buchungsbedingungen wurden geändert. Bitte prüfen Sie Ihre Anfrage erneut.", "error")
    ctx = booking_ctx(db, current, request, club)
    ctx.update(draft=data, values=fm_values(rs.fields(current), data), wait=wait)
    page = render(request, "res_public.html", session_user(request, db), staff=False,
                  **ctx, **page_ctx(db, current, request))
    page.status_code = 409
    return page


def _rule_booking_page(request, db, res, data, *, quote=None, error="", field_errors=None, status=200):
    ctx = booking_ctx(db, res, request, res_clubs.current(request, db))
    ctx.update(draft=data, values=fm_values(rs.fields(res), data), errors=field_errors or {},
               rule_quote=quote, rule_error=error,
               rule_form_revision=price_rules.public_form_revision(db, res) if quote else "")
    page = render(request, "res_public.html", session_user(request, db), staff=False,
                  **ctx, **page_ctx(db, res, request))
    page.status_code = status
    if data.get("wait_token"):
        page.headers["Cache-Control"]="no-store";page.headers["Referrer-Policy"]="no-referrer"
    return page


async def _book_rule_request(request, db, res, data):
    if not _rules_available(res) or _cart(request, db):
        return _rule_booking_page(request, db, res, data, error="Regelanfragen werden einzeln gestellt.", status=409)
    widget=getattr(request.state,"resource_widget",None) is not None or request.url.path.startswith("/r-embed")
    if widget and (data.get("wait_token") or data.get("action") in ("wait","priority")):
        return _rule_booking_page(request,db,res,data,error="Wartelistenangebote werden nur im Portal geöffnet.",status=409)
    club = res_clubs.current(request,db)
    keys = ("mode","time_from","time_to","block_ids","am", "bis", "room_key", "tariff_id", "usage", "folge_nutzung", "daily_usages", "persons",
            "action", "revision", "form_revision", "accept_price", "terms", "price_choice","accept_deferred","accept_periodic","wait_token","accept_wait")
    if any(len(data.getlist(key)) > 1 for key in keys) or data.get("website") or "club_id" in data or "quota_club_id" in data:
        raise HTTPException(422, "Ungültige Eingaben.")
    try:
        q,w = _rule_wait_quote(db,res,data,club,allow_busy=not widget and data.get("action") in ("preview","wait","priority"))
    except ValueError as exc:
        return _rule_booking_page(request, db, res, data, error=public_message(exc), status=422)
    if data.get("action") == "preview":
        return _rule_booking_page(request, db, res, data, quote=q)
    form_revision = price_rules.public_form_revision(db, res)
    if data.get("action") in ("wait","priority"):
        priority=data.get("action")=="priority"
        if w or not res_wait.rule_available(db,res,priority=priority) or priority and not q.get("priority_review") or not price_rules.rule_waitlist_candidate(q) or data.get("accept_wait")!="1" or data.get("revision")!=q["revision"] or data.get("form_revision")!=form_revision:
            return _rule_booking_page(request,db,res,data,quote=q,error="Bitte den aktuellen Wartelistenstand prüfen und bestätigen.",status=409)
        if club:
            contact=res_clubs.contact(club)|{"title":" ".join(str(data.get("title","")).split())[:255]}
            errors=[] if contact["title"] else ["Bitte den Anlass angeben."]
        else:contact,errors=rs.contact_from(data)
        if errors or any(getattr(x,"filename","") for k in data.keys() for x in data.getlist(k)):
            return _rule_booking_page(request,db,res,data,quote=q,error=" ".join(errors) or "Nachweisdateien erst bei tatsächlicher Buchungsanfrage einreichen.",status=422)
        slug=res.slug;clubid=club.id if club else None;_lock_public_booking_write(db);db.expire_all()
        res=_public_res(db,slug);club=res_clubs.current(request,db)
        try:
            if ((club.id if club else None)!=clubid or club and any(contact.get(k)!=v for k,v in res_clubs.contact(club).items())
                or not res_wait.rule_available(db,res,priority=priority) or _cart(request,db) or not notify.mail_configured(get_settings(db))):
                raise ResourceInputError("Warteliste derzeit nicht verfügbar.")
            fresh,_=_rule_wait_quote(db,res,data,club,allow_busy=True,request_at=utcnow())
            if fresh["revision"]!=q["revision"] or price_rules.public_form_revision(db,res)!=form_revision or not price_rules.rule_waitlist_candidate(fresh):
                raise ResourceInputError("Verfügbarkeit oder Tarif hat sich verändert. Bitte erneut prüfen.")
            waiting=res_wait.add(db,res,fresh,data,contact,club,rule=True,priority=priority)
            db.commit()
            return redirect(f"/r/w/{waiting.token}?neu=1")
        except ValueError as exc:
            db.rollback()
            return _rule_booking_page(request,db,res,data,error=public_message(exc),status=409)
    if (data.get("action") != "book" or data.get("revision") != q["revision"] or data.get("form_revision") != form_revision
            or data.get("accept_price") != "1" or q.get("deferred_extras") and data.get("accept_deferred")!="1"
            or q.get("periodic_proof") and data.get("accept_periodic")!="1"):
        return _rule_booking_page(request, db, res, data, quote=q,
                                  error="Bitte den aktuellen Preis und die Buchungsbedingungen prüfen und bestätigen.", status=409)
    if club is not None:
        contact = res_clubs.contact(club)|{"title":" ".join(str(data.get("title","")).split())[:255]}
        errors=[] if contact["title"] else ["Bitte den Anlass angeben."]
    else:
        contact, errors = rs.contact_from(data)
    if w and w.email.casefold()!=contact["email"].casefold():
        errors.append("Die bestätigte E-Mail-Adresse des Wartelistenangebots muss unverändert bleiben.")
    contact["persons"] = q["persons"]
    items = rs.fields(res)
    files = {k: [f for f in data.getlist(k) if getattr(f, "filename", "")] for k in data.keys() if k.startswith("q_")}
    answers, field_errors, uploads = fm.validate(items, data, files)
    from . import resource_tariff_proof as proof
    proof_files = [f for f in data.getlist("proof") if getattr(f, "filename", "")]
    proof_data = []
    try:
        proof_data = await proof.read_uploads(proof_files, mandatory=q["tariff"].needs_proof)
    except ValueError as exc:
        errors.append(public_message(exc))
    if (res.terms_text or res.terms_file or any(r["accept"] for r in rs.legal_refs(db, res))) and data.get("terms") != "1":
        errors.append("Bitte die Nutzungsbedingungen bestätigen.")
    if errors or field_errors:
        return _rule_booking_page(request, db, res, data, quote=q, error=" ".join(errors) or "Bitte die markierten Angaben prüfen.",
                                  field_errors=field_errors, status=422)
    # Check the final request in the same writer transaction as the record.
    slug = res.slug
    _lock_public_booking_write(db)
    db.expire_all()
    res = _public_res(db, slug)
    current_club=res_clubs.current(request,db)
    if (club.id if club else None)!=(current_club.id if current_club else None):
        return _rule_booking_page(request,db,res,data,error=PRICE_REVIEW_MESSAGE,status=409)
    club=current_club
    if club and any(contact.get(k)!=v for k,v in res_clubs.contact(club).items()):
        return _rule_booking_page(request,db,res,data,error="Vereinskontaktdaten wurden geändert. Bitte erneut prüfen.",status=409)
    if not _rules_available(res) or _cart(request, db):
        return _rule_booking_page(request, db, res, data, error=PRICE_REVIEW_MESSAGE, status=409)
    try:
        application_at = utcnow()
        fresh,locked_wait = _rule_wait_quote(db,res,data,club,request_at=application_at)
        if (w.id if w else None)!=(locked_wait.id if locked_wait else None) or locked_wait and locked_wait.email.casefold()!=contact["email"].casefold():
            raise ResourceInputError("Das Wartelistenangebot wurde verändert oder ist abgelaufen.")
    except ValueError as exc:
        return _rule_booking_page(request, db, res, data, error=public_message(exc), status=409)
    if fresh["revision"] != q["revision"] or price_rules.public_form_revision(db, res) != form_revision:
        return _rule_booking_page(request, db, res, data, quote=fresh,
                                  error="Der Preisstand wurde geändert. Bitte erneut prüfen.", status=409)
    if not notify.mail_configured(get_settings(db)):
        return _rule_booking_page(request, db, res, data, quote=fresh,
                                  error="Die E-Mail-Bestätigung ist derzeit nicht verfügbar. Bitte später erneut versuchen.", status=409)
    b = rs.create(db, res, fresh, contact, answers,club=club)
    b.created_at = application_at
    b.pricing_basis = "rules"
    price_rules.remember_booking_inputs(b, fresh)
    for checked in price_rules.public_rule_checks(b, fresh, form_revision):
        price_rules.remember_request_check(db, b, checked, None)
    stored = {}
    if uploads:
        from .workflow import _store
        stored = await _store(settings.data_dir / "resources" / "bookings" / str(b.id), uploads)
        b.answers_json = json.dumps({**answers, **stored}, ensure_ascii=False)
    try:
        proof.save_uploads(b, proof_data)
    except (ValueError, OSError):
        proof.discard(b.id, [entry for entries in stored.values() for entry in entries])
        db.rollback()
        return _rule_booking_page(request, db, res, data, quote=fresh,
                                  error="Der Tarifnachweis konnte nicht sicher gespeichert werden.", status=409)
    if locked_wait:
        if res_wait.is_priority(locked_wait):
            from . import resource_priority
            resource_priority.remember_booking(b,locked_wait)
        res_wait.booked(db,locked_wait,b)
        if rs.confirm_email(db,b)!="requested":
            proof.discard(b.id,[entry for entries in stored.values() for entry in entries]+rs.answers_of(b).get("proof",[]))
            db.rollback()
            return _rule_booking_page(request,db,res,data,error="Wartelistenangebot nicht mehr verfügbar.",status=409)
    elif not rs.send_confirm_mail(db, b):
        proof.discard(b.id, [entry for entries in stored.values() for entry in entries] + rs.answers_of(b).get("proof", []))
        db.rollback()
        return _rule_booking_page(request, db, res, data, error="Die Bestätigung konnte nicht vorbereitet werden.", status=409)
    db.commit()
    request.session.setdefault("res_tokens", []).append(b.token)
    return redirect(f"/r/b/{b.token}?neu=1")


@app.post("/r/{slug}/book", dependencies=[Depends(check_csrf)])
async def resource_book(request: Request, slug: str, db: Session = Depends(get_db)):
    res = _public_res(db, slug)
    rate_limit(request, "res-book", limit=20, window=600)
    if res.price_rule_mode == "rules":
        return await _book_rule_request(request, db, res, await request.form())
    if res.online_price_review:
        return _public_price_review_page(request, db, res)
    data = await request.form()
    if data.get("website"):           # Honigtopf
        raise HTTPException(400)
    club = res_clubs.current(request, db)
    wait = _wait_of(db, str(data.get("wait_token", "")), res)
    if club is not None:
        contact = {**res_clubs.contact(club), "title": " ".join(str(data.get("title", "")).split())[:255]}
        persons = str(data.get("persons", "") or "0")
        contact["persons"] = int(persons) if persons.isdigit() else 0
        errors = [] if contact["title"] else ["Bitte den Anlass angeben."]
    else:
        contact, errors = rs.contact_from(data)
    conditions = _public_conditions(db, res, club, wait)
    q = rs.quote(db, res, data, club=club, wait_token=wait.token if wait else "")
    errors += q["errors"]
    if data.get("action") == "wait":
        return _join_waitlist(request, db, res, q, data, contact, errors, club, conditions)
    items = rs.fields(res)
    files = {k: [f for f in data.getlist(k) if getattr(f, "filename", "")] for k in data.keys() if k.startswith("q_")}
    answers, field_errors, uploads = fm.validate(items, data, files)
    tariff = q["tariff"]
    proof = [f for f in data.getlist("proof") if getattr(f, "filename", "")]
    if tariff and tariff.needs_proof and not proof and club is None:
        errors.append(f"Für den Tarif „{tariff.name}“ bitte einen Nachweis hochladen.")
    if (res.terms_text or res.terms_file or any(r["accept"] for r in rs.legal_refs(db, res))) and data.get("terms") != "1":
        errors.append("Bitte die Nutzungsbedingungen bestätigen.")
    if errors or field_errors:
        for e in errors:
            flash(request, e, "error")
        if field_errors:
            flash(request, "Bitte die markierten Angaben prüfen.", "error")
        ctx = booking_ctx(db, res, request, club)
        ctx.update(values=fm_values(items, data), errors=field_errors, draft=data, wait=wait)
        return render(request, "res_public.html", session_user(request, db), **ctx, **page_ctx(db, res, request), staff=False)
    paused = _recheck_public_booking_under_lock(request, db, res, data, q, conditions)
    if paused is not None:
        return paused
    more = data.get("action") == "add"
    rows = _cart(request, db)
    blocked = _cart_price_states(db, rows) if not more else {}
    if blocked:
        return _render_cart(request, db, rows, blocked, status=409)
    group = rows[0].group_ref if rows else ("S" + secrets.token_hex(5).upper() if more else "")
    b = rs.create(db, res, q, contact, answers, group_ref=group, club=club)
    if more:
        b.cart_price_review_revision = res.online_price_review_revision
    target = settings.data_dir / "resources" / "bookings" / str(b.id)
    stored = {}
    if uploads or proof:
        from .workflow import _store
        stored = await _store(target, uploads) if uploads else {}
        if proof:
            stored.update(await _store(target, {"proof": proof[:3]}))
    if stored:
        b.answers_json = json.dumps({**answers, **stored}, ensure_ascii=False)
    if wait is not None:
        res_wait.booked(db, wait, b)
    if more:
        request.session[CART] = {"group": group, "contact": {k: contact.get(k, "") for k in
                                                             ("name", "email", "phone", "street", "zip", "city", "title",
                                                              "organizer")} | {"persons": str(contact.get("persons") or "")}}
        db.commit()
        flash(request, f"{res.name} ist vorgemerkt. Wählen Sie jetzt die nächste Ressource – Ihre Angaben werden übernommen.")
        return redirect("/r?merkliste=1")
    request.session.pop(CART, None)
    _send_or_confirm(db, b, club, wait)
    db.commit()
    request.session.setdefault("res_tokens", []).append(b.token)
    return redirect(f"/r/b/{b.token}?neu=1")


def _send_or_confirm(db, b: ResourceBooking, club, wait) -> None:
    """Vereine (über den Anmeldelink bestätigt) und Angebote aus der Warteliste (Adresse schon bestätigt) brauchen
    keine Bestätigungsmail; alle anderen bekommen eine – bei einer Sammelbuchung eine für alle Teile."""
    pending = [row for row in rs.group_members(db, b) if row.status == "unconfirmed"]
    for row in pending:
        row.cart_price_review_revision = None  # now dispatched, not an unsent cart hold
    if club is not None or (wait is not None and wait.email == b.email):
        rs.confirm_email(db, b)
    elif pending:
        rs._mail_many(db, pending, "res_confirm_email")


def _join_waitlist(request, db, res, q, data, contact, errors, club, conditions):
    blocking = [e for e in errors if not e.startswith(("Belegt", "Vorgemerkt"))]
    if not res.waitlist or not q["start"] or not q["busy"] or blocking:
        for e in blocking or ["Für diesen Zeitraum ist keine Warteliste möglich."]:
            flash(request, e, "error")
        ctx = booking_ctx(db, res, request, club)
        ctx.update(draft=data)
        return render(request, "res_public.html", session_user(request, db), **ctx, **page_ctx(db, res, request), staff=False)
    paused = _recheck_public_booking_under_lock(request, db, res, data, q, conditions)
    if paused is not None:
        return paused
    w = res_wait.add(db, res, q, data, contact, club)
    db.commit()
    return redirect(f"/r/w/{w.token}?neu=1")


# --- Merkliste (mehrere Ressourcen in einer Buchung) ------------------------------------------

def _cart_price_states(db, rows) -> dict[int, str]:
    if not rows:
        return {}
    current = {row.id: row for row in db.execute(select(Resource.id, Resource.online_price_review,
               Resource.online_price_review_revision).where(Resource.id.in_({b.resource_id for b in rows})))}
    blocked = {}
    for b in rows:
        config = current[b.resource_id]
        if config.online_price_review:
            blocked[b.id] = "paused"
        # Older unsent carts are treated as revision zero when presented by
        # their cart session. Their already issued DOI links remain valid.
        elif (b.cart_price_review_revision or 0) != config.online_price_review_revision:
            blocked[b.id] = "reprice"
    return blocked


def _render_cart(request, db, rows, blocked, *, status=200):
    response = render(request, "res_cart.html", session_user(request, db), rows=rows, when=rs.when_text, money=pay.money,
                      lines=rs.lines_of, units=lambda b: rs.unit_label(b.resource, rs.unit_ids(b)),
                      club=res_clubs.current(request, db), total=sum(b.total_cents for b in rows), blocked_items=blocked)
    response.status_code = status
    return response


@app.get("/r/merkliste")
def cart_page(request: Request, db: Session = Depends(get_db)):
    _module_on()
    rows = _cart(request, db)
    return _render_cart(request, db, rows, _cart_price_states(db, rows))


@app.post("/r/merkliste", dependencies=[Depends(check_csrf)])
async def cart_action(request: Request, db: Session = Depends(get_db)):
    _module_on()
    data = await request.form()
    action, token = str(data.get("action", "")), str(data.get("token", ""))
    if action == "send":
        _lock_public_booking_write(db)
    rows = _cart(request, db)
    if action == "remove":
        for b in rows:
            if secrets.compare_digest(b.token, token):
                b.status = "cancelled"
                b.cancelled_at = utcnow()
                rs._note(b, "Aus der Merkliste entfernt.")
                rs.release(db, b)
        db.commit()
        if len(rows) <= 1:
            request.session.pop(CART, None)
        return redirect("/r/merkliste")
    if action == "send" and rows:
        blocked = _cart_price_states(db, rows)
        if blocked:
            return _render_cart(request, db, rows, blocked, status=409)
        request.session.pop(CART, None)
        _send_or_confirm(db, rows[0], res_clubs.current(request, db), None)
        db.commit()
        return redirect(f"/r/b/{rows[0].token}?neu=1")
    if action == "discard":
        for b in rows:
            b.status, b.cancelled_at = "cancelled", utcnow()
            rs._note(b, "Merkliste verworfen.")
            rs.release(db, b)
        request.session.pop(CART, None)
        db.commit()
        flash(request, "Merkliste verworfen.")
        return redirect("/r")
    return redirect("/r/merkliste")


# --- Warteliste --------------------------------------------------------------------------------

def _wait(db, token: str) -> ResourceWait:
    _module_on()
    w = db.scalar(select(ResourceWait).where(ResourceWait.token == token)) if token else None
    if w is None:
        raise HTTPException(404, "Diesen Eintrag auf der Warteliste gibt es nicht (mehr).")
    return w


@app.get("/r/w/{token}")
def wait_page(request: Request, token: str, db: Session = Depends(get_db)):
    w = _wait(db, token)
    res = w.resource
    offer = w.status == "offered" and w.offer_until and w.offer_until > utcnow() and res.active and res.public
    club = res_clubs.current(request,db)
    if res_wait.is_rule(w):
        offer=bool(offer and res_wait.rule_available(db,res,priority=res_wait.is_priority(w)) and res_wait.rule_owner_matches(w,club))
    if offer:
        ctx = booking_ctx(db, res, request, club)
        draft = res_wait.data_of(w)
        draft.update(name=w.name, email=w.email)
        if res_wait.is_rule(w):draft["wait_token"]=w.token
        ctx.update(draft=draft, wait=w)
        page=render(request, "res_public.html", session_user(request, db), **ctx, **page_ctx(db, res, request), staff=False)
        page.headers["Cache-Control"]="no-store";page.headers["Referrer-Policy"]="no-referrer"
        return page
    page=render(request, "res_wait.html", session_user(request, db), w=w, res=res, when=res_wait.when(w),
                  statuses=res_wait.STATUSES, position=res_wait.position(db, w) if w.status == "waiting" else 0,
                  fresh=request.query_params.get("neu") == "1",rule_wait=res_wait.is_rule(w),priority=res_wait.is_priority(w))
    page.headers["Cache-Control"]="no-store";page.headers["Referrer-Policy"]="no-referrer"
    return page


@app.get("/r/w/{token}/confirm/{code}")
def wait_confirm(request: Request, token: str, code: str, db: Session = Depends(get_db)):
    _lock_public_booking_write(db);db.expire_all()
    w = _wait(db, token)
    if not secrets.compare_digest(w.confirm_code or "", code):
        raise HTTPException(404, "Dieser Bestätigungslink ist nicht gültig.")
    res_wait.confirm(db, w)
    db.commit()
    if w.status=="priority":
        message="Danke – Ihre Vorrangprüfung wurde vorgemerkt. Es ist noch keine Buchung."
    elif w.status=="waiting":
        message="Danke – Sie stehen auf der Warteliste."
    elif w.status=="offered":
        message=("Danke – der Zeitraum ist frei. Bitte den aktuellen Preis prüfen und eine Buchungsanfrage stellen."
                 if res_wait.is_rule(w) else PRICE_REVIEW_MESSAGE if w.resource.online_price_review else "Danke – der Zeitraum ist gerade frei geworden, Sie können jetzt buchen.")
    elif w.status=="booked":
        message="Ihr Wartelisteneintrag wurde bereits übernommen."
    else:
        message="Dieser Wartelisteneintrag ist nicht mehr aktiv."
    flash(request,message)
    return redirect(f"/r/w/{token}")


@app.post("/r/w/{token}/cancel", dependencies=[Depends(check_csrf)])
def wait_cancel(request: Request, token: str, db: Session = Depends(get_db)):
    _lock_public_booking_write(db);db.expire_all()
    w = _wait(db, token)
    if w.status in ("unconfirmed", "waiting", "offered", "priority"):
        offered = w.status == "offered"
        w.status = "cancelled"
        if offered:
            res_wait.offer_next(db, w.resource, w.starts_at, w.ends_at)
        db.commit()
        flash(request, "Sie stehen nicht mehr auf der Warteliste.")
    return redirect(f"/r/w/{token}")


# --- Vereinszugang -----------------------------------------------------------------------------

@app.get("/r/login")
def club_login_page(request: Request, db: Session = Depends(get_db)):
    _module_on()
    return render(request, "res_club_login.html", session_user(request, db), club=res_clubs.current(request, db),
                  signup=get_settings(db).get("res_club_signup") == "1", sent=request.query_params.get("gesendet") == "1")


@app.post("/r/login/send", dependencies=[Depends(check_csrf)])
async def club_login_submit(request: Request, db: Session = Depends(get_db)):
    _module_on()
    rate_limit(request, "res-club-login", limit=5, window=600)
    data = await request.form()
    email = str(data.get("email", "")).strip().lower()[:255]
    rate_limit(request, "res-club-login-mail", limit=3, window=3600, key=email)
    res_clubs.send_login(db, email)
    db.commit()
    return redirect("/r/login?gesendet=1")


@app.get("/r/login/{token}")
def club_login_confirm(request: Request, token: str, db: Session = Depends(get_db)):
    """Nur Anzeige: Mail-Scanner rufen Links automatisch auf und würden den Einmal-Link sonst verbrauchen.
    Angemeldet wird erst mit dem Knopf (POST)."""
    _module_on()
    return render(request, "res_club_login.html", session_user(request, db), club=None, confirm_token=token,
                  signup=False, sent=False)


@app.post("/r/login/{token}", dependencies=[Depends(check_csrf)])
def club_login_link(request: Request, token: str, db: Session = Depends(get_db)):
    _module_on()
    rate_limit(request, "res-club-token", limit=20, window=600)
    club = res_clubs.consume(db, token)
    if club is None:
        db.rollback()
        flash(request, "Dieser Anmeldelink ist abgelaufen oder wurde schon benutzt. Bitte fordern Sie einen neuen an.", "error")
        return redirect("/r/login")
    db.commit()
    response = redirect("/r/mein")
    res_clubs.set_cookie(response, club)
    return response


@app.post("/r/logout", dependencies=[Depends(check_csrf)])
def club_logout(request: Request):
    response = redirect("/r")
    res_clubs.clear_cookie(response)
    return response


@app.get("/r/mein")
def club_home(request: Request, db: Session = Depends(get_db)):
    _module_on()
    club = res_clubs.current(request, db)
    if club is None:
        return redirect("/r/login")
    resources = db.scalars(select(Resource).where(Resource.active.is_(True), Resource.public.is_(True))
                           .order_by(Resource.position, Resource.name)).all()
    from . import resource_periodic_assessments as assess,resource_club_actual as actual_batch
    from .db import Payment
    monthly_statements=list(db.scalars(select(Payment).where(Payment.kind=="resource_club",Payment.subject_id==club.id).order_by(Payment.created_at.desc())))
    return render(request, "res_club_home.html", session_user(request, db), club=club, resources=resources,
                  upcoming=res_clubs.bookings(db, club), past=res_clubs.bookings(db, club, upcoming=False),
                  statuses=rs.STATUSES, when=rs.when_text, money=pay.money, billing=res_clubs.BILLING,
                  periodic_statements=assess.for_club(db,club),actual_statements=actual_batch.for_club(db,club),
                  monthly_statements=monthly_statements,pay_statuses=pay.STATUSES,
                  units=lambda b: rs.unit_label(b.resource, rs.unit_ids(b)))


@app.post("/r/mein", dependencies=[Depends(check_csrf)])
async def club_profile(request: Request, db: Session = Depends(get_db)):
    _module_on()
    club = res_clubs.current(request, db)
    if club is None:
        return redirect("/r/login")
    data = dict(await request.form())
    data["email"] = club.email   # die Adresse ändert nur die Verwaltung (sie ist der Zugang)
    data["club_name"] = club.name
    values, errors = res_clubs.clean(data, club)
    for e in errors:
        flash(request, e, "error")
    if not errors:
        for k in ("contact_name", "phone", "street", "zip", "city"):
            setattr(club, k, values[k])
        db.commit()
        flash(request, "Angaben gespeichert.")
    return redirect("/r/mein#angaben")


@app.get("/r/verein")
def club_signup_page(request: Request, db: Session = Depends(get_db)):
    _module_on()
    if get_settings(db).get("res_club_signup") != "1":
        raise HTTPException(404)
    return render(request, "res_club_signup.html", session_user(request, db), draft={})


@app.post("/r/verein", dependencies=[Depends(check_csrf)])
async def club_signup(request: Request, db: Session = Depends(get_db)):
    _module_on()
    cfg = get_settings(db)
    if cfg.get("res_club_signup") != "1":
        raise HTTPException(404)
    rate_limit(request, "res-club-signup", limit=5, window=3600)
    data = await request.form()
    if data.get("website"):
        raise HTTPException(400)
    values, errors = res_clubs.clean(data)
    if data.get("privacy") != "1":
        errors.append("Bitte der Verarbeitung Ihrer Angaben zustimmen.")
    if errors:
        for e in errors:
            flash(request, e, "error")
        return render(request, "res_club_signup.html", session_user(request, db), draft=data)
    if res_clubs.by_email(db, values["email"]) is None:
        db.add(ResourceClub(**values, pending=True, note=str(data.get("note", "")).strip()[:2000]))
        if cfg.get("res_club_mailbox"):
            notify.enqueue(db, cfg["res_club_mailbox"], f"Neue Registrierung: {values['name']}",
                           f"{values['name']} ({values['contact_name']}, {values['email']}) möchte als Verein bzw. "
                           f"Dauernutzer buchen.\n\nFreigeben: {settings.portal_base_url}/resources/clubs", "res_staff")
        db.commit()
    flash(request, "Danke! Die Verwaltung prüft Ihre Angaben. Nach der Freigabe bekommen Sie einen Anmeldelink per E-Mail.")
    return redirect("/r")


def _individual_intake_page(request,db,res,data=None,*,error="",field_errors=None,status=200):
    ctx=booking_ctx(db,res,request,res_clubs.current(request,db))
    configured=ind.configured_rules(db,res) if ind.available(res) else []
    rooms=price_rules.native_request_rooms(db,res)
    allowed_modes=set()
    for row in configured:
        policy=price_rules.policies.load(row.policy_json)
        allowed_modes.add(policy["mode"] if policy["kind"]=="duration" else "day")
    ctx.update(rule_modes=[m for m in rs.modes(res) if m in allowed_modes],rule_rooms={key:label for key,label in rooms.items() if any(r.room_key==key for r in configured)},
               rule_usages=sorted({r.usage for r in configured}),
               rule_tariff_ids={r.tariff_id for r in configured},rule_extra_ids=price_rules.overridable_extra_ids(configured),
               individual_request=True,draft=data or {},rule_error=error,errors=field_errors or {})
    if data is not None:
        ctx["values"]=fm_values(rs.fields(res),data)
    page=render(request,"res_individual_intake.html",session_user(request,db),staff=False,**ctx,**page_ctx(db,res,request))
    page.status_code=status
    page.headers["Cache-Control"]="no-store"
    page.headers["Referrer-Policy"]="no-referrer"
    return page


@app.get("/r/{slug}/einzelfallanfrage")
def individual_intake(request: Request,slug: str,db: Session=Depends(get_db)):
    res=_public_res(db,slug)
    if not ind.available(res): raise HTTPException(404)
    return _individual_intake_page(request,db,res)


@app.post("/r/{slug}/einzelfallanfrage",dependencies=[Depends(check_csrf)])
async def individual_intake_save(request: Request,slug: str,db: Session=Depends(get_db)):
    rate_limit(request,"res-individual-intake",limit=10,window=600)
    res=_public_res(db,slug)
    data=await request.form()
    keys=("am","room_key","tariff_id","usage","persons","request_offer","terms","name","email","title","price_choice","mode","time_from","time_to","block_ids")
    if data.get("website") or any(len(data.getlist(k))>1 for k in keys):
        raise HTTPException(422,"Ungültige Eingaben.")
    if not ind.available(res) or res_clubs.current(request,db) or _cart(request,db):
        return _individual_intake_page(request,db,res,data,error=PRICE_REVIEW_MESSAGE,status=409)
    try:
        intent,candidate=ind.build_intent(db,res,data)
    except ValueError as exc:
        return _individual_intake_page(request,db,res,data,error=public_message(exc),status=422)
    contact,errors=rs.contact_from(data)
    if data.get("request_offer")!="1":
        errors.append("Bitte bestätigen Sie, dass Sie ein unverbindliches Preisangebot anfragen.")
    items=rs.fields(res)
    files={k:[f for f in data.getlist(k) if getattr(f,"filename","")] for k in data.keys() if k.startswith("q_")}
    answers,field_errors,uploads=fm.validate(items,data,files)
    from . import resource_tariff_proof as proof
    proof_data=[]
    try:
        proof_data=await proof.read_uploads([f for f in data.getlist("proof") if getattr(f,"filename","")],
                                            mandatory=candidate["tariff"].needs_proof)
    except ValueError as exc:
        errors.append(public_message(exc))
    if (res.terms_text or res.terms_file or any(r["accept"] for r in rs.legal_refs(db,res))) and data.get("terms")!="1":
        errors.append("Bitte die Nutzungsbedingungen zur Kenntnis nehmen.")
    if errors or field_errors:
        return _individual_intake_page(request,db,res,data,error=" ".join(errors) or "Bitte die markierten Angaben prüfen.",
                                       field_errors=field_errors,status=422)
    _lock_public_booking_write(db)
    db.expire_all()
    res=_public_res(db,slug)
    if not ind.available(res) or res_clubs.current(request,db) or _cart(request,db):
        return _individual_intake_page(request,db,res,data,error=PRICE_REVIEW_MESSAGE,status=409)
    try:
        current,_=ind.build_intent(db,res,data)
        if current["digest"]!=intent["digest"]:
            raise ResourceInputError("Der Prüfstand wurde geändert. Bitte erneut prüfen.")
    except ValueError as exc:
        return _individual_intake_page(request,db,res,data,error=public_message(exc),status=409)
    tokens=(request.session.get("res_individual_tokens") or [])[-12:]
    if tokens:
        prior=db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id==res.id,
                    ResourceBooking.email==contact["email"],ResourceBooking.token.in_(tokens),
                    ResourceBooking.status.in_((rs.INDIVIDUAL_UNVERIFIED,rs.INDIVIDUAL_INQUIRY,rs.INDIVIDUAL_OFFERED)))).all()
        for b in prior:
            try: same=ind.base_intent_digest(json.loads(b.individual_intent_json))==intent["digest"]
            except (ValueError,TypeError,AttributeError): same=False
            if same:
                if proof.matches_uploads(b,proof_data):
                    return redirect(f"/r/i/{b.token}")
                return _individual_intake_page(request,db,res,data,error="Eine Anfrage mit anderen Nachweisen liegt bereits vor. Bitte wenden Sie sich zur Änderung an die Verwaltung.",status=409)
    if not notify.mail_configured(get_settings(db)):
        return _individual_intake_page(request,db,res,data,error="Die E-Mail-Bestätigung ist derzeit nicht verfügbar.",status=409)
    b=ind.create_inquiry(db,res,data,contact,answers)
    if not ind.send_verification(db,b):
        db.rollback()
        return _individual_intake_page(request,db,res,data,error="Die Bestätigungsmail konnte nicht vorbereitet werden. Bitte später erneut versuchen.",status=409)
    stored={}
    if uploads:
        from .workflow import _store
        stored=await _store(settings.data_dir/"resources"/"bookings"/str(b.id),uploads)
        b.answers_json=json.dumps(answers|stored,ensure_ascii=False)
    try:
        proof.save_uploads(b,proof_data)
        ind.seal_tariff_evidence(b)
    except (ValueError,OSError):
        proof.discard(b.id,[entry for entries in stored.values() for entry in entries]+rs.answers_of(b).get("proof",[]))
        db.rollback()
        return _individual_intake_page(request,db,res,data,error="Der Tarifnachweis konnte nicht sicher gespeichert werden.",status=409)
    db.commit()
    request.session["res_individual_tokens"]=(tokens+[b.token])[-12:]
    return redirect(f"/r/i/{b.token}")


def _individual_by_token(db,token):
    _module_on()
    b=db.scalar(select(ResourceBooking).where(ResourceBooking.token==token))
    if (b is None or b.internal or b.pricing_basis not in ("individual","rules")
            or b.pricing_basis=="rules" and not b.individual_verified_at
            or b.individual_intent_json in ("","{}")):
        raise HTTPException(404,"Die Preisanfrage wurde nicht gefunden.")
    return b


def _individual_status_page(request,db,b,*,error="",status=200):
    offer=None;expires=""
    if b.status==rs.INDIVIDUAL_OFFERED:
        try:
            current,_=ind.verify_offer(db,b)
            expires=to_local(datetime.fromisoformat(current["expires_at"])).strftime("%d.%m.%Y %H:%M")
            visible=dict(current["draft"]["snapshot"])
            if visible.get("deposit_proof"):
                deposit=visible["deposit_proof"]
                visible["deposit_proof"]={k:v for k,v in deposit.items() if k not in ("decision","pending")}
                if deposit.get("decision"):
                    visible["deposit_proof"]["ordered"]=deposit["decision"]["state"]=="ordered"
            if visible.get("cancellation"):visible["cancellation"]={"policy":visible["cancellation"]["policy"]}
            offer={"digest":current["digest"],"draft":{"snapshot":visible}}
        except ValueError as exc:
            error=error or public_message(exc)
    page=render(request,"res_individual_status.html",session_user(request,db),b=b,res=b.resource,
                offer=offer,expires_local=expires,error=error,money=pay.money,
                cancel_rules=rs.cancel_rules_text(b.resource),legal=rs.legal_refs(db,b.resource))
    page.status_code=status
    page.headers["Cache-Control"]="no-store"
    page.headers["Referrer-Policy"]="no-referrer"
    return page


@app.get("/r/i/{token}")
def individual_status(request: Request,token: str,db: Session=Depends(get_db)):
    rate_limit(request,"res-individual-status",limit=90,window=60)
    b=_individual_by_token(db,token)
    if b.pricing_basis=="rules":
        return redirect(f"/r/b/{b.token}")
    return _individual_status_page(request,db,b)


@app.get("/r/i/{token}/confirm/{code}")
def individual_confirm(request: Request,token: str,code: str,db: Session=Depends(get_db)):
    rate_limit(request,"res-individual-confirm",limit=30,window=600)
    _module_on()
    _lock_public_booking_write(db)
    b=ind.verification_booking(db,token,code)
    if b is None or not ind.verify_email(b,code):
        raise HTTPException(404,"Der Bestätigungslink ist ungültig.")
    db.commit()
    tokens=(request.session.get("res_individual_tokens") or [])[-11:]
    request.session["res_individual_tokens"]=list(dict.fromkeys(tokens+[b.token]))
    return redirect(f"/r/i/{b.token}")


@app.post("/r/i/{token}/annehmen",dependencies=[Depends(check_csrf)])
async def individual_accept(request: Request,token: str,db: Session=Depends(get_db)):
    rate_limit(request,"res-individual-accept",limit=20,window=600)
    data=await request.form()
    if (not {"csrf","offer_revision","accept_price"}<=set(data)<={"csrf","offer_revision","accept_price","accept_deferred"} or any(len(data.getlist(k))!=1 for k in data)
            or data.get("accept_price")!="1"):
        raise HTTPException(422,"Bitte das Preisangebot ausdrücklich bestätigen.")
    _lock_public_booking_write(db)
    b=_individual_by_token(db,token)
    if b.pricing_basis=="rules":
        return redirect(f"/r/b/{b.token}")
    try:
        ind.accept_offer(db,b,str(data["offer_revision"]),accept_deferred=data.get("accept_deferred")=="1")
    except ValueError as exc:
        return _individual_status_page(request,db,b,error=public_message(exc),status=409)
    rs._staff_mail(db,b,"Neue Anfrage – individuelles Preisangebot angenommen")
    rs._mail(db,b,"res_received")
    rs.sync_dms(db,b)
    db.commit()
    request.session.setdefault("res_tokens",[]).append(b.token)
    return redirect(f"/r/b/{b.token}?neu=1")


@app.post("/r/i/{token}/zurueckziehen",dependencies=[Depends(check_csrf)])
def individual_withdraw(request: Request,token: str,db: Session=Depends(get_db)):
    _lock_public_booking_write(db)
    b=_individual_by_token(db,token)
    if b.status not in (rs.INDIVIDUAL_INQUIRY,rs.INDIVIDUAL_OFFERED):
        raise HTTPException(409,"Diese Preisanfrage ist nicht mehr offen.")
    b.status=rs.INDIVIDUAL_WITHDRAWN
    db.commit()
    return redirect(f"/r/i/{b.token}")


# Erst nach den festen Pfaden (/r/login, /r/mein …) registrieren, sonst fängt {slug} sie ab.
@app.get("/r/{slug}")
def resource_public(request: Request, slug: str, db: Session = Depends(get_db)):
    res = _public_res(db, slug)
    club = res_clubs.current(request, db)
    ctx = booking_ctx(db, res, request, club)
    contact = (request.session.get(CART) or {}).get("contact") or {}
    if contact and ctx["cart"]:
        ctx["draft"] = rs.FormData(contact)
    return render(request, "res_public.html", session_user(request, db), **ctx, **page_ctx(db, res, request), staff=False)


# --- Buchung verwalten (buchende Person) ----------------------------------------------------

def _by_token(db, token: str) -> ResourceBooking:
    _module_on()
    b = db.scalar(select(ResourceBooking).where(ResourceBooking.token == token)) if token else None
    if b is None or b.status in rs.NO_SETTLEMENT_STATES or b.pricing_basis=="individual" or b.cart_price_review_revision is not None:
        raise HTTPException(404, "Diese Buchung gibt es nicht (mehr).")
    return b


@app.get("/r/b/{token}")
def booking_manage(request: Request, token: str, db: Session = Depends(get_db)):
    b = _by_token(db, token)
    res = b.resource
    group = [m for m in rs.group_members(db, b) if m.id != b.id] if b.group_ref else []
    from . import resource_actual_costs
    names={row["extra_id"]:row["name"] for row in rs.deferred_extras_of(b)}
    actual_records=[{"name":names.get(row["extra_id"],"Istkosten"),"amount_cents":row["amount_cents"],
                     "payment":None if row["assessment"].get("collection")=="monthly" else row["payment"],
                     "monthly":row["assessment"].get("collection")=="monthly","monthly_billed":bool(row.get("monthly_billed"))}
                    for row in resource_actual_costs.rows_for_view(db,b)]
    from . import resource_cancellation
    cancellation=resource_cancellation.decision_of(b)
    cancel_payment=resource_cancellation.payment_for(db,b) if cancellation else None
    refund_records=[{k:row[k] for k in ("amount_cents","remaining","state")} for row in resource_cancellation.refunds_for_view(db,b)] if cancellation else []
    rule_cancel=b.pricing_basis in ("rules","native_rules")
    cancel_draft=None;cancel_revision="";cancel_error=""
    if rule_cancel and b.status in rs.ACTIVE:
        try:
            cancel_draft,cancel_revision=resource_cancellation.preview(db,b,public=True)
        except ValueError as exc:
            cancel_error=public_message(exc)
    from . import resource_payment_terms
    terms_rows,terms_condition=resource_payment_terms.rows_for_view(db,b)
    terms_error=resource_payment_terms.view_error(db,b,terms_rows)
    return render(request, "res_manage.html", session_user(request, db), b=b, res=res, statuses=rs.STATUSES,
                  terms_rows=terms_rows,terms_condition=terms_condition,terms_error=terms_error,
                  when=rs.when_text(b), units=rs.unit_label(res, rs.unit_ids(b)), lines=rs.lines_of(b), money=pay.money,
                  deferred_extras=rs.open_actual_extras(b),actual_records=actual_records,
                  person_evidence=rs._json(b.person_evidence_json,{}),event_evidence=rs._json(b.event_price_evidence_json,{}),
                  can_cancel=bool(cancel_draft) if rule_cancel else rs.can_self_cancel(b),
                  fee=cancel_draft["fee_cents"] if cancel_draft else 0 if rule_cancel else rs.cancel_fee(b),rules=rs.cancel_rules_for_booking(b),
                  rule_cancel=rule_cancel,cancel_draft=cancel_draft,cancel_revision=cancel_revision,cancel_error=cancel_error,
                  cancellation=cancellation,cancel_payment=cancel_payment,correction_count=len(resource_cancellation.corrections_of(b)) if cancellation else 0,
                  refund_records=refund_records,
                  fresh=request.query_params.get("neu") == "1", pay_statuses=pay.STATUSES, group=group,
                  when_of=rs.when_text, ics_ok=b.status == "confirmed",
                  onsite=caretakers.contact_text(res) if b.status == "confirmed" else "")


@app.get("/r/b/{token}/termin.ics")
def booking_ics(token: str, db: Session = Depends(get_db)):
    """Die eigene Buchung als Kalendereintrag."""
    b = _by_token(db, token)
    if b.status != "confirmed":
        raise HTTPException(404)
    res = b.resource
    ev = {"id": f"b{b.id}", "title": f"{res.name}: {b.title}", "start": b.starts_at, "end": b.ends_at,
          "allDay": rs.is_all_day(b), "tentative": False, "resource": res.name + (f", {res.location}" if res.location else ""),
          "units": rs.unit_label(res, rs.unit_ids(b)), "description": f"Buchung {b.ref}\n{rs.manage_link(b)}"}
    return Response(rs.ics([ev], res.name), media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="buchung-{b.ref}.ics"'})


@app.get("/r/b/{token}/confirm/{code}")
def booking_confirm(request: Request, token: str, code: str, db: Session = Depends(get_db)):
    b = _by_token(db, token)
    if not secrets.compare_digest(b.confirm_code or "", code):
        raise HTTPException(404, "Dieser Bestätigungslink ist nicht gültig.")
    before = b.status
    status = rs.confirm_email(db, b)
    db.commit()
    if before == "unconfirmed":
        flash(request, {"confirmed": "Danke – Ihre Buchung ist bestätigt." + (" Bitte jetzt bezahlen." if b.payment else ""),
                        "requested": "Danke – Ihre E-Mail-Adresse ist bestätigt. Die Verwaltung prüft Ihre Anfrage.",
                        "expired": "Leider ist der Zeitraum inzwischen vergeben."}.get(status, "Bestätigt."),
              "error" if status == "expired" else "ok")
    return redirect(f"/r/b/{token}")


@app.post("/r/b/{token}/cancel", dependencies=[Depends(check_csrf)])
def booking_cancel_public(request: Request, token: str, cancel_revision:str=Form(""),confirm_cancel:str=Form(""),db: Session = Depends(get_db)):
    b = _by_token(db, token)
    if not rs.can_self_cancel(b):
        raise HTTPException(403, "Eine Stornierung ist hier nicht (mehr) möglich – bitte wenden Sie sich an die Verwaltung.")
    if b.pricing_basis in ("rules","native_rules"):
        if confirm_cancel!="1" or not re.fullmatch(r"[a-f0-9]{64}",cancel_revision):
            raise HTTPException(422,"Bitte den aktuellen Absageprüfstand ausdrücklich bestätigen.")
        _lock_public_booking_write(db)
        db.expire_all()
        b=_by_token(db,token)
    written=[]
    info = rs.cancel(db, b, b.name or "buchende Person", "durch die buchende Person",revision=cancel_revision,written_paths=written)
    try:
        db.commit()
    except Exception:
        db.rollback()
        for path in written:path.unlink(missing_ok=True)
        raise
    flash(request,("Ihre Buchung ist storniert. "+info) if b.status=="cancelled" else info,"success" if b.status=="cancelled" else "error")
    return redirect(f"/r/b/{token}")


@app.get("/r/b/{token}/pdf")
def booking_pdf_public(token: str, db: Session = Depends(get_db)):
    b = _by_token(db, token)
    if b.status == "unconfirmed":
        raise HTTPException(403, "Bitte zuerst die E-Mail-Adresse bestätigen.")
    return Response(rs.confirmation_pdf(db, b), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="Buchung-{b.ref}.pdf"'})


# --- Geteilte Kalender -----------------------------------------------------------------------

def _calendar(db, token: str) -> tuple[ResourceCalendar, list[Resource]]:
    _module_on()
    token = token.removesuffix(".ics").removesuffix(".json")
    cal = db.scalar(select(ResourceCalendar).where(ResourceCalendar.token == token)) if token else None
    if cal is None:
        raise HTTPException(404, "Dieser Kalender-Link ist nicht (mehr) gültig.")
    ids = [int(x) for x in cal.resource_ids.split(",") if x.isdigit()]
    # Der Link gilt nur, solange die anlegende Person die Ressourcen in dieser Detailstufe noch sehen darf
    creator = db.get(User, cal.created_by_id) if cal.created_by_id else None
    if creator is None or not creator.active:
        raise HTTPException(404, "Dieser Kalender-Link ist nicht (mehr) gültig.")
    need = 2 if cal.level == "full" else 1
    allowed = {r.id for r, lvl in rs.visible(db, creator) if lvl >= need}
    resources = db.scalars(select(Resource).where(Resource.id.in_([i for i in ids if i in allowed] or [-1]))).all()
    cal.last_access_at = utcnow()
    cal.access_count = (cal.access_count or 0) + 1
    db.commit()
    return cal, resources


@app.get("/r/cal/{token}.ics")
def calendar_ics(token: str, db: Session = Depends(get_db)):
    cal, resources = _calendar(db, token)
    events = rs.calendar_events(db, resources, utcnow() - timedelta(days=90), utcnow() + timedelta(days=730), cal.level, cal.tentative)
    return Response(rs.ics(events, cal.name), media_type="text/calendar; charset=utf-8",
                    headers={"Content-Disposition": f'inline; filename="belegung-{cal.id}.ics"', "Cache-Control": "no-store"})


@app.get("/r/cal/{token}.json")
def calendar_json(token: str, start: str = "", end: str = "", db: Session = Depends(get_db)):
    cal, resources = _calendar(db, token)
    s, e = _range(start, end)
    return JSONResponse(rs.fc_events(rs.calendar_events(db, resources, s, e, cal.level, cal.tentative)),
                        headers={"Cache-Control": "no-store"})


@app.get("/r/cal/{token}")
def calendar_web(request: Request, token: str, db: Session = Depends(get_db)):
    cal, resources = _calendar(db, token)
    embed = request.url.path.startswith("/r-embed")
    if embed and not cal.embed:
        raise HTTPException(404, "Dieser Kalender darf nicht eingebettet werden.")
    return render(request, "res_calendar.html", None if embed else session_user(request, db), cal=cal,
                  resources=resources, embed=embed, base=links.base("resources"))


app.add_api_route("/r-embed/cal/{token}", calendar_web, methods=["GET"], include_in_schema=False)
