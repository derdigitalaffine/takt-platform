"""Terminbuchung (wie Microsoft Bookings oder Calendly).

Die anbietende Person legt im Kalender Zeitbereiche fest (z. B. „Di 9–12 Uhr“). Daraus entstehen
Zeitfenster der eingestellten Dauer, nach jedem Termin optional eine Pause. Gäste buchen ein freies
Zeitfenster selbst, bekommen eine Bestätigung mit Kalendereintrag und einem Link, über den sie den
Termin verschieben oder absagen können. Optional entsteht je Buchung eine eigene Videokonferenz.
"""

import io
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from sqlalchemy import select

from . import csvsafe, ics, links, mailtpl, notify, planning
from .config import settings
from .db import (
    LOCAL_TZ, Booking, BookingInvite, BookingPage, BookingWindow, Group, Meeting, SessionLocal, User,
    get_settings, to_local, utcnow,
)
from .planning import EMAIL_RE
from .polls import WEEKDAYS, WEEKDAYS_LONG
from .security import new_link_token, room_slug

MAX_WINDOW_HOURS = 24
HORIZON_DAYS = 400


# --- Zeit ---------------------------------------------------------------------------

def to_utc(local: datetime) -> datetime:
    if local.tzinfo is None:
        local = local.replace(tzinfo=LOCAL_TZ)
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def parse_local(value: str) -> datetime | None:
    """ISO-Zeit aus Formular oder Kalender (mit oder ohne Zeitzone) als UTC (naiv)."""
    try:
        return to_utc(datetime.fromisoformat(str(value).replace("Z", "+00:00"))) if value else None
    except ValueError:
        return None


def label(start: datetime, end: datetime | None = None) -> str:
    s = to_local(start)
    text = f"{WEEKDAYS_LONG[s.weekday()]}, {s:%d.%m.%Y}, {s:%H:%M}"
    if end:
        text += f"–{to_local(end):%H:%M}"
    return text + " Uhr"


# --- Zeitfenster -----------------------------------------------------------------------

def add_window(db, page: BookingPage, start: datetime, end: datetime) -> str:
    """Zeitbereich anlegen. Überlappende Bereiche werden zusammengefasst. Gibt eine Fehlermeldung oder ''."""
    if end <= start:
        return "Das Ende muss nach dem Beginn liegen."
    if end - start > timedelta(hours=MAX_WINDOW_HOURS):
        return "Ein Zeitbereich darf höchstens 24 Stunden lang sein."
    if end - start < timedelta(minutes=page.slot_minutes):
        return f"Der Zeitbereich ist kürzer als ein Termin ({page.slot_minutes} Minuten)."
    for w in list(page.windows):
        if w.starts_at <= end and w.ends_at >= start:  # überlappt oder grenzt an
            start, end = min(start, w.starts_at), max(end, w.ends_at)
            page.windows.remove(w)
            db.delete(w)
    page.windows.append(BookingWindow(starts_at=start, ends_at=end))
    return ""


def slots(page: BookingPage, include_past: bool = False, exclude: Booking | None = None) -> list[dict]:
    """Zeitfenster inklusive realer Belegung; auch überlappende Altbuchungen sperren einen Slot.

    Die Slots werden aus den Zeitbereichen berechnet (nicht als Datensätze gespeichert).
    So bleiben sie nach Änderungen an Dauer/Pause und nach Absagen konsistent.
    """
    from heapq import heappop, heappush

    step = timedelta(minutes=page.slot_minutes + page.pause_minutes)
    length = timedelta(minutes=page.slot_minutes)
    now = utcnow()
    found: dict[datetime, dict] = {}
    for w in page.windows:
        t = w.starts_at
        while t + length <= w.ends_at:
            if (include_past or t >= now) and t not in found:
                found[t] = {"start": t, "end": t + length}
            t += step

    result = sorted(found.values(), key=lambda s: s["start"])
    busy = sorted((b for b in page.bookings if b.status in ("booked", "requested")
                   and (exclude is None or b.id != exclude.id)), key=lambda b: b.starts_at)
    active_ends: list[tuple[datetime, int]] = []
    index = 0
    for slot in result:
        while index < len(busy) and busy[index].starts_at < slot["end"]:
            heappush(active_ends, (busy[index].ends_at, index))
            index += 1
        while active_ends and active_ends[0][0] <= slot["start"]:
            heappop(active_ends)
        slot["booked"] = len(active_ends)
        slot["free"] = max(page.capacity - len(active_ends), 0)
    return result


def bookable(page: BookingPage, keep: Booking | None = None, *, db=None) -> list[dict]:
    """Jetzt buchbare Slots. Beim Umbuchen blockiert die eigene Buchung den neuen Slot nicht."""
    earliest = utcnow() + timedelta(hours=page.min_notice_hours)
    result = []
    for s in slots(page, exclude=keep):
        own = keep is not None and keep.status in ("booked", "requested") and keep.starts_at == s["start"]
        if s["start"] >= earliest and (s["free"] > 0 or own):
            result.append({**s, "own": own})
    if db is not None and page.owner_id and result:
        from . import booking_integration as integration
        busy = integration.page_busy(
            db, page, page.owner_id, result[0]["start"], result[-1]["end"], keep=keep,
        )
        if busy:
            result = [slot for slot in result if not any(
                slot["start"] < end and slot["end"] > start for start, end in busy)]
    return result


