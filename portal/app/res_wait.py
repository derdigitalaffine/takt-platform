"""Warteliste der Ressourcenbuchung.

Ist ein Zeitraum belegt, können sich Interessierte auf die Warteliste setzen (mit Bestätigung der E-Mail-Adresse;
angemeldete Vereine ohne). Wird der Zeitraum frei (Storno, Ablehnung, Verfall, Verschieben), bekommt der oder die
Erste auf der Liste eine Mail und kann 24 Stunden lang exklusiv buchen – solange ist der Zeitraum für alle anderen
gesperrt. Läuft die Frist ab, geht das Angebot an den oder die Nächste.
"""

import json
import secrets
from datetime import timedelta

from sqlalchemy import select

from .resource_input_errors import ResourceInputError
from . import links, mailtpl, notify, resources as rs
from .db import Resource, ResourceWait, ResourceClub, SessionLocal, get_settings, to_local, utcnow

OFFER_HOURS = 24
STATUSES = {
    "unconfirmed": ("E-Mail unbestätigt", "secondary"),
    "waiting": ("wartet", "info"),
    "priority": ("Vorrangprüfung offen", "info"),
    "priority_closed": ("Vorrangprüfung beendet", "secondary"),
    "offered": ("Angebot läuft", "warning"),
    "booked": ("gebucht", "success"),
    "expired": ("abgelaufen", "secondary"),
    "cancelled": ("zurückgezogen", "dark"),
}
KEEP = ("mode", "date_from", "date_to", "date", "time_from", "time_to", "tariff", "title", "organizer", "persons",
        "phone", "street", "zip", "city")


def _units(w: ResourceWait) -> set[int] | None:
    ids = {int(x) for x in (w.unit_ids or "").split(",") if x.isdigit()}
    return ids or None


def when(w: ResourceWait) -> str:
    return rs.when_text(rs.ResourceBooking(starts_at=w.starts_at, ends_at=w.ends_at, mode=w.mode))


def link(w: ResourceWait) -> str:
    return f"{links.base('resources')}/r/w/{w.token}"


def data_of(w: ResourceWait) -> rs.FormData:
    try:
        raw = json.loads(w.data_json or "{}")
    except ValueError:
        raw = {}
    return rs.FormData(raw if isinstance(raw, dict) else {})


def holds(db, res: Resource, ids: set[int] | None, start, end, own_token: str = "") -> list[str]:
    """Laufende Angebote aus der Warteliste, die den Zeitraum für andere sperren."""
    out = []
    for w in db.scalars(select(ResourceWait).where(
            ResourceWait.resource_id == res.id, ResourceWait.status == "offered", ResourceWait.offer_until > utcnow(),
            ResourceWait.starts_at < end, ResourceWait.ends_at > start)):
        if w.token != own_token and rs._overlap_units(ids, _units(w)):
            out.append(f"Vorgemerkt für die Warteliste bis {to_local(w.offer_until):%d.%m.%Y %H:%M} Uhr")
    return out


RULE_KEEP=("mode","am","bis","room_key","tariff_id","usage","folge_nutzung","daily_usages","persons","price_choice","time_from","time_to","block_ids","title")


def is_rule(w):
    return data_of(w).get("_rule_wait")=="1"


def rule_owner_matches(w,club):
    owner=data_of(w).get("_rule_club_id")
    return owner==str(w.club_id or "") and w.club_id==(club.id if club else None) and (
        not club or club.active and not club.pending and club.email.casefold()==w.email.casefold())


def is_priority(w):
    return bool(data_of(w).get("_priority_review"))


def rule_available(db,res,*,priority=False):
    cfg=get_settings(db)
    return bool(res.active and res.public and (res.waitlist or priority) and res.mode=="request" and res.price_rule_mode=="rules"
                and res.online_price_review and cfg.get("module_resources","1")=="1" and cfg.get("module_laws","1")=="1")


def same_scope(w,q):
    return w.mode==q["mode"] and w.starts_at==q["start"] and w.ends_at==q["end"] and _units(w)==q["unit_ids"]


