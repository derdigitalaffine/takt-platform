"""Regression: booking notifications, privacy projections and cross-calendar availability."""
import json
import secrets
from datetime import datetime, date, time, timedelta, timezone

from sqlalchemy import select

from app import booking_integration, bookings, calendar_sources, notify
from app.calendar_models import Calendar, CalendarEvent
from app.db import Booking, BookingPage, BookingType, BookingWindow, get_settings, to_local, utcnow
from conftest import csrf_of, login, settings
from test_native_tasks import task_people


def _range():
    a = datetime(2026, 11, 1, tzinfo=timezone.utc)
    b = datetime(2027, 6, 1, tzinfo=timezone.utc)
    return a, b


def test_assigned_booking_visible_only_to_staff_and_external_feeds_anonymous(db, task_people):
    from icalendar import Calendar as ICalendar
    from app.calendar_sources import dav_objects

    owner, provider, stranger = task_people[:3]
    previous = get_settings(db)
    settings(module_bookings="1", module_calendars="1")
    token = secrets.token_hex(12)
    page = BookingPage(owner_id=owner.id, title="Bürgerbüro", public_token=token)
    db.add(page)
    db.flush()
    bt = BookingType(page_id=page.id, name="Bauberatung", privacy_mode="inherit")
    db.add(bt)
    db.flush()
    booking = Booking(page_id=page.id, type_id=bt.id, provider_id=provider.id,
                      starts_at=datetime(2027, 1, 5, 9),
                      ends_at=datetime(2027, 1, 5, 10),
                      name="Erika Vertraulich", email="private@example.org",
                      token=secrets.token_hex(18), status="requested")
    db.add(booking)
    db.commit()
    start, end = _range()
    try:
        mine = calendar_sources.project(db, provider, "bookings", start, end)
        assert len(mine) == 1 and "Erika Vertraulich" in mine[0]["title"]
        assert mine[0]["extendedProps"]["status"] == "requested"
        assert mine[0]["extendedProps"]["url"] == f"/kalender/buchungen/{booking.id}"
        assert calendar_sources.project(db, stranger, "bookings", start, end) == []

        c = login(provider.email, "task-passwort-123")
        detail = c.get(f"/kalender/buchungen/{booking.id}")
        assert detail.status_code == 200 and "Erika Vertraulich" in detail.text
        assert "Anfrage bestätigen" in detail.text
        not_allowed = login(stranger.email, "task-passwort-123")
        assert not_allowed.get(f"/kalender/buchungen/{booking.id}").status_code == 404

        external = calendar_sources.project(db, provider, "bookings", start, end, channel="caldav")
        assert external[0]["title"] == "Bürgertermin (belegt)"
        feed = calendar_sources.to_ics(external, "Buchungen")
        assert "private@example.org" not in feed
        assert "Erika Vertraulich" not in feed
        assert "TENTATIVE" in feed
        assert "/b/m/" not in feed
        event = ICalendar.from_ical(feed).walk("VEVENT")[0]
        assert int(event["SEQUENCE"]) == 0
        source = Calendar(owner_id=provider.id, source="bookings", title="Bürgertermine")
        [before] = dav_objects(db, provider, source).items()

        confirmed = c.post(f"/kalender/buchungen/{booking.id}/bestaetigen",
                           data={"csrf": csrf_of(detail.text)}, follow_redirects=False)
        assert confirmed.status_code == 303
        db.refresh(booking)
        assert booking.status == "booked"
        assert booking.sequence == 1
        updated_feed = calendar_sources.to_ics(
            calendar_sources.project(db, provider, "bookings", start, end, channel="ics"),
            "Buchungen",
        )
        updated = ICalendar.from_ical(updated_feed).walk("VEVENT")[0]
        assert str(updated["UID"]) == str(event["UID"])
        assert str(updated["STATUS"]) == "CONFIRMED" and int(updated["SEQUENCE"]) == 1
        [after] = dav_objects(db, provider, source).items()
        assert before[0] == after[0] and before[1][1] != after[1][1]

        bt.privacy_mode = "busy"
        db.commit()
        mine = calendar_sources.project(db, provider, "bookings", start, end)
        assert mine[0]["title"].endswith("Bürgertermin (belegt)")
        assert "Erika Vertraulich" not in mine[0]["title"]

        booking.status = "cancelled"
        db.commit()
        assert not calendar_sources.project(db, provider, "bookings", start, end)
    finally:
        db.delete(booking)
        db.delete(bt)
        db.delete(page)
        db.commit()
        settings(module_bookings=previous.get("module_bookings", "1"),
                 module_calendars=previous.get("module_calendars", "0"))