def group_by_day(items: list[dict]) -> list[dict]:
    days: dict[str, dict] = {}
    for s in items:
        local = to_local(s["start"])
        key = local.strftime("%Y-%m-%d")
        if key not in days:
            days[key] = {"key": key, "weekday": WEEKDAYS[local.weekday()], "weekday_long": WEEKDAYS_LONG[local.weekday()],
                         "date": local.strftime("%d.%m."), "full": local.strftime("%d.%m.%Y"), "slots": []}
        days[key]["slots"].append({**s, "time": local.strftime("%H:%M"), "iso": s["start"].isoformat()})
    return list(days.values())


def active_bookings(page: BookingPage) -> list[Booking]:
    """Gebuchte und (im erweiterten Umfang) noch zu bestätigende Termine."""
    return [b for b in page.bookings if b.status in ("booked", "requested")]


def can_cancel(booking: Booking) -> bool:
    return booking.status in ("booked", "requested") and \
        booking.starts_at - timedelta(hours=booking.page.cancel_hours) > utcnow()


def responsible(b: Booking) -> User | None:
    """Zuständig für den Termin: die zugeteilte Person (Terminarten), sonst Besitzer:in der Seite."""
    return b.provider if b.provider_id and b.provider else b.page.owner


def free_slots(db, page: BookingPage, keep: Booking | None = None) -> list[dict]:
    """Freie Zeitfenster der Seite – im erweiterten Umfang über alle Terminarten (z. B. für Zähler)."""
    if not page.extended:
        return bookable(page, keep, db=db)
    from . import btypes
    merged: dict = {}
    for bt in btypes.active_types(page, db):
        for slot in btypes.slots(db, page, bt, keep=keep):
            merged.setdefault(slot["start"], {**slot, "free": 0})["free"] += slot["free"]
    return sorted(merged.values(), key=lambda x: x["start"])


def slots_for(db, b: Booking) -> list[dict]:
    """Freie Zeiten zum Verschieben eines Termins (gleiche Terminart bzw. Seite)."""
    if b.type is not None:
        from . import btypes
        return [{**s, "own": False} for s in btypes.slots(db, b.page, b.type, keep=b)]
    return bookable(b.page, keep=b, db=db)


# --- Links, Kalender, Mails ---------------------------------------------------------------

def public_link(page: BookingPage) -> str:
    return f"{links.base('bookings')}/b/{page.public_token}"


def invite_link(inv: BookingInvite) -> str:
    return f"{links.base('bookings')}/b/{inv.page.public_token}?i={inv.token}"


def manage_link(b: Booking) -> str:
    return f"{links.base('bookings')}/b/m/{b.token}"


def _uid(b: Booking) -> str:
    return f"booking-{b.id}@{urlparse(settings.portal_base_url).hostname or 'portal'}"


def join_link(db, b: Booking) -> str:
    if not b.meeting_id:
        return ""
    meeting = db.get(Meeting, b.meeting_id)
    inv = meeting.invitees[0] if meeting and meeting.invitees else None
    return planning.personal_link(inv) if inv else ""