def rule_offer_quote(db,w,*,held=False,now=None):
    from . import resource_price_rules
    if not is_rule(w) or not rule_available(db,w.resource,priority=is_priority(w)):
        return None
    club=db.get(ResourceClub,w.club_id) if w.club_id else None
    if not rule_owner_matches(w,club):
        return None
    try:
        q=resource_price_rules.quote_rule_booking(db,w.resource,data_of(w),club=club,request_at=now or utcnow(),
                                                  wait_token=w.token if held else "")
        if is_priority(w):
            from . import resource_priority
            if not resource_priority.decision_current(db,w,q):return None
        return q if q["ok"] and same_scope(w,q) else None
    except ValueError:
        return None


def add(db, res: Resource, q: dict, data, contact: dict, club=None, *, rule=False,priority=False) -> ResourceWait:
    keep = {k: str(data.get(k, "")) for k in KEEP if data.get(k)}
    for k in ("blocks", "units"):
        keep[k] = [str(x) for x in (data.getlist(k) if hasattr(data, "getlist") else data.get(k, []))]
    keep.update({k: str(v) for k, v in (data.items() if hasattr(data, "items") else []) if k.startswith("extra_") and str(v).isdigit()})
    if rule:
        keep={k:str(data.get(k,"")) for k in RULE_KEEP if data.get(k)}
        keep.update({k:str(v) for k,v in data.items() if k.startswith(("extra_","participant_")) and str(v).isdigit()})
        keep["_rule_wait"]="1";keep["_rule_club_id"]=str(club.id if club else "")
        from . import resource_price_rules
        if not rule_available(db,res,priority=priority) or not resource_price_rules.rule_waitlist_candidate(q) or priority and not q.get("priority_review"):
            raise ResourceInputError("Eine Warteliste oder Vorrangprüfung ist nur für belegte Zeiträume mit gültiger Regel möglich.")
        if priority:keep["_priority_review"]=q["priority_review"]
        existing=db.scalars(select(ResourceWait).where(ResourceWait.resource_id==res.id,ResourceWait.status.in_(("waiting","offered","unconfirmed","priority")),
                      ResourceWait.email==contact["email"],ResourceWait.starts_at==q["start"],ResourceWait.ends_at==q["end"])).all()
        if any(is_rule(w) and same_scope(w,q) and w.club_id==(club.id if club else None) for w in existing):
            raise ResourceInputError("Für diese E-Mail-Adresse besteht bereits ein Wartelisteneintrag.")
    w = ResourceWait(resource_id=res.id, token=secrets.token_urlsafe(24), confirm_code=secrets.token_urlsafe(12),
                     mode=q["mode"], starts_at=q["start"], ends_at=q["end"],
                     unit_ids=",".join(str(i) for i in sorted(q["unit_ids"])) if q["unit_ids"] else "",
                     data_json=json.dumps(keep, ensure_ascii=False), name=contact["name"], email=contact["email"],
                     club_id=club.id if club is not None else None, status=("priority" if priority else "waiting") if club is not None else "unconfirmed")
    db.add(w)
    db.flush()
    if club is None:
        template="res_priority_confirm" if priority else "res_wait_confirm"
        subject, body = mailtpl.render(db, template, {
            "name": w.name, "ressource": res.name, "zeitraum": when(w), "link": link(w),
            "bestaetigen_link": f"{link(w)}/confirm/{w.confirm_code}"})
        queued=notify.enqueue(db, w.email, subject, body, template,guard={"type":"resource_rule_wait_confirm","wait_id":w.id,"code":w.confirm_code} if rule else None)
        if rule and not queued:raise ResourceInputError("Die E-Mail-Bestätigung konnte nicht vorbereitet werden.")
    elif not priority:
        offer_next(db, res, w.starts_at, w.ends_at)   # falls inzwischen frei
    return w


def confirm(db, w: ResourceWait) -> None:
    if w.status == "unconfirmed":
        if is_priority(w):
            if not rule_available(db,w.resource,priority=True) or w.starts_at<=utcnow():
                w.status="expired";return
            w.status="priority"
            db.flush()
            return
        w.status = "waiting"
        db.flush()
        offer_next(db, w.resource, w.starts_at, w.ends_at)


