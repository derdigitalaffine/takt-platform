"""Startseite nach der Anmeldung: Kacheln mit allem, was für die Person gerade wichtig ist – je nach Rechten
und eingeschalteten Modulen. Reihenfolge und Sichtbarkeit lassen sich je Person anpassen."""

import json
from datetime import datetime, timedelta

from sqlalchemy import and_, func, or_, select

from . import planning
from .db import (
    Booking, BookingPage, Form, FormResponse, Invitee, LawText, Meeting, Poll, PollParticipant, ShortLink, User, Vote,
    to_local, utcnow,
)

TILES = {
    "kita_be": ("Kita-Betriebserlaubnisse", "fa-school"),
    "seminars": ("Meine Seminare", "fa-chalkboard-user"),
    "circulations": ("Umläufe & Kenntnisnahmen", "fa-bullhorn"),
    "tasks": ("Meine Aufgaben", "fa-list-check"),
    "applications": ("Antragseingang", "fa-file-signature"),
    "meetings": ("Meetings", "fa-video"),
    "polls": ("Terminumfragen", "fa-calendar-check"),
    "bookings": ("Buchungen", "fa-calendar-plus"),
    "inbox": ("Zum Ausfüllen", "fa-inbox"),
    "responses": ("Neue Antworten", "fa-clipboard-list"),
    "dms": ("Dokumentenablage", "fa-box-archive"),
    "resources": ("Räume & Ressourcen", "fa-building"),
    "krank": ("Krankmeldungen", "fa-notes-medical"),
    "favorites": ("Meine Favoriten", "fa-star"),
    "absence": ("Abwesenheiten & Vertretung", "fa-umbrella-beach"),
    "votes": ("Abstimmungen", "fa-check-to-slot"),
    "laws": ("Ortsrecht – zuletzt geändert", "fa-scale-balanced"),
    "shortlinks": ("Kurzlinks", "fa-link"),
}


def prefs(user: User) -> dict:
    try:
        data = json.loads(user.dashboard_json or "{}")
    except (ValueError, TypeError):
        data = {}
    return data if isinstance(data, dict) else {}


def _tasks(db, user, work=None):
    from . import task_overview
    from .main import enabled_modules
    work = work if work is not None else task_overview.collect(db, user, enabled_modules())
    return {"items": [dict(title=t['title'], href=t['href'], sub=t['detail'], due=t['due']) for t in work['ready'][:6]],
            "count": work['count'], "overdue": work['overdue'], "waiting": work['waiting_count'], "now": work['now'], "work": work}


def _circulations(db, user):
    from . import circulations
    items = circulations.pending_tasks(db, user)
    ready = [item for item in items if item['ready']]
    return dict(items=items[:6], count=len(ready), waiting=len(items)-len(ready),
                overdue=sum(bool(item['due'] and item['due'] < utcnow()) for item in ready))


def _applications(db, user):
    from . import applications as apps
    q = apps.inbox_query(db, user).where(FormResponse.closed_at.is_(None))
    now = utcnow()
    from sqlalchemy import case
    total, overdue, pending, received = db.execute(q.with_only_columns(
        func.count(FormResponse.id),
        func.count(case((FormResponse.due_at < now, 1))),
        func.count(case((FormResponse.status == "query", 1))),
        func.count(case((FormResponse.status == "received", 1))),
    )).one()
    rows = db.scalars(q.order_by(FormResponse.created_at.desc()).limit(5)).all()
    return {"items": rows, "open": total, "overdue": overdue, "query": pending,
            "new": received, "statuses": apps.STATUSES}


def _meetings(db, user):
    now = utcnow()
    own = db.scalars(select(Meeting).where(Meeting.owner_id == user.id, Meeting.cancelled_at.is_(None),
                                           Meeting.starts_at.is_not(None), Meeting.starts_at > now - timedelta(hours=2))
                     .order_by(Meeting.starts_at).limit(6)).all()
    invited = db.scalars(select(Meeting).join(Invitee).where(Invitee.email == user.email, Meeting.owner_id != user.id,
                                                             Meeting.cancelled_at.is_(None), Meeting.starts_at.is_not(None),
                                                             Meeting.starts_at > now - timedelta(hours=2))
                         .order_by(Meeting.starts_at).limit(6)).all()
    items = sorted({m.id: m for m in [*own, *invited]}.values(), key=lambda m: m.starts_at)[:6]
    today = to_local(now).date()
    return {"items": items, "today": sum(1 for m in items if to_local(m.starts_at).date() == today),
            "own": {m.id for m in own}, "is_live": planning.is_upcoming}