def test_opt_in_private_calendar_prevents_simple_double_booking(db, task_people):
    owner = task_people[0]
    token = secrets.token_hex(12)
    local_day = to_local(utcnow()).date() + timedelta(days=8)
    begin = bookings.to_utc(datetime.combine(local_day, time(9)))
    end = begin + timedelta(hours=2)
    page = BookingPage(owner_id=owner.id, title="Konfliktprüfung", public_token=token,
                       min_notice_hours=0, slot_minutes=30,
                       integration_json=json.dumps({"calendar_conflicts": True,
                                                    "conflict_sources": ["personal"]}))
    db.add(page)
    db.flush()
    db.add(BookingWindow(page_id=page.id, starts_at=begin, ends_at=end))
    personal = Calendar(owner_id=owner.id, title="Mein Kalender", source="free", visibility="private")
    db.add(personal)
    db.flush()
    busy_start = begin + timedelta(minutes=30)
    busy_end = busy_start + timedelta(minutes=30)
    event = CalendarEvent(
        calendar_id=personal.id, uid=secrets.token_hex(12),
        title="Vertrauliche persönliche Besprechung",
        starts_at=busy_start.replace(tzinfo=timezone.utc).isoformat(),
        ends_at=busy_end.replace(tzinfo=timezone.utc).isoformat(),
    )
    db.add(event)
    db.commit()
    try:
        starts = [s["start"] for s in bookings.bookable(page, db=db)]
        assert starts == [begin, begin + timedelta(hours=1), begin + timedelta(minutes=90)]
        slot, error = bookings.check(page, busy_start, "a@example.org", db=db)
        assert slot is None and "nicht mehr frei" in error

        event.ical_data = ""  # no recurrence, normal opaque event
        page.integration_json = json.dumps({"calendar_conflicts": False})
        db.commit()
        assert len(bookings.bookable(page, db=db)) == 4
    finally:
        db.delete(event)
        db.delete(personal)
        db.delete(page)
        db.commit()


def test_booking_html_mail_styled_and_user_data_escaped():
    cfg = {"mail_from": "portal@example.org", "smtp_host": "smtp.example.org",
           "ui_mail_frame": "1"}
    msg = notify._build(
        cfg, "gast@example.org", "Termin bestätigt",
        "Guten Tag Erika,\n\nIhr Termin ist bestätigt.\n\n"
        "TERMINÜBERSICHT\nAnliegen: Bauberatung\nDatum: 17.11.2026\nUhrzeit: 10:00–10:45 Uhr\n"
        "Ort: <img src=x onerror=alert(1)>\n\n"
        "Termin ansehen:\nhttps://portal.example.org/b/m/private\n\nViele Grüße",
        kind="booking_confirm")
    html = next(p for p in msg.walk() if p.get_content_type() == "text/html").get_content()
    text = next(p for p in msg.walk() if p.get_content_type() == "text/plain").get_content()
    assert "Termin bestätigt" in html and "Bauberatung" in html
    assert '<table role="presentation"' in html
    assert 'href="https://portal.example.org/b/m/private"' in html
    assert "<img src=x onerror=" not in html
    assert "&lt;img src=x" in html
    assert "TERMINÜBERSICHT" in text


