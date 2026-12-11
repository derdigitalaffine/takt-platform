"""Native TAKT task assignment and specialist calendar-month reminders."""
import hashlib
import json
from sqlalchemy import select
from .db import Setting, User, to_local
from .kita_be_models import KitaRecord, KitaTaskLink
from .task_models import Task, TaskReminder
from . import kita_be as be

SOURCE = "kita_be"


def eligible(user):
    return bool(user and getattr(user, "active", True) and (user.can("kita_be_read") or user.can("kita_be_edit")))


def enabled(db):
    flag = db.get(Setting, "module_kita_be")
    return bool(flag and flag.value == "1")


def people(db):
    from .tasks import users
    return [u for u in users(db) if eligible(u)]


def visible(db, user):
    return eligible(user) and enabled(db)


def represented(db, user):
    from .absence import represented as current
    return {i for i in current(db, user) if eligible(db.get(User, i))} if visible(db, user) else set()


def substitute(db, uid):
    from .absence import substitutes_for_addresses
    person = db.get(User, uid) if uid else None
    if not visible(db, person):
        return None
    hit = substitutes_for_addresses(db, [person.email]).get(person.email.strip().lower())
    if not hit:
        return None
    sub = db.scalar(select(User).where(User.email == hit[0]))
    return sub if visible(db, sub) else None


def config(db):
    row = db.get(KitaRecord, ("config", "settings"))
    return json.loads(row.payload) if row else {}


def item(data, kind, key, now, year=None):
    cfg = data["config"].get("settings", {})
    tl = int(cfg.get("vorlaufTestate", 6))
    sl = int(cfg.get("vorlaufSchulungen", 3))
    if kind == "testate":
        parts = key.split("__")
        if len(parts) != 2 or parts[0] not in data["kitas"] or parts[1] not in be.TESTATE:
            raise ValueError("Testat nicht gefunden.")
        kid, typ = parts
        d = data["testate"].get(key, {})
        s = be.testat(d, now, tl)
        target = be.day(data["kitas"][kid].get("antragZiel"))
        if not s["due"] and s["label"] == "Nicht erfasst" and target and not data["kitas"][kid].get("beGueltigBis"):
            s["due"] = target
        return kid, be.TESTATE[typ], s, "days30" if d.get("status") != "Liegt vor" and d.get("nachreichenBis") else "testat"
    if kind == "anpassung":
        if key not in data["kitas"]:
            raise ValueError("Einrichtung nicht gefunden.")
        from datetime import date
        y = int(year or be.next_year(now))
        if y not in {be.next_year(now), be.next_year(now) - 1}:
            raise ValueError("Ungültiges Anpassungsjahr.")
        return key, f"Anpassung zum 31.05.{y}", be.state("warning", "Anpassung", date(y, 5, 31)), "testat"
    if kind not in {"kitas", "auflagen", "schulungen"} or key not in data[kind]:
        raise ValueError("Fachdatensatz nicht gefunden.")
    d = data[kind][key]
    if kind == "kitas":
        return key, "Betriebserlaubnis", be.state("warning", "Betriebserlaubnis", be.day(d.get("beGueltigBis")) or be.day(d.get("antragZiel"))), "testat"
    if kind == "auflagen":
        return d["kita"], "Auflage: " + (d.get("stelle") or "Betriebserlaubnis"), be.auflage(d, now), "days30"
    return d["kita"], d.get("bezeichnung") or be.SCHULUNGEN.get(d.get("typ"), ("Schulung", 0))[0], be.schulung(d, now, sl), "school"


def source_key(kind, key, due):
    return "kita_be:" + hashlib.sha256(f"{kind}:{key}:{due or ''}".encode()).hexdigest()


def annual_matches(task,key,year):
    """Year identity is the original source key, not the editable task deadline."""
    from datetime import date
    try: due=date(int(year),5,31)
    except (ValueError,TypeError): return False
    return task.source_key==source_key("anpassung",key,due)


def sync_reminder(db, row):
    """Own only the reminder created for this source. Manual reminders are untouched."""
    link = db.get(KitaTaskLink, row.id)
    if not link:
        return
    old = db.get(TaskReminder, link.reminder_id) if link.reminder_id else None
    if not row.due_at or not eligible(db.get(User, row.assignee_id)):
        if old:
            link.reminder_id = None
            db.delete(old)
        return
    from .tasks import local_date
    due = to_local(row.due_at).date()
    remind_day = be.reminder_date(due, link.lead_kind, config(db))
    at = local_date(remind_day.isoformat() + "T08:00")
    offset = int((at - row.due_at).total_seconds() // 60)
    if old and old.recipient_id == row.assignee_id and old.offset_minutes == offset:
        return
    sent = old.sent_for if old and old.recipient_id == row.assignee_id else ""
    if old:
        link.reminder_id = None
        db.delete(old)
        db.flush()
    existing = db.scalar(select(TaskReminder).where(TaskReminder.task_id == row.id, TaskReminder.recipient_id == row.assignee_id, TaskReminder.offset_minutes == offset))
    if existing:
        return
    reminder = TaskReminder(task_id=row.id, recipient_id=row.assignee_id, offset_minutes=offset, sent_for=sent)
    db.add(reminder)
    db.flush()
    link.reminder_id = reminder.id


def linked_tasks(db):
    return list(db.execute(select(Task, KitaTaskLink).join(KitaTaskLink, Task.id == KitaTaskLink.task_id).order_by(Task.due_at, Task.id)))


def create(db, user, data, kind, key, now, values):
    from . import tasks as ts
    kid, title, s, lead = item(data, kind, key, now, values.get("year"))
    due = s["due"]
    sk = source_key(kind, key, due)
    query=select(Task).join(KitaTaskLink, Task.id == KitaTaskLink.task_id).where(KitaTaskLink.collection == kind, KitaTaskLink.item_key == key, Task.status.not_in(["done", "cancelled"]), Task.archived_at.is_(None))
    if kind=="anpassung":
        query=query.where(Task.source_key==sk)
    existing = db.scalar(query.limit(1))
    if not existing:
        existing = db.scalar(select(Task).where(Task.source_key == sk))
    if existing:
        return existing, False
    title = str(values.get("title") or f"Kita · {data['kitas'][kid]['name']} · {title}")[:300]
    row = ts.create(db, user, {"title": title, "description": str(values.get("description", "")), "assignee_id": values.get("assignee_id"), "priority": values.get("priority", "normal"), "due_date": str(values.get("due_date", "")), "tags": "kita-betriebserlaubnis"}, source_type=SOURCE, source_id=kid, source_key=sk)
    if not db.get(KitaTaskLink, row.id):
        db.add(KitaTaskLink(task_id=row.id, collection=kind, item_key=key, lead_kind=lead))
        db.flush()
        sync_reminder(db, row)
        from .kita_be_journal import record
        record(db,user,"task_create",kind,key,kid,f"Aufgabe #{row.id} · {row.responsible_name}")
    return row, True