def _polls(db, user):
    polls = db.scalars(select(Poll).where(Poll.owner_id == user.id, Poll.closed.is_(False), Poll.archived_at.is_(None), Poll.published_at.is_not(None), Poll.final_option_id.is_(None))
                       .order_by(Poll.updated_at.desc()).limit(5)).all()
    from . import polls as poll_engine
    todo = db.scalars(select(PollParticipant).join(Poll).where(
        or_(PollParticipant.user_id == user.id,
            and_(PollParticipant.invited_at.is_not(None), PollParticipant.email == user.email)),
        PollParticipant.retired_at.is_(None), PollParticipant.answered_at.is_(None), Poll.closed.is_(False),
        Poll.archived_at.is_(None), Poll.published_at.is_not(None))).all()
    return {"items": polls, "todo": [p for p in todo if poll_engine.is_open(p.poll)][:5]}


def _bookings(db, user):
    now = utcnow()
    rows = db.scalars(select(Booking).join(BookingPage).where(BookingPage.owner_id == user.id, Booking.starts_at > now,
                                                              Booking.cancelled_at.is_(None))
                      .order_by(Booking.starts_at).limit(6)).all()
    week = db.scalar(select(func.count(Booking.id)).join(BookingPage).where(
        BookingPage.owner_id == user.id, Booking.starts_at > now, Booking.starts_at < now + timedelta(days=7),
        Booking.cancelled_at.is_(None))) or 0
    return {"items": rows, "week": week}


def _inbox(db, user):
    from . import forms as fm
    invites = [i for i in fm.user_invites(db, user) if i.form is not None]
    answered = fm.completed_form_ids(db, user, invites)
    open_invites = [i for i in invites if not i.submitted_at and
                    (i.form.anonymous or i.form_id not in answered) and fm.is_open(i.form)]
    return {"items": open_invites[:6], "count": len(open_invites)}


def _responses(db, user):
    since = utcnow() - timedelta(days=7)
    rows = db.execute(select(Form, func.count(FormResponse.id), func.max(FormResponse.created_at))
                      .join(FormResponse).where(Form.owner_id == user.id, FormResponse.created_at > since)
                      .group_by(Form.id).order_by(func.max(FormResponse.created_at).desc()).limit(6)).all()
    return {"items": rows, "total": sum(r[1] for r in rows)}


def _dms(db, user):
    from . import dms
    from .db import DmsRecord
    lv = dms.levels(db, user)
    q = select(DmsRecord).where(DmsRecord.archived_at.is_(None)).order_by(DmsRecord.updated_at.desc()).limit(6)
    q = q.where(dms.record_visibility(db,user,lv))
    return {"items": db.scalars(q).all(), "can_write": any(v >= 2 for v in lv.values())}


def _kita_be(db, user):
    from . import kita_be as be
    from .kita_be_models import KitaRecord
    data = {c: {} for c in be.COLLECTIONS}
    for record in db.scalars(select(KitaRecord)):
        if record.collection in data:
            data[record.collection][record.key] = json.loads(record.payload)
    from .kita_be_org import apply_master_data
    apply_master_data(db, data, user)
    items, _ = be.dashboard(data, to_local(utcnow()).date())
    return {"count": len(data["kitas"]), "overdue": sum(i["color"] == "danger" for i in items),
            "open": len(items), "items": [dict(i, facility=data["kitas"].get(i["kita"], {}).get("name", ""), date_label=be.fmt(i["due"])) for i in items[:4]]}


def _resources(db, user):
    from . import resources as rs
    managed = [r.id for r, lvl in rs.visible(db, user) if lvl >= 3]
    return rs.booking_counts(db, managed) | {"when": rs.when_text}