def test_external_booking_and_linked_meeting_feeds_never_emit_guest_details(db, task_people):
    import base64
    import hashlib

    from icalendar import Calendar as ICalendar
    from app import calendar_devices
    from app.calendar_models import CalendarFeed
    from app.db import Invitee, Meeting
    from conftest import client

    owner, attendee = task_people[:2]
    previous = get_settings(db)
    settings(module_bookings="1", module_calendars="1")
    owner.permissions = "tasks,video,bookings"
    start = utcnow().replace(microsecond=0) + timedelta(days=2)
    end = start + timedelta(minutes=45)
    secret_feed = secrets.token_urlsafe(24)
    page = BookingPage(
        owner_id=owner.id, title="Vertraulicher Seitentitel", location="Interner Ort",
        public_token=secrets.token_urlsafe(24), feed_token=secret_feed,
    )
    meeting = Meeting(
        owner_id=owner.id, title="Erika Vertraulich in der Sprechstunde",
        room=secrets.token_hex(12), starts_at=start, duration_minutes=45,
    )
    meeting_cal = Calendar(owner_id=attendee.id, source="meetings", title="Besprechungen")
    db.add_all([page, meeting, meeting_cal])
    db.flush()
    kind = BookingType(page_id=page.id, name="Bauberatung", privacy_mode="inherit")
    invite = Invitee(meeting_id=meeting.id, email=attendee.email, join_token=secrets.token_hex(16))
    link = secrets.token_urlsafe(32)
    user_feed = CalendarFeed(
        user_id=attendee.id, calendar_id=meeting_cal.id, name="Privater Test",
        token_hash=hashlib.sha256(link.encode()).hexdigest(),
    )
    db.add_all([kind, invite, user_feed])
    db.flush()
    booking = Booking(
        page_id=page.id, type_id=kind.id, meeting_id=meeting.id,
        starts_at=start, ends_at=end, name="Erika Vertraulich", email="gast@example.org",
        phone="123-Testtelefon", note="Sensible Bemerkung", token=secrets.token_urlsafe(24),
        status="booked",
    )
    db.add(booking)
    db.commit()
    device, password = calendar_devices.create(db, attendee, "Testgerät", [(meeting_cal.id, False)])
    db.commit()

    browser = client()
    page_url = f"/b/feed/{secret_feed}.ics"
    user_url = f"/kalender/abos/{link}.ics"
    dav_url = f"/caldav/calendars/{meeting_cal.id}/"
    dav_headers = {"Authorization": "Basic " + base64.b64encode(
        (device.username + ":" + password).encode()
    ).decode()}
    boundaries = (start.replace(tzinfo=timezone.utc) - timedelta(days=1),
                  end.replace(tzinfo=timezone.utc) + timedelta(days=1))

    def event(url, headers=None, label="Bürgertermin (belegt)"):
        response = browser.get(url, headers=headers)
        assert response.status_code == 200, response.text
        assert "no-store" in response.headers["cache-control"]
        for private in (booking.name, booking.email, booking.phone, booking.note,
                        page.title, page.location, invite.join_token, booking.token):
            assert private not in response.text
        matches = ICalendar.from_ical(response.content).walk("VEVENT")
        assert len(matches) == 1
        entry = matches[0]
        assert str(entry["SUMMARY"]) == label
        assert entry.decoded("DTSTART") == start.replace(tzinfo=timezone.utc)
        assert entry.decoded("DTEND") == end.replace(tzinfo=timezone.utc)
        assert not any(key in entry for key in ("URL", "LOCATION", "ATTENDEE", "ORGANIZER"))
        return entry

    try:
        # The invited attendee can still find the meeting internally, but the
        # linked meeting cannot bypass the booking privacy policy in ICS/CalDAV.
        assert calendar_sources.project(db, attendee, "meetings", *boundaries)[0]["title"] == meeting.title
        assert not calendar_sources.project(db, attendee, "bookings", *boundaries)
        event(user_url)
        event(dav_url, dav_headers)

        # The owner sees the booking only once when both sources are enabled.
        for channel in ("web", "ics", "caldav"):
            assert not calendar_sources.project(db, owner, "meetings", *boundaries, channel=channel)
            assert len(calendar_sources.project(db, owner, "bookings", *boundaries, channel=channel)) == 1
        settings(module_bookings="0")
        fallback = calendar_sources.project(db, owner, "meetings", *boundaries, channel="ics")
        assert [row["title"] for row in fallback] == ["Bürgertermin (belegt)"]
        settings(module_bookings="1")

        entry = event(page_url)
        original_uid = str(entry["UID"])
        assert original_uid == bookings._uid(booking)
        export_url = f"/bookings/{page.id}/export.ics"
        authenticated = login(owner.email, "task-passwort-123").get(export_url)
        assert authenticated.status_code == 200
        assert booking.name in authenticated.text and booking.email in authenticated.text
        assert login(attendee.email, "task-passwort-123").get(export_url).status_code == 404

        page.integration_json = json.dumps({"external_calendar": "type"})
        booking.sequence += 1
        db.commit()
        changed = event(page_url, label="Bürgertermin: Bauberatung")
        assert str(changed["UID"]) == original_uid and int(changed["SEQUENCE"]) == 1
        event(user_url)
        kind.privacy_mode = "restricted"
        db.commit()
        event(page_url)

        page.feed_token = secrets.token_urlsafe(24)
        user_feed.revoked = True
        device.revoked = True
        db.commit()
        assert browser.get(page_url).status_code == 404
        assert browser.get(user_url).status_code == 404
        assert browser.get(dav_url, headers=dav_headers).status_code == 401
    finally:
        db.delete(user_feed)
        db.delete(device)
        db.delete(booking)
        db.flush()
        db.expire(page, ["bookings"])
        db.delete(meeting_cal)
        db.delete(kind)
        db.delete(meeting)
        db.delete(page)
        db.commit()
        settings(module_bookings=previous.get("module_bookings", "1"),
                 module_calendars=previous.get("module_calendars", "0"))


