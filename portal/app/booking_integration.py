"""Central, fail-closed integration rules for appointment booking and calendar sources.

There is no shadow appointment calendar: booking rows stay canonical. Personal free
calendars and directly-owned meetings are used only as busy-time sources when a
booking page explicitly enables conflict checking.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select

from .db import LOCAL_TZ, to_local

log = logging.getLogger(__name__)
PRIVACY = ("inherit", "restricted", "busy")
SCOPES = ("personal", "meetings")


def options(page) -> dict:
    try:
        raw = json.loads(page.integration_json or "{}")
    except (ValueError, TypeError):
        raw = {}
    return raw if isinstance(raw, dict) else {}


def configured(page, flag: str, default=False) -> bool:
    value = options(page).get(flag, default)
    return value is True


# Only informational messages to the page owner can be reduced; directly assigned
# providers always receive operational booking events. Guest messages never use
# this policy.
OWNER_MAIL_EVENTS = {
    "new": "Neue verbindliche Buchung",
    "request": "Neue Anfrage zur Bestätigung",
    "confirm": "Anfrage bestätigt",
    "move": "Terminverschiebung",
    "reassign": "Zuständigkeit geändert",
    "cancel": "Absage eines Termins",
    "decline": "Anfrage abgelehnt",
}
_EVENT_BY_LABEL = {
    "Neue Buchung": "new",
    "Neue Anfrage – bitte bestätigen": "request",
    "Termin bestätigt": "confirm",
    "Termin verschoben": "move",
    "Zuständigkeit geändert": "reassign",
    "Absage": "cancel",
    "Anfrage abgelehnt": "decline",
}


def owner_mail_enabled(page, event: str) -> bool:
    """Legacy settings remain authoritative unless a per-event override exists."""
    if not page.notify_owner:
        return False
    rule = options(page).get("owner_mail_events")
    if not isinstance(rule, list):
        return True
    key = _EVENT_BY_LABEL.get(event)
    return key is None or key in rule


def staff_attachment_enabled(page, user) -> bool:
    """The creator's confirmation mail always includes the appointment.
    
    For additional assigned staff the optional setting defaults to on for
    new and existing pages. An explicit opt-out applies to those staff only.
    """
    if user is not None and user.id == page.owner_id:
        return True
    return options(page).get("staff_calendar_attachment", True) is not False


def escalation_hours(page) -> int:
    """An overdue pending request can escalate once, disabled by default."""
    try:
        value = int(options(page).get("request_escalation_hours", 0))
    except (ValueError, TypeError, OverflowError):
        return 0
    return value if 1 <= value <= 168 else 0


def calendar_visibility(booking, *, channel="web", can_edit=False, responsible=False) -> str:
    """Whether an event may expose the guest's name in a given calendar channel.

    An event may be visible as occupied without granting booking-record access.
    External feeds are always busy-only, even for the owning employee, by default.
    """
    opts = options(booking.page)
    level = booking.type.privacy_mode if booking.type else "inherit"
    if channel in ("ics", "caldav"):
        return ("type" if opts.get("external_calendar") == "type"
                and level not in ("busy", "restricted") else "busy")
    if level == "busy" or opts.get("calendar_privacy") == "busy":
        return "busy"
    if level == "restricted" or opts.get("calendar_privacy") == "assigned":
        return "detail" if responsible else "busy"
    return "detail" if can_edit or responsible else "busy"


EXTERNAL_BUSY_TITLE = "Bürgertermin (belegt)"


def external_calendar_title(booking, *, channel):
    if booking.type is not None and calendar_visibility(booking, channel=channel) == "type":
        return "Bürgertermin: " + booking.type.name
    return EXTERNAL_BUSY_TITLE


def subscription_busy_only(data):
    """External clients may reduce the information allowed by the booking page."""
    from fastapi import HTTPException

    choice = data.get("booking_privacy", "busy")
    if choice not in ("busy", "permitted_type"):
        raise HTTPException(422, "Ungültige Datenschutz-Einstellung für Bürgertermine.")
    return choice == "busy"


def _utc(value):
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime.combine(value, time(), tzinfo=LOCAL_TZ)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=LOCAL_TZ)
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    raise ValueError("Ungültige Kalenderzeit")


def conflict_calendars(db, owner, ids=None):
    """Eligible free calendars; public information calendars are never used."""
    from . import calendars
    from .calendar_models import Calendar, CalendarGrant
    from .db import GroupMember

    if not owner or not owner.active or ids == []:
        return []
    query = select(Calendar).where(Calendar.source == "free", Calendar.visibility != "public")
    if ids is not None:
        query = query.where(Calendar.id.in_(ids))
    if owner.is_admin:
        # Administrative visibility alone is not consent to use another
        # person's private schedule as a public booking availability signal.
        groups = select(GroupMember.group_id).where(GroupMember.user_id == owner.id)
        delegated = select(CalendarGrant.calendar_id).where(
            CalendarGrant.can_write.is_(True),
            (CalendarGrant.user_id == owner.id) | CalendarGrant.group_id.in_(groups),
        )
        query = query.where(
            (Calendar.visibility != "private") | (Calendar.owner_id == owner.id)
            | Calendar.id.in_(delegated)
        )
    return [
        cal for cal in db.scalars(query.order_by(Calendar.title, Calendar.id))
        if calendars.access(db, owner, cal, write=True)
    ]


def conflict_calendar_ids(page):
    raw = options(page).get("conflict_calendar_ids", [])
    if not isinstance(raw, list):
        return []
    return list(dict.fromkeys(i for i in raw[:40] if type(i) is int and i > 0))


def conflict_policy(db, page):
    """Resolve the current selections once for a batch of booking providers."""
    from .db import User

    opts = options(page)
    if opts.get("calendar_conflicts") is not True:
        return None
    scopes = opts.get("conflict_sources", list(SCOPES))
    if not isinstance(scopes, list):
        scopes = list(SCOPES)
    ids = conflict_calendar_ids(page)
    selected = conflict_calendars(db, db.get(User, page.owner_id), ids) if ids and page.owner_id else []
    return {"scopes": scopes, "explicit_calendars": selected}


def page_busy(db, page, user_id, start, end, *, keep=None):
    policy = conflict_policy(db, page) if user_id else None
    if policy is None:
        return []
    return internal_busy(
        db, user_id, start, end, **policy,
        exclude_meeting_id=keep.meeting_id if keep else None,
    )


def internal_busy(db, user_id: int, start: datetime, end: datetime, *, scopes=None, explicit_calendars=(), exclude_meeting_id=None):
    """Relevant occupied intervals (UTC, naive), without copying personal event data.

    By default only own private calendars count. Explicit selections are limited
    to readable calendars and events. Transparent/cancelled events do not block.
    Recurrence expansion is bounded to 180-day chunks as required by the calendar core.
    """
    from . import calendars
    from .calendar_models import Calendar, CalendarEvent
    from .calendar_recurrence import occurrences
    from .db import Meeting, User

    selected = set(SCOPES if scopes is None else (key for key in SCOPES if key in scopes))
    busy = []
    if start >= end or not (selected or explicit_calendars):
        return busy

    if "meetings" in selected:
        meetings = db.scalars(
            select(Meeting).where(Meeting.owner_id == user_id,
                                  Meeting.starts_at.is_not(None),
                                  Meeting.starts_at < end,
                                  Meeting.cancelled_at.is_(None))
        ).all()
        for row in meetings:
            if row.id == exclude_meeting_id:
                continue
            finish = row.starts_at + timedelta(minutes=row.duration_minutes or 0)
            if finish > start:
                busy.append((row.starts_at, finish))

    personal_ids = set(db.scalars(select(Calendar.id).where(
        Calendar.owner_id == user_id, Calendar.source == "free",
        Calendar.visibility == "private",
    ))) if "personal" in selected else set()
    explicit = {}
    actor = db.get(User, user_id) if explicit_calendars else None
    if actor is not None and actor.active:
        explicit = {cal.id: cal for cal in explicit_calendars if calendars.access(db, actor, cal)}
    ids = personal_ids | explicit.keys()
    if not ids:
        return busy
    events = [
        event for event in db.scalars(select(CalendarEvent).where(CalendarEvent.calendar_id.in_(ids)))
        if event.calendar_id in personal_ids
        or calendars.event_access(db, actor, explicit[event.calendar_id], event)
    ]
    cursor = start.replace(tzinfo=timezone.utc)
    stop = end.replace(tzinfo=timezone.utc)
    while cursor < stop:
        cut = min(cursor + timedelta(days=180), stop)
        for event in events:
            try:
                # Suppress transparent and cancelled VEVENTs, including user-created
                # import sources; a free informational event is not a busy slot.
                if event.ical_data:
                    from icalendar import Calendar as ICalendar
                    parsed = ICalendar.from_ical(event.ical_data)
                    master = next(iter(parsed.walk("VEVENT")), None)
                    if master and (str(master.get("TRANSP", "OPAQUE")).upper() == "TRANSPARENT"
                                   or str(master.get("STATUS", "")).upper() == "CANCELLED"):
                        continue
                for occurrence in occurrences(event, cursor, cut):
                    a, b = _utc(datetime.fromisoformat(occurrence["start"]) if not occurrence["allDay"] else
                                date.fromisoformat(occurrence["start"][:10])), \
                           _utc(datetime.fromisoformat(occurrence["end"]) if not occurrence["allDay"] else
                                date.fromisoformat(occurrence["end"][:10]))
                    if a < end and b > start:
                        busy.append((a, b))
            except (ValueError, TypeError, KeyError, StopIteration) as exc:
                # A broken entry must never lead to an unsafe bookable slot.
                log.warning("Kalendereintrag %s für Verfügbarkeit unlesbar: %s", event.id, exc)
                busy.append((start, end))
        cursor = cut
    return busy


def conflicts(db, page, user_id: int | None, start: datetime, end: datetime, *, keep=None) -> bool:
    # The meeting created for the booking being moved must not conflict with itself.
    return any(a < end and start < b for a, b in page_busy(
        db, page, user_id, start, end, keep=keep,
    ))