def _krank(db, user):
    from . import krank
    from .db import KrankReport
    st = krank.stats(db, user)
    items = db.scalars(krank.reports_query(db, user).where(KrankReport.status != "done")
                       .order_by(KrankReport.created_at.desc()).limit(5)).all()
    return {"items": items, "stats": st, "krank": krank}


def _favorites(db, user, ctx=None):
    from . import nav
    if ctx is None:
        return {"items": []}
    entries = {e["id"]: e for g in nav.build(ctx)["groups"] for e in g["items"]}
    return {"items": [entries[i] for i in nav.prefs(user)["fav"] if i in entries]}


def _absence(db, user):
    from . import absence
    return absence.dashboard(db, user)


def _votes(db, user):
    rows = db.scalars(select(Vote).where(Vote.owner_id == user.id, Vote.status != "closed", Vote.archived_at.is_(None))
                      .order_by(Vote.updated_at.desc()).limit(5)).all()
    return {"items": rows}


def _laws(db, user):
    q = select(LawText).order_by(LawText.updated_at.desc()).limit(5)
    if not user.can("laws"):
        q = q.where(LawText.published.is_(True))
    return {"items": db.scalars(q).all(), "editor": user.can("laws")}


def _shortlinks(db, user):
    rows = db.scalars(select(ShortLink).where(ShortLink.owner_id == user.id)
                      .order_by(ShortLink.visit_count.desc(), ShortLink.created_at.desc()).limit(5)).all()
    total = db.scalar(select(func.coalesce(func.sum(ShortLink.visit_count), 0)).where(ShortLink.owner_id == user.id)) or 0
    return {"items": rows, "total": total}


def quick_actions(user, modules) -> list[tuple[str, str, str]]:
    """Schnellaktionen oben auf der Übersicht: (Adresse, Symbol, Text) – nur, was die Person darf."""
    return _quick(user, modules)["items"]


def _quick(user, modules):
    links = []
    add = lambda cond, href, icon, label: cond and links.append((href, icon, label))  # noqa: E731
    add(user.can("video"), "/meetings", "fa-video", "Meeting starten")
    add(user.can("video"), "/meetings/plan", "fa-calendar-plus", "Besprechung planen")
    add(bool(modules & {"forms", "polls"}), "/meine-umfragen", "fa-clipboard-check", "Meine Umfragen")
    add((user.can("polls") or user.can("votes")) and "polls" in modules, "/umfragen/neu", "fa-square-poll-vertical", "Umfrage / Abstimmung")
    add(user.can("forms") and "forms" in modules, "/forms", "fa-clipboard-list", "Formular")
    add(user.can("shortlinks") and "shortlinks" in modules, "/shortlinks", "fa-link", "Kurzlink & QR")
    add("krank" in modules, "/krank", "fa-notes-medical", "Krank melden")
    add("laws" in modules, "/recht", "fa-scale-balanced", "Ortsrecht")
    add("maps" in modules, "/karte", "fa-map-location-dot", "Karte")
    add("kita_be" in modules and (user.can("kita_be_read") or user.can("kita_be_edit")), "/kita-betriebserlaubnisse", "fa-school", "Kita-Facharbeitsplatz")
    return {"items": links}


def _case_worker(db, user) -> bool:
    """Bearbeitet die Person Anträge (Formularrecht, Zuständigkeit, Freigabe oder Aufgabe)?"""
    from . import applications as apps
    if user.can("forms") or user.can("processes"):
        return True
    return db.scalar(apps.inbox_query(db, user).with_only_columns(FormResponse.id).limit(1)) is not None