def position(db, w: ResourceWait) -> int:
    """Platz auf der Warteliste (unter allen, die auf einen überschneidenden Zeitraum warten)."""
    ahead = db.scalars(select(ResourceWait).where(
        ResourceWait.resource_id == w.resource_id, ResourceWait.status.in_(("waiting", "offered")),
        ResourceWait.created_at < w.created_at, ResourceWait.starts_at < w.ends_at, ResourceWait.ends_at > w.starts_at)).all()
    return len([x for x in ahead if is_rule(x) and rs._overlap_units(_units(w),_units(x))] if is_rule(w) else ahead) + 1


def offer_next(db, res: Resource, start, end) -> int:
    """Für einen frei gewordenen Zeitraum: Wartende der Reihe nach prüfen und dem oder der Ersten anbieten,
    deren Zeitraum jetzt ganz frei ist."""
    db.flush()
    # Existing callers may have loaded the resource before a concurrent pause
    # was committed. Re-read under the same writer lock as the offer.
    connection = db.connection()
    if not connection.connection.driver_connection.in_transaction:
        connection.exec_driver_sql("BEGIN IMMEDIATE")
    current=db.get(Resource,res.id,populate_existing=True)
    if current is None or not current.waitlist:
        return 0
    rule=rule_available(db,current)
    if current.online_price_review and not rule or current.price_rule_mode=="rules" and not rule:
        return 0
    res=current
    now = utcnow()
    n = 0
    for w in db.scalars(select(ResourceWait).where(
            ResourceWait.resource_id == res.id, ResourceWait.status == "waiting",
            ResourceWait.starts_at < end, ResourceWait.ends_at > start).order_by(ResourceWait.created_at)):
        if is_rule(w)!=rule:
            continue
        if w.starts_at <= now:
            w.status = "expired"
            continue
        if rs.conflicts(db, res, _units(w), w.starts_at, w.ends_at) or holds(db, res, _units(w), w.starts_at, w.ends_at, w.token):
            continue
        if rule and rule_offer_quote(db,w,now=now) is None:
            continue
        w.status, w.offered_at = "offered", now
        w.offer_until = min(now + timedelta(hours=OFFER_HOURS), w.starts_at)
        db.flush()
        subject, body = mailtpl.render(db, "res_wait_offer", {
            "name": w.name, "ressource": res.name, "zeitraum": when(w), "link": link(w),
            "frist": to_local(w.offer_until).strftime("%d.%m.%Y, %H:%M Uhr")})
        if rule:
            body += "\n\nDer Preis wird beim Antrag anhand der dann geltenden Preisregel neu geprüft. Dies ist noch keine Buchung oder Zahlungsaufforderung."
            if not notify.enqueue(db,w.email,subject,body,"res_wait_offer",guard={"type":"resource_rule_wait_offer","wait_id":w.id,"until":w.offer_until.isoformat()}):
                w.status="waiting";w.offered_at=None;w.offer_until=None;continue
        else:notify.enqueue(db, w.email, subject, body, "res_wait_offer")
        n += 1
    return n


def expire_offers() -> int:
    """Hintergrunddienst: abgelaufene Angebote weiterreichen, vergangene Einträge schließen."""
    n = 0
    now = utcnow()
    with SessionLocal() as db:
        connection=db.connection()
        if not connection.connection.driver_connection.in_transaction:connection.exec_driver_sql("BEGIN IMMEDIATE")
        for w in db.scalars(select(ResourceWait).where(ResourceWait.status == "offered", ResourceWait.offer_until < now)).all():
            w.status = "expired"
            n += offer_next(db, w.resource, w.starts_at, w.ends_at)
        for w in db.scalars(select(ResourceWait).where(ResourceWait.status.in_(("unconfirmed", "waiting", "priority")),
                                                       ResourceWait.starts_at < now)).all():
            w.status = "expired"
        db.commit()
    return n


def booked(db, w: ResourceWait, booking) -> None:
    w.status, w.booking_id = "booked", booking.id