def calendar(db, b: Booking, method: str = "REQUEST") -> str:
    page = b.page
    cfg = get_settings(db)
    link = join_link(db, b)
    text = (page.description + "\n\n" if page.description else "") + \
        (f"Videokonferenz: {link}\n" if link else "") + f"Termin verschieben oder absagen: {manage_link(b)}"
    title = f"{page.title}: {b.type.name}" if b.type else page.title
    location = (b.type.location if b.type else page.location) or ""
    return ics.build(method=method, uid=_uid(b), sequence=b.sequence, start=b.starts_at,
                     minutes=int((b.ends_at - b.starts_at).total_seconds() // 60), title=title,
                     description=text, location=link or location, url=link or manage_link(b),
                     organizer=planning.organizer_identity(cfg, responsible(b)),
                     attendees=[(b.name, b.email)], cancelled=method == "CANCEL", rsvp=False)


def calendar_staff(db, b: Booking, method: str = "PUBLISH", *, prior_start=None, prior_end=None) -> str:
    """Internal appointment ICS, deliberately without guest booking tokens."""
    cfg = get_settings(db)
    page = b.page
    url = f"{settings.portal_base_url}/kalender/buchungen/{b.id}"
    return ics.build(
        method=method, uid=_uid(b).replace("booking-", "booking-staff-", 1),
        sequence=b.sequence, start=prior_start or b.starts_at,
        minutes=int(((prior_end or b.ends_at) - (prior_start or b.starts_at)).total_seconds() // 60),
        title="Bürgertermin – " + page.title,
        description="Termindetails im berechtigten TAKT-Kalender: " + url,
        location=(b.type.location if b.type else page.location) or "",
        url=url, organizer=planning.organizer_identity(cfg, responsible(b)),
        attendees=[], cancelled=method == "CANCEL", rsvp=False,
    )


def _values(db, b: Booking, extra: dict | None = None) -> dict:
    page = b.page
    link = join_link(db, b)
    location = b.type.location if b.type else page.location
    hint = "\n\n".join(x for x in (page.confirm_text, b.type.docs_hint if b.type else "") if x)
    who = responsible(b)
    values = {"name": b.name, "titel": f"{page.title} – {b.type.name}" if b.type else page.title,
              "termin": label(b.starts_at, b.ends_at),
              "terminart": b.type.name if b.type else page.title,
              "datum": to_local(b.starts_at).strftime("%d.%m.%Y"),
              "uhrzeit": to_local(b.starts_at).strftime("%H:%M") + "–" + to_local(b.ends_at).strftime("%H:%M") + " Uhr",
              "status": "Bestätigung ausstehend" if b.status == "requested" else (
                  "Abgesagt" if b.status == "cancelled" else "Bestätigt"),
              "vorher": "", "unterlagen": b.type.docs_hint if b.type else "",
              "ort": f"Ort: {location}" if location and not link else "",
              "videolink": f"Teilnahme per Videokonferenz (im Browser, ohne Installation):\n{link}" if link else "",
              "verwalten": manage_link(b), "absagefrist": f"{page.cancel_hours} Stunden",
              "hinweis": hint, "anbieter": who.name if who else ""}
    values.update(extra or {})
    return values


def _send_guest(db, b: Booking, key: str, method: str, extra: dict | None = None) -> bool:
    cfg = get_settings(db)
    subject, body = mailtpl.render(db, key, _values(db, b, extra), cfg)
    att = [{"filename": "absage.ics" if method == "CANCEL" else "termin.ics", "content": calendar(db, b, method),
            "calendar_method": method}] if method else None
    from . import absence
    who = responsible(b)
    note, deputy = absence.citizen_note(db, who)   # zuständige Person abwesend → Hinweis, Antwort an Vertretung
    return notify.enqueue(db, b.email, subject, note + body, key, cfg,
                          reply_to=deputy or (who.email if who else None), attachments=att)


def _notify_owner(db, b: Booking, event: str, *, previous: str = "", was_requested: bool = False) -> set[int]:
    """Zuständige Person (Terminart) und – wenn eingestellt – Besitzer:in der Seite informieren."""
    page = b.page
    targets = []
    if b.provider is not None and b.provider.active:
        targets.append(b.provider)
    from . import booking_integration
    owner_must_handle_request = (b.status == "requested" and b.provider not in targets)
    if (page.owner is not None and page.owner.active and page.owner not in targets
            and (booking_integration.owner_mail_enabled(page, event) or owner_must_handle_request)):
        targets.append(page.owner)
    if not targets:
        return set()
    cfg = get_settings(db)
    free = "" if page.extended else str(sum(s["free"] for s in bookable(page, db=db)))
    for who in targets:
        subject, body = mailtpl.render(db, "booking_owner", _values(db, b, {
            "ereignis": event, "name": who.name, "gast": f"{b.name} <{b.email}>" + (f", Tel. {b.phone}" if b.phone else ""),
            "nachricht": "\n\n".join(x for x in (_answers_text(b), b.note or "") if x), "frei": free,
            "link": f"{settings.portal_base_url}/bookings/{page.id}",
            "vorher": previous, "status": "Bestätigung erforderlich" if b.status == "requested" else b.status}), cfg)
        method = ("CANCEL" if event == "Absage" and not was_requested
                  else "PUBLISH" if b.status == "booked" else "")
        att = ([{"filename": "buergertermin-absage.ics" if method == "CANCEL" else "buergertermin.ics",
                 "content": calendar_staff(db, b, method), "calendar_method": method}]
               if method and booking_integration.staff_attachment_enabled(page, who) else None)
        notify.enqueue(db, who.email, subject, body, "booking_owner", cfg, attachments=att)
    return {who.id for who in targets}


def _notify_reassigned(db, booking: Booking, previous_provider: User,
                       prior_start: datetime, prior_end: datetime) -> None:
    """Notify the old assignee without disclosing the new assignee or guest access token."""
    if not previous_provider.active:
        return
    cfg = get_settings(db)
    message = (
        "Guten Tag " + previous_provider.name + ",\n\n"
        "ein bislang Ihnen zugewiesener Bürgertermin wurde auf eine andere Person umverteilt. "
        "Sie sind für diesen Termin nicht mehr zuständig.\n\n"
        "Bisheriger Termin: " + label(prior_start, prior_end) +
        "\n\nDer bisherige Kalendereintrag ist zu entfernen.\n\n"
        + mailtpl.common_vars().get("fusszeile", "")
    )
    from . import booking_integration
    att = None
    if booking.status == "booked" and booking_integration.staff_attachment_enabled(booking.page, previous_provider):
        att = [{"filename": "buergertermin-absage.ics",
                "content": calendar_staff(db, booking, "CANCEL",
                                          prior_start=prior_start, prior_end=prior_end),
                "calendar_method": "CANCEL"}]
    notify.enqueue(db, previous_provider.email,
                   "Termin nicht mehr zugewiesen – " + booking.page.title,
                   message, "booking_owner", cfg, attachments=att)


# --- Buchen, Umbuchen, Absagen -----------------------------------------------------------

def _meeting_for(db, b: Booking) -> None:
    """Eigene Videokonferenz für die Buchung (Portal-Raum, persönlicher Link für den Gast)."""
    from .main import ensure_guest_token, unique_room  # vermeidet Importzyklus
    page = b.page
    host = responsible(b)
    if not (b.type.online if b.type else page.online) or host is None:
        return
    meeting = Meeting(owner_id=host.id, title=f"{page.title}: {b.name}"[:200],
                      room=unique_room(db, room_slug(page.title)), starts_at=b.starts_at,
                      duration_minutes=int((b.ends_at - b.starts_at).total_seconds() // 60),
                      description=b.note or None, ics_sequence=0)
    ensure_guest_token(meeting)
    db.add(meeting)
    db.flush()
    planning.ensure_uid(meeting)
    planning.add_invitees(db, meeting, [b.email])
    for inv in meeting.invitees:
        inv.name, inv.invited_at = b.name, utcnow()
    b.meeting_id = meeting.id


def check(page: BookingPage, start: datetime, email: str, keep: Booking | None = None, *, db=None) -> tuple[dict | None, str]:
    slot = next((s for s in bookable(page, keep, db=db) if s["start"] == start), None)
    if slot is None:
        return None, "Dieser Termin ist leider nicht mehr frei. Bitte wählen Sie einen anderen."
    if keep is None:
        mine = [b for b in active_bookings(page) if b.email == email and b.starts_at >= utcnow()]
        if len(mine) >= page.max_per_person:
            return None, ("Sie haben bereits einen Termin gebucht. Über den Link in Ihrer Bestätigung können Sie "
                          "ihn verschieben oder absagen.")
    return slot, ""


def book(db, page: BookingPage, start: datetime, name: str, email: str, phone: str = "", note: str = "",
         user: User | None = None, invite: BookingInvite | None = None, bt=None, provider_id: int | None = None,
         answers: str = "") -> tuple[Booking | None, str]:
    """Termin buchen. Im erweiterten Umfang mit Terminart bt (und optional gewünschter Person); braucht die Art
    eine Bestätigung, ist der Termin zunächst „angefragt“ (Platz bleibt reserviert)."""
    if not settings.conferences_enabled and (bt.online if bt is not None else page.online):
        return None, "Online-Termine sind derzeit nicht verfügbar. Bitte kontaktieren Sie den Anbieter."
    # Serialize availability checks with calendar and organization mutations.
    # Without the lock two parallel requests could both reserve the final slot.
    from .leave import lock
    lock(db)
    if bt is not None:
        from . import btypes
        slot, error = btypes.check(db, page, bt, start, provider_id)
        if not error:
            mine = [b for b in active_bookings(page) if b.email == email and b.starts_at >= utcnow()]
            if len(mine) >= page.max_per_person:
                error = ("Sie haben bereits einen Termin gebucht. Über den Link in Ihrer Bestätigung können Sie "
                         "ihn verschieben oder absagen.")
    else:
        slot, error = check(page, start, email, db=db)
    if error:
        return None, error
    b = Booking(page_id=page.id, starts_at=slot["start"], ends_at=slot["end"], name=name, email=email, phone=phone,
                note=note, user_id=user.id if user else None, invite_id=invite.id if invite else None,
                token=new_link_token(), type_id=bt.id if bt else None,
                provider_id=slot.get("provider_id"), answers_json=answers,
                status="requested" if bt is not None and bt.approval else "booked")
    page.bookings.append(b)
    db.flush()
    db.refresh(b)
    if b.status == "requested":
        _send_guest(db, b, "booking_requested", "")
        _notify_owner(db, b, "Neue Anfrage – bitte bestätigen")
        return b, ""
    _meeting_for(db, b)
    _send_guest(db, b, "booking_confirm", "REQUEST")
    _notify_owner(db, b, "Neue Buchung")
    return b, ""


def confirm(db, b: Booking) -> None:
    """Angefragten Termin bestätigen: Bestätigung mit Kalendereintrag an den Gast."""
    if b.status != "requested":
        return
    if not settings.conferences_enabled and (b.type.online if b.type else b.page.online):
        from fastapi import HTTPException
        raise HTTPException(409, "Online-Termine sind derzeit nicht verfügbar.")
    b.status = "booked"
    b.sequence += 1
    _meeting_for(db, b)
    _send_guest(db, b, "booking_confirm", "REQUEST")
    _notify_owner(db, b, "Termin bestätigt")


def move(db, b: Booking, start: datetime) -> str:
    """Termin verschieben (Gast oder anbietende Person). Gibt eine Fehlermeldung oder ''."""
    from .leave import lock
    lock(db)
    if start == b.starts_at:
        return ""
    if b.type is not None:
        from . import btypes
        slot, error = btypes.check(db, b.page, b.type, start, keep=b)
    else:
        slot, error = check(b.page, start, b.email, keep=b, db=db)
    if error:
        return error
    old_label = label(b.starts_at, b.ends_at)
    old_start, old_end, old_responsible = b.starts_at, b.ends_at, responsible(b)
    b.starts_at, b.ends_at, b.sequence, b.reminded_at = slot["start"], slot["end"], b.sequence + 1, None
    if slot.get("provider_id"):
        b.provider_id = slot["provider_id"]
    if b.meeting_id:
        meeting = db.get(Meeting, b.meeting_id)
        if meeting:
            meeting.starts_at = b.starts_at
            meeting.ics_sequence = (meeting.ics_sequence or 0) + 1
    _send_guest(db, b, "booking_update", "REQUEST" if b.status == "booked" else "",
                {"vorher": old_label})
    notified = _notify_owner(db, b, "Termin verschoben", previous=old_label)
    if (b.status == "booked" and old_responsible is not None and old_responsible != responsible(b)
            and old_responsible.id not in notified):
        _notify_reassigned(db, b, old_responsible, old_start, old_end)
    return ""


def assignment_choices(db, booking: Booking) -> list[User]:
    """Alternatives for the exact existing time under the current booking rules."""
    from . import btypes

    if (booking.status not in ("booked", "requested") or booking.type is None
            or not booking.type.active or booking.meeting_id
            or booking.starts_at <= utcnow()):
        return []
    day = to_local(booking.starts_at).date()
    if day > to_local(utcnow()).date() + timedelta(days=730):
        return []
    same_time = next((
        slot for slot in btypes.slots(db, booking.page, booking.type, keep=booking, only_day=day)
        if slot["start"] == booking.starts_at and slot["end"] == booking.ends_at
    ), None)
    if same_time is None:
        return []
    current = responsible(booking)
    return [
        person for person in btypes.providers_for(db, booking.type)
        if person.id in same_time["providers"] and (current is None or person.id != current.id)
        and (not booking.type.online or person.can("video"))
    ]


def reassign(db, booking: Booking, provider_id: int) -> bool:
    """Assign the exact choice. Call under the normal booking mutation lock."""
    provider = next((p for p in assignment_choices(db, booking) if p.id == provider_id), None)
    if provider is None:
        return False
    previous = responsible(booking)
    booking.provider = provider
    booking.provider_id = provider.id
    booking.sequence += 1
    db.flush()
    notified = _notify_owner(db, booking, "Zuständigkeit geändert")
    if previous is not None and previous.id not in notified:
        _notify_reassigned(db, booking, previous, booking.starts_at, booking.ends_at)
    return True


def cancel(db, b: Booking, by: str, reason: str = "") -> None:
    if b.status not in ("booked", "requested"):
        return
    was_requested = b.status == "requested"
    b.status, b.cancelled_at, b.cancelled_by = "cancelled", utcnow(), by
    b.cancel_reason, b.sequence = reason[:1000], b.sequence + 1
    if was_requested and by != "guest":
        _send_guest(db, b, "booking_declined", "", {"grund": f"Begründung: {reason}" if reason else ""})
        _notify_owner(db, b, "Anfrage abgelehnt")
        return
    _send_guest(db, b, "booking_cancelled", "" if was_requested else "CANCEL", {
        "grund": f"Begründung: {reason}" if reason else "",
        "wer": "Sie haben" if by == "guest" else (f"{b.page.owner.name} hat" if b.page.owner else "Der Anbieter hat")})
    _notify_owner(db, b, "Absage", was_requested=was_requested)
    if b.meeting_id:
        meeting = db.get(Meeting, b.meeting_id)
        if meeting:
            for rec in meeting.recordings:
                rec.meeting_id = None
            db.delete(meeting)
        b.meeting_id = None


# --- Einladungen ------------------------------------------------------------------------

def invite(db, page: BookingPage, actor: User, user_ids: list[int], group_ids: list[int],
           guests: list[tuple[str, str]]) -> tuple[int, int]:
    """Personen persönlich einladen (z. B. Bewerber:innen). guests: [(E-Mail, Name)]."""
    cfg = get_settings(db)
    existing = {i.email for i in page.invites}
    targets = list(guests)
    if user_ids:
        targets += [(u.email, u.name) for u in db.scalars(select(User).where(User.id.in_(user_ids), User.active.is_(True)))]
    for g in db.scalars(select(Group).where(Group.id.in_(group_ids))) if group_ids else []:
        targets += [(u.email, u.name) for u in g.members if u.active]
    added = skipped = 0
    span = None
    for email, name in targets:
        if email in existing:
            skipped += 1
            continue
        existing.add(email)
        inv = BookingInvite(email=email, name=name or planning.name_from_email(email), token=new_link_token())
        page.invites.append(inv)
        db.flush()
        if span is None:
            span = _invitation_span(db, page)
        if _send_invite(db, inv, actor, "booking_invite", cfg, span):
            inv.invited_at = utcnow()
        added += 1
    return added, skipped


def _invitation_span(db, page: BookingPage) -> str:
    """One fresh availability snapshot per invitation batch."""
    days = group_by_day(free_slots(db, page))
    return f"{days[0]['full']} bis {days[-1]['full']}" if days else ""


def _send_invite(db, inv: BookingInvite, actor: User, key: str, cfg, span: str) -> bool:
    page = inv.page
    subject, body = mailtpl.render(db, key, {
        "name": inv.name, "titel": page.title, "beschreibung": page.description, "link": invite_link(inv),
        "absender": actor.name, "zeitraum": span, "dauer": f"{page.slot_minutes} Minuten",
        "ort": f"Ort: {page.location}" if page.location and not page.online else
        ("Das Gespräch findet als Videokonferenz statt; den Link erhalten Sie mit der Bestätigung." if page.online else "")},
        cfg)
    return notify.enqueue(db, inv.email, subject, body, key, cfg, reply_to=actor.email)


def booked_emails(page: BookingPage) -> set[str]:
    return {b.email for b in active_bookings(page)}


def remind_invites(db, page: BookingPage, actor: User) -> int:
    cfg = get_settings(db)
    done = booked_emails(page)
    count = 0
    span = None
    for inv in page.invites:
        if inv.email in done:
            continue
        if span is None:
            span = _invitation_span(db, page)
        if _send_invite(db, inv, actor, "booking_invite_reminder", cfg, span):
            inv.reminded_at = utcnow()
            count += 1
    return count


def parse_guests(text: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Gäste aus Freitext: je Zeile „Name <mail>“, „mail, Name“, „mail;Name“ oder nur die Adresse."""
    import re
    guests, bad, seen = [], [], set()
    for raw in re.split(r"[\n]+", text or ""):
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^(.*?)<([^>]+)>\s*$", line)
        if m:
            name, email = m.group(1).strip(" ,;\""), m.group(2).strip()
        else:
            parts = [p.strip() for p in re.split(r"[;,\t]", line) if p.strip()]
            email = next((p for p in parts if "@" in p), "")
            name = " ".join(p for p in parts if p != email)
            if not email:  # mehrere Adressen in einer Zeile ohne Namen
                bad.append(line)
                continue
            extra = [p for p in parts if "@" in p and p != email]
            for e in extra:
                if EMAIL_RE.match(e.lower()) and e.lower() not in seen:
                    seen.add(e.lower())
                    guests.append((e.lower(), ""))
        email = email.lower()
        if not EMAIL_RE.match(email):
            bad.append(line)
        elif email not in seen:
            seen.add(email)
            guests.append((email, name[:120]))
    return guests, bad


# --- Erinnerungen (Worker) und Export ------------------------------------------------------

def escalate_pending_requests(db, *, now: datetime | None = None) -> int:
    """Raise one action reminder to the active page owner for overdue requests.

    The notification intentionally contains no guest name, email, notes or
    access token. A recipient must authenticate to view booking details.
    The existing worker runs this under a shared organizational write lock.
    """
    from . import booking_integration
    now = now or utcnow()
    requested = db.scalars(select(Booking).where(
        Booking.status == "requested",
        Booking.escalated_at.is_(None),
        Booking.created_at < now,
        Booking.starts_at > now,
    )).all()
    cfg = get_settings(db)
    count = 0
    for item in requested:
        hours = booking_integration.escalation_hours(item.page)
        if not hours or item.created_at > now - timedelta(hours=hours):
            continue
        owner = item.page.owner
        if owner is None or not owner.active or not owner.email:
            continue
        link = f"{settings.portal_base_url}/bookings/{item.page.id}?status=requested"
        subject = f"Offene Terminanfrage prüfen – {item.page.title}"[:255]
        body = (
            f"Guten Tag {owner.name},\n\n"
            "eine Terminanfrage wartet seit mehr als "
            f"{hours} Stunden auf eine Entscheidung.\n\n"
            f"Buchungsseite: {item.page.title}\n"
            "Bitte prüfen Sie die Anfrage zeitnah oder weisen Sie die Bearbeitung "
            "einer zuständigen Person zu.\n\n"
            f"Anfragen in TAKT öffnen:\n{link}\n\n"
            "Aus Datenschutzgründen enthält diese Erinnerung keine Bürgerdaten.\n\n"
            + mailtpl.common_vars()["fusszeile"]
        )
        guard = {"type": "booking_escalation", "booking_id": item.id, "owner_id": owner.id}
        if notify.enqueue(db, owner.email, subject, body, "booking_escalation", cfg, guard=guard):
            item.escalated_at = now
            count += 1
    return count


def send_escalations() -> int:
    """Worker entry point; avoid write locks until a request is genuinely overdue."""
    from .booking_integration import escalation_hours
    from .leave import lock
    with SessionLocal() as db:
        now = utcnow()
        due = db.scalars(select(Booking).where(
            Booking.status == "requested",
            Booking.escalated_at.is_(None),
            Booking.created_at < now,
            Booking.starts_at > now,
        )).all()
        if not any(escalation_hours(b.page) and
                   b.created_at <= now - timedelta(hours=escalation_hours(b.page))
                   and b.page.owner is not None and b.page.owner.active for b in due):
            return 0
        lock(db)
        count = escalate_pending_requests(db, now=now)
        db.commit()
    return count


def send_reminders() -> int:
    now = utcnow()
    count = 0
    with SessionLocal() as db:
        due = db.scalars(select(Booking).where(Booking.status == "booked", Booking.reminded_at.is_(None),
                                               Booking.starts_at > now,
                                               Booking.starts_at <= now + timedelta(hours=72))).all()
        for b in due:
            hours = b.page.reminder_hours
            if not hours or b.starts_at - now > timedelta(hours=hours):
                continue
            # Kurzfristig gebuchte Termine nicht sofort wieder erinnern
            if b.created_at > b.starts_at - timedelta(hours=hours):
                b.reminded_at = now
                continue
            cfg = get_settings(db)
            subject, body = mailtpl.render(db, "booking_reminder", _values(db, b), cfg)
            notify.enqueue(db, b.email, subject, body, "booking_reminder", cfg)
            b.reminded_at = now
            count += 1
        db.commit()
    return count


# --- Terminliste: Filter und Export -------------------------------------------------------

STATUS_TEXT = {"booked": "gebucht", "requested": "angefragt", "cancelled": "abgesagt"}
STATUS_FILTERS = {"upcoming": "Anstehend", "requested": "Zu bestätigen", "past": "Vergangen", "cancelled": "Abgesagt",
                  "all": "Alle"}
SORTS = {"start": "Termin (früheste zuerst)", "-start": "Termin (späteste zuerst)", "name": "Name",
         "-created": "Zuletzt gebucht"}


def filter_bookings(page: BookingPage, status: str = "upcoming", date_from: str = "", date_to: str = "",
                    q: str = "", sort: str = "start") -> list[Booking]:
    now = utcnow()
    items = list(page.bookings)
    if status == "upcoming":
        items = [b for b in items if b.status in ("booked", "requested") and b.ends_at >= now]
    elif status == "requested":
        items = [b for b in items if b.status == "requested"]
    elif status == "past":
        items = [b for b in items if b.status == "booked" and b.ends_at < now]
    elif status == "cancelled":
        items = [b for b in items if b.status == "cancelled"]
    start = parse_local(f"{date_from}T00:00") if date_from else None
    end = parse_local(f"{date_to}T23:59:59") if date_to else None
    if start:
        items = [b for b in items if b.starts_at >= start]
    if end:
        items = [b for b in items if b.starts_at <= end]
    needle = (q or "").strip().lower()
    if needle:
        items = [b for b in items if needle in f"{b.name} {b.email} {b.phone} {b.note}".lower()]
    keys = {"start": lambda b: b.starts_at, "-start": lambda b: b.starts_at, "name": lambda b: b.name.lower(),
            "-created": lambda b: b.created_at}
    items.sort(key=keys.get(sort, keys["start"]), reverse=sort in ("-start", "-created"))
    return items


def answers(b: Booking) -> list[dict]:
    from . import btypes
    return btypes.answers_of(b)


def _answers_text(b: Booking) -> str:
    from . import btypes
    return btypes.answers_text(b)


def _row(b: Booking) -> dict:
    return {"id": b.id, "beginn": to_local(b.starts_at).isoformat(timespec="minutes"),
            "ende": to_local(b.ends_at).isoformat(timespec="minutes"), "name": b.name, "email": b.email,
            "telefon": b.phone or None, "nachricht": b.note or None,
            "status": STATUS_TEXT.get(b.status, "abgesagt"),
            "gebucht_am": to_local(b.created_at).isoformat(timespec="seconds"),
            "abgesagt_von": {"guest": "Gast", "owner": "Anbieter"}.get(b.cancelled_by) if b.status == "cancelled" else None,
            "absagegrund": b.cancel_reason or None,
            "terminart": b.type.name if b.type else None, "zustaendig": b.provider.name if b.provider else None,
            "angaben": {a["label"]: a["value"] for a in answers(b)} or None}


def to_csv(page: BookingPage, items: list[Booking] | None = None) -> str:
    items = page.bookings if items is None else items
    buf = io.StringIO()
    w = csvsafe.writer(buf, delimiter=";")
    w.writerow(["Datum", "Beginn", "Ende", "Name", "E-Mail", "Telefon", "Nachricht", "Status", "Gebucht am",
                "Abgesagt von", "Grund", "Terminart", "Zuständig", "Angaben"])
    for b in items:
        r = _row(b)
        w.writerow([to_local(b.starts_at).strftime("%d.%m.%Y"), to_local(b.starts_at).strftime("%H:%M"),
                    to_local(b.ends_at).strftime("%H:%M"), b.name, b.email, b.phone, b.note, r["status"],
                    to_local(b.created_at).strftime("%d.%m.%Y %H:%M"), r["abgesagt_von"] or "", b.cancel_reason,
                    r["terminart"] or "", r["zustaendig"] or "", _answers_text(b).replace("\n", " | ")])
    return "\ufeff" + buf.getvalue()


def to_json(page: BookingPage, items: list[Booking]) -> str:
    import json
    return json.dumps({"buchungsseite": {"id": page.id, "titel": page.title, "ort": page.location or None,
                                         "dauer_minuten": page.slot_minutes, "online": page.online,
                                         "exportiert": to_local(utcnow()).isoformat(timespec="seconds")},
                       "termine": [_row(b) for b in items]}, ensure_ascii=False, indent=2)


def to_markdown(page: BookingPage, items: list[Booking]) -> str:
    def cell(text) -> str:
        return str(text or "").replace("|", "\\|").replace("\n", " ").strip()
    lines = [f"# {cell(page.title)}", "", f"Stand: {to_local(utcnow()):%d.%m.%Y, %H:%M} Uhr · {len(items)} Termin(e)", "",
             "| Datum | Zeit | Name | E-Mail | Telefon | Nachricht | Status |", "|---|---|---|---|---|---|---|"]
    for b in items:
        s, e = to_local(b.starts_at), to_local(b.ends_at)
        lines.append(f"| {WEEKDAYS[s.weekday()]}, {s:%d.%m.%Y} | {s:%H:%M}–{e:%H:%M} | {cell(b.name)} | {cell(b.email)} | "
                     f"{cell(b.phone)} | {cell(b.note)} | {STATUS_TEXT.get(b.status, 'abgesagt')} |")
    return "\n".join(lines) + "\n"


def to_ics(page: BookingPage, items: list[Booking], name: str = "") -> str:
    """Authentifizierter Export der ausgewählten Termine mit Buchungsdetails."""
    events = []
    for b in items:
        text = ics.build(method="PUBLISH", uid=_uid(b), sequence=b.sequence, start=b.starts_at,
                         minutes=int((b.ends_at - b.starts_at).total_seconds() // 60),
                         title=f"{page.title}: {b.name}" + {"booked": "", "requested": " (angefragt)"}.get(b.status, " (abgesagt)"),
                         description="\n".join(x for x in (f"{b.name} <{b.email}>", f"Tel. {b.phone}" if b.phone else "",
                                                           b.note) if x),
                         location=page.location, url=f"{settings.portal_base_url}/bookings/{page.id}", organizer=None,
                         attendees=[], cancelled=b.status == "cancelled", alarm_minutes=15)
        lines = text.split("\r\n")
        start, end = lines.index("BEGIN:VEVENT"), lines.index("END:VEVENT")
        events += lines[start:end + 1]
    head = ["BEGIN:VCALENDAR", f"PRODID:{ics.PRODID}", "VERSION:2.0", "CALSCALE:GREGORIAN", "METHOD:PUBLISH",
            f"X-WR-CALNAME:{name or page.title}", "X-PUBLISHED-TTL:PT15M", "REFRESH-INTERVAL;VALUE=DURATION:PT15M"]
    return "\r\n".join(head + events + ["END:VCALENDAR"]) + "\r\n"


def subscription_ics(items: list[Booking]) -> bytes:
    """External feed: only time, permitted label and stable event metadata."""
    from .booking_integration import external_calendar_title

    return ics.feed(
        ({
            "uid": _uid(b),
            "sequence": b.sequence,
            "dtstamp": b.created_at.replace(tzinfo=timezone.utc),
            "dtstart": b.starts_at.replace(tzinfo=timezone.utc),
            "dtend": b.ends_at.replace(tzinfo=timezone.utc),
            "summary": external_calendar_title(b, channel="ics"),
            "status": "CONFIRMED",
            "transp": "OPAQUE",
            "class": "PRIVATE",
        } for b in items),
        "Bürgertermine",
        refresh=timedelta(minutes=15),
        method="PUBLISH",
    )


def feed_link(page: BookingPage) -> str:
    return f"{links.base('bookings')}/b/feed/{page.feed_token}.ics" if page.feed_token else ""


def calendar_events(page: BookingPage) -> list[dict]:
    """Daten für den Kalender der anbietenden Person (FullCalendar)."""
    events = [{"id": f"w{w.id}", "start": to_local(w.starts_at).isoformat(), "end": to_local(w.ends_at).isoformat(),
               "display": "background", "classNames": ["bk-window"], "extendedProps": {"kind": "window", "wid": w.id}}
              for w in page.windows]
    for b in active_bookings(page):
        events.append({"id": f"b{b.id}", "title": b.name, "start": to_local(b.starts_at).isoformat(),
                       "end": to_local(b.ends_at).isoformat(), "classNames": ["bk-booking"],
                       "extendedProps": {"kind": "booking", "bid": b.id}})
    return events


def horizon_ok(start: datetime) -> bool:
    return utcnow() - timedelta(days=1) <= start <= utcnow() + timedelta(days=HORIZON_DAYS)