def tiles(db, user: User, modules: set, ctx=None, cache: dict | None = None) -> list[dict]:
    """Verfügbare Kacheln in der Reihenfolge der Person, mit Daten (ausgeblendete ohne Daten). ctx: Menü-Kontext
    (für die Favoriten), cache: bereits geladene Daten aus overview()."""
    cache = cache if cache is not None else {}
    from . import dms
    available = []
    if "kita_be" in modules and (user.can("kita_be_read") or user.can("kita_be_edit")):
        available.append("kita_be")
    if "seminars" in modules:
        available.append("seminars")
    if "circulations" in modules:
        available.append("circulations")
    if modules & {"circulations", "resources", "tasks"} or ("applications" in modules and _case_worker(db, user)):
        available.append("tasks")
    if "applications" in modules and _case_worker(db, user):
        available.append("applications")
    if user.can("video"):
        available.append("meetings")
    if "polls" in modules:
        if user.can("polls"):
            available.append("polls")
        else:
            if "polls" not in cache:
                cache["polls"] = _polls(db, user)
            if cache["polls"]["todo"]:
                available.append("polls")
    if user.can("bookings") and "bookings" in modules:
        available.append("bookings")
    if "forms" in modules:
        available.append("inbox")
        if user.can("forms"):
            available.append("responses")
    if "dms" in modules and dms.can_use(db,user):
        available.append("dms")
    if "resources" in modules:
        from . import resources as rs
        if any(lvl >= 3 for _, lvl in rs.visible(db, user)):
            available.append("resources")
    if "krank" in modules:
        from . import krank
        if krank.uses_module(db, user):
            available.append("krank")
    available.append("absence")
    available.append("favorites")
    if "polls" in modules and user.can("votes"):
        available.append("votes")
    if "laws" in modules:
        available.append("laws")
    if "shortlinks" in modules and user.can("shortlinks"):
        available.append("shortlinks")
    p = prefs(user)
    order = [k for k in p.get("order", []) if k in available] + [k for k in available if k not in p.get("order", [])]
    hidden = set(p.get("hidden", []))
    from . import circulations, seminars
    loaders = {"kita_be": _kita_be, "seminars": seminars.overview, "circulations": _circulations,"tasks": _tasks, "applications": _applications, "meetings": _meetings, "polls": _polls,
               "bookings": _bookings, "inbox": _inbox, "responses": _responses, "dms": _dms,
               "resources": _resources, "krank": _krank, "votes": _votes, "laws": _laws, "shortlinks": _shortlinks,
               "favorites": lambda d, u: _favorites(d, u, ctx), "absence": _absence}
    out = []
    for key in order:
        title, icon = TILES[key]
        data = {}
        if key not in hidden:
            data = cache[key] if key in cache else loaders[key](db, user)
        out.append({"key": key, "title": title, "icon": icon, "hidden": key in hidden, "data": data})
    return out


# --- Heute & Handlungsbedarf --------------------------------------------------------------------