def test_explicit_conflict_calendars_recheck_access_and_do_not_block_by_default(db, task_people):
    from app import btypes
    from app.calendar_models import CalendarGrant
    from app.db import BookingHours

    page_owner, staff, calendar_owner = task_people[:3]
    previous = get_settings(db)
    settings(module_bookings="1", module_calendars="1")
    page_owner.permissions = "tasks,bookings"
    staff.permissions = "tasks,bookings"
    day = to_local(utcnow()).date() + timedelta(days=3)
    begin = bookings.to_utc(datetime.combine(day, time(9)))
    end = begin + timedelta(hours=1)
    page = BookingPage(
        owner_id=page_owner.id, title="Team-Sprechstunde", public_token=secrets.token_urlsafe(24),
        slot_minutes=30, min_notice_hours=0, step_minutes=30, holidays_closed=False,
        integration_json=json.dumps({"calendar_conflicts": True, "conflict_sources": []}),
    )
    shared = Calendar(owner_id=calendar_owner.id, title="Team-Belegung")
    info = Calendar(owner_id=page_owner.id, title="Öffentliche Information", visibility="public")
    hidden = Calendar(owner_id=calendar_owner.id, title="Nicht freigegebener Kalender")
    db.add_all([page, shared, info, hidden])
    db.flush()
    grant_owner = CalendarGrant(calendar_id=shared.id, user_id=page_owner.id, can_write=True)
    grant_staff = CalendarGrant(calendar_id=shared.id, user_id=staff.id)
    previous_options = page.integration_json
    selected_key = "conflict_calendar_ids"
    bt = BookingType(page_id=page.id, name="Beratung", duration_minutes=30, min_notice_hours=0)
    bt.providers = [staff]
    db.add_all([
        grant_owner, grant_staff, bt,
        BookingWindow(page_id=page.id, starts_at=begin, ends_at=end),
        BookingHours(page_id=page.id, user_id=staff.id, weekday=day.weekday(), start="09:00", end="10:00"),
    ])
    for cal in (shared, info, hidden):
        db.add(CalendarEvent(
            calendar_id=cal.id, uid=secrets.token_hex(12), title="Interner Termintext",
            starts_at=begin.replace(tzinfo=timezone.utc).isoformat(),
            ends_at=(begin + timedelta(minutes=30)).replace(tzinfo=timezone.utc).isoformat(),
        ))
    db.commit()

    def simple():
        return [s["start"] for s in bookings.bookable(page, db=db)]

    def extended():
        return [s["start"] for s in btypes.slots(db, page, bt, until=day) if to_local(s["start"]).date() == day]

    try:
        later = begin + timedelta(minutes=30)
        assert simple() == extended() == [begin, later]
        user = login(page_owner.email, "task-passwort-123")
        url = f"/bookings/{page.id}/settings"
        form = user.get(url)
        assert form.status_code == 200 and shared.title in form.text
        assert info.title not in form.text and hidden.title not in form.text

        def save(cal):
            return user.post(url, data={
                "csrf": csrf_of(form.text), "integration_form": "1",
                "title": page.title, "calendar_conflicts": "1", "slot_minutes": "30",
                "min_notice_hours": "0", "conflict_calendar_selection": "1",
                selected_key: str(cal.id),
            })

        assert save(info).status_code == 403
        assert save(hidden).status_code == 403
        db.refresh(page)
        assert page.integration_json == previous_options
        assert save(shared).status_code == 303
        db.refresh(page)
        assert booking_integration.conflict_calendar_ids(page) == [shared.id]
        assert simple() == extended() == [later]
        assert bookings.check(page, begin, "test@example.org", db=db)[0] is None

        # Removing the routed person's access unblocks only that person's schedule.
        db.delete(grant_staff)
        db.commit()
        assert extended() == [begin, later]
        assert simple() == [later]
        # Removing edit access from the page owner revokes the selection live.
        grant_owner.can_write = False
        db.commit()
        assert simple() == extended() == [begin, later]
    finally:
        db.delete(page)
        for cal in (shared, info, hidden):
            db.delete(cal)
        db.commit()
        settings(module_bookings=previous.get("module_bookings", "1"),
                 module_calendars=previous.get("module_calendars", "0"))