def overview(db, user: User, modules: set, *, work=None) -> tuple[dict, dict]:
    """Oberer Bereich der Übersicht: was heute ansteht (Termine, Buchungen, Übergaben) und was erledigt werden muss
    (überfällige Aufgaben, neue Anträge, Anfragen, Abstimmungen …). Gibt (Daten, Zwischenspeicher für tiles()) zurück."""
    cache: dict = {}
    from . import task_overview
    if work is None:
        work = task_overview.collect(db, user, modules)
    actions: list[dict] = []
    agenda: list[dict] = []

    def act(n, label, url, icon, level="primary"):
        if n:
            actions.append({"count": n, "label": label, "url": url, "icon": icon, "level": level})

    now = utcnow()
    today = to_local(now).date()
    if modules & {"circulations", "resources", "tasks"} or ("applications" in modules and _case_worker(db, user)):
        t = cache["tasks"] = _tasks(db, user, work)
    if "applications" in modules and _case_worker(db, user):
        a = cache["applications"] = _applications(db, user)
        act(a["overdue"], "Anträge mit Frist über", "/forms/applications?status=overdue", "fa-hourglass-end", "danger")
        act(a["new"], "neue Anträge", "/forms/applications?status=received", "fa-file-signature")
        act(a["query"], "Rückfragen offen", "/forms/applications?status=query", "fa-comments", "secondary")
    if "calendars" in modules:
        from .leave_extensions import LeaveInbox
        count = db.scalar(select(func.count(LeaveInbox.id)).where(LeaveInbox.user_id == user.id, LeaveInbox.read.is_(False))) or 0
        act(count, "Hinweise zur Urlaubsplanung", "/urlaub", "fa-calendar-check")
        from .calendar_models import CalendarDevice
        expiring = db.scalar(select(func.count(CalendarDevice.id)).where(CalendarDevice.user_id==user.id,CalendarDevice.revoked.is_(False),CalendarDevice.expires_at <= now+timedelta(days=7))) or 0
        act(expiring, "Kalendergerätezugänge erneuern", "/kalender/geraete", "fa-mobile-screen", "warning")
    if "seminars" in modules:
        from . import seminars
        se=cache["seminars"]=seminars.overview(db,user)
        act(sum(1 for item in se['items'] if item['rec'].status in {'invited','form','offered'}),"Seminaranmeldungen bearbeiten","/seminare?tab=mine","fa-chalkboard-user","warning")
        for item in se['items']:
            if item['rec'].status=='confirmed':
                for term in seminars.enrollment_sessions(db,item['row'],item['rec']):
                    if to_local(term.starts_at).date()==today:agenda.append({'at':term.starts_at,'label':item['row'].title,'sub':term.location,'url':seminars.personal_path(item['rec']),'icon':'fa-chalkboard-user'})
    if "polls" in modules:
        pl = cache["polls"] = _polls(db, user)
        if pl["todo"]:
            act(len(pl["todo"]), "Terminumfragen beantworten", f"/t/p/{pl['todo'][0].edit_token}", "fa-calendar-check",
                "warning")
    if "forms" in modules:
        ib = cache["inbox"] = _inbox(db, user)
        act(ib["count"], "Formulare auszufüllen", "/forms/inbox", "fa-inbox", "warning")
    if "resources" in modules:
        from . import resources as rs
        if any(lvl >= 3 for _, lvl in rs.visible(db, user)):
            r = cache["resources"] = _resources(db, user)
            act(len(r["requested"]), "Raumanfragen entscheiden", "/resources/bookings?status=requested", "fa-building", "warning")
            for b in r["today_out"]:
                agenda.append({"at": b.starts_at, "label": f"Übergabe {b.resource.name}", "sub": b.title or b.name,
                               "url": f"/resources/bookings/{b.id}", "icon": "fa-key"})
            for b in r["today_back"]:
                agenda.append({"at": b.ends_at, "label": f"Rücknahme {b.resource.name}", "sub": b.title or b.name,
                               "url": f"/resources/bookings/{b.id}", "icon": "fa-rotate-left"})
    if "krank" in modules:
        from . import krank
        if krank.uses_module(db, user):
            k = cache["krank"] = _krank(db, user)
            act(k["stats"]["by_status"].get("new", 0), "neue Krankmeldungen", "/krankmelder/liste?status=new", "fa-notes-medical")
    if user.can("video"):
        m = cache["meetings"] = _meetings(db, user)
        for mt in m["items"]:
            if to_local(mt.starts_at).date() == today:
                agenda.append({"at": mt.starts_at, "label": mt.title, "sub": "Meeting" if mt.id in m["own"] else "Einladung",
                               "url": f"/meetings/{mt.id}" if mt.id in m["own"] else f"/join/{mt.room}", "icon": "fa-video"})
    if user.can("bookings") and "bookings" in modules:
        bk = cache["bookings"] = _bookings(db, user)
        for b in bk["items"]:
            if to_local(b.starts_at).date() == today:
                agenda.append({"at": b.starts_at, "label": b.name, "sub": b.page.title, "url": f"/bookings/{b.page_id}",
                               "icon": "fa-calendar-plus"})
    ab = cache["absence"] = _absence(db, user)
    act(len(ab["pending"]), "Bitten um Vertretung", "/abwesenheiten", "fa-people-arrows", "warning")
    order = {"danger": 0, "warning": 1, "primary": 2, "secondary": 3}
    actions.sort(key=lambda x: order.get(x["level"], 9))
    agenda.sort(key=lambda x: x["at"])
    return {"actions": actions, "work": work, "agenda": agenda, "now": now, "today": today.isoformat()}, cache