def test_subscription_privacy_is_per_link_and_device_and_cannot_override_page_rights(db, task_people):
    import base64
    import plistlib
    import re

    from icalendar import Calendar as ICalendar
    from app.calendar_models import CalendarDevice, CalendarFeed
    from conftest import client

    owner, other = task_people[:2]
    previous = get_settings(db)
    settings(module_bookings="1", module_calendars="1")
    page = BookingPage(
        owner_id=owner.id, title="Sprechstunde", public_token=secrets.token_urlsafe(24),
        integration_json=json.dumps({"external_calendar": "type"}),
    )
    cal = Calendar(owner_id=owner.id, source="bookings", title="Terminbuchungen")
    db.add_all([page, cal])
    db.flush()
    kind = BookingType(page_id=page.id, name="Beratung", privacy_mode="inherit")
    db.add(kind)
    db.flush()
    start = utcnow().replace(microsecond=0) + timedelta(days=1)
    booking = Booking(
        page_id=page.id, type_id=kind.id, starts_at=start, ends_at=start + timedelta(minutes=45),
        name="Nicht in Abos", email="gast@example.org", token=secrets.token_urlsafe(24), status="booked",
    )
    db.add(booking)
    db.commit()

    owner_ui = login(owner.email, "task-passwort-123")
    other_ui = login(other.email, "task-passwort-123")
    anon = client()
    feeds_url, devices_url = "/kalender/abos", "/kalender/geraete"
    busy, permitted = "Bürgertermin (belegt)", "Bürgertermin: Beratung"
    object_name = base64.urlsafe_b64encode(f"bookings:{booking.id}".encode()).decode().rstrip("=")
    dav_root = f"/caldav/calendars/{cal.id}/"
    dav_item = f"{dav_root}{object_name}.ics"

    def csrf_for(c, url):
        response = c.get(url)
        assert response.status_code == 200
        return csrf_of(response.text)

    def label(response):
        assert response.status_code == 200, response.text
        assert booking.name not in response.text and booking.email not in response.text
        events = ICalendar.from_ical(response.content).walk("VEVENT")
        assert len(events) == 1
        return str(events[0]["SUMMARY"]), str(events[0]["UID"])

    def create_feed(name, **kwargs):
        response = owner_ui.post(feeds_url, data={
            "csrf": csrf_for(owner_ui, feeds_url), "name": name, "calendar_id": cal.id, **kwargs,
        })
        assert response.status_code == 200
        token_url = re.search(r"/kalender/abos/[A-Za-z0-9_-]{43}\.ics", response.text).group()
        row = db.scalar(select(CalendarFeed).where(CalendarFeed.name == name))
        return token_url, f"{feeds_url}/{row.id}/datenschutz"

    def create_device(name, **kwargs):
        response = owner_ui.post(devices_url, data={
            "csrf": csrf_for(owner_ui, devices_url), "name": name, "platform": "ios",
            "calendars": cal.id, **kwargs,
        })
        assert response.status_code == 200
        account = plistlib.loads(response.content)["PayloadContent"][0]
        username, password = account["CalDAVUsername"], account["CalDAVPassword"]
        row = db.scalar(select(CalendarDevice).where(CalendarDevice.username == username))
        auth = {"Authorization": "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()}
        return auth, f"{devices_url}/{row.id}/datenschutz"

    def update(c, index, url, privacy):
        return c.post(url, data={"csrf": csrf_for(c, index), "booking_privacy": privacy}).status_code

    try:
        feed_a, set_a = create_feed("Standard-Privatsphäre")
        feed_b, set_b = create_feed("Freigegebene Terminart", booking_privacy="permitted_type")
        auth_a, set_da = create_device("Gerät ohne Titel")
        auth_b, set_db = create_device("Gerät mit Titel", booking_privacy="permitted_type")
        assert label(anon.get(feed_a))[0] == busy
        assert label(anon.get(feed_b))[0] == permitted
        assert label(anon.get(dav_root, headers=auth_a))[0] == busy
        original = anon.get(dav_item, headers=auth_b)
        assert label(original)[0] == permitted

        assert update(other_ui, feeds_url, set_b, "busy") == 404
        assert update(other_ui, devices_url, set_db, "busy") == 404
        assert update(owner_ui, feeds_url, set_a, "full") == 422
        assert update(owner_ui, devices_url, set_da, "full") == 422
        assert update(owner_ui, feeds_url, set_b, "busy") == 303
        assert update(owner_ui, devices_url, set_db, "busy") == 303
        changed = anon.get(dav_item, headers={**auth_b, "If-None-Match": original.headers["etag"]})
        assert changed.headers["etag"] != original.headers["etag"]
        assert label(changed) == (busy, label(original)[1])
        assert label(anon.get(feed_b))[0] == busy
        assert update(owner_ui, feeds_url, set_a, "permitted_type") == 303
        assert update(owner_ui, devices_url, set_da, "permitted_type") == 303
        assert label(anon.get(feed_a))[0] == permitted
        assert label(anon.get(dav_item, headers=auth_a))[0] == permitted

        kind.privacy_mode = "restricted"
        db.commit()
        assert label(anon.get(feed_a))[0] == busy
        assert label(anon.get(dav_item, headers=auth_a))[0] == busy
    finally:
        db.query(CalendarFeed).filter(CalendarFeed.calendar_id == cal.id).delete()
        db.query(CalendarDevice).filter(CalendarDevice.user_id == owner.id).delete()
        db.delete(cal)
        db.delete(page)
        db.commit()
        settings(module_bookings=previous.get("module_bookings", "1"),
                 module_calendars=previous.get("module_calendars", "0"))
