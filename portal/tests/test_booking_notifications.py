"""Booking staff notification preferences and pending-request escalation."""
import json
import secrets
from datetime import datetime, timedelta

from starlette.datastructures import FormData

from app import booking_integration, bookings, notify
from app.db import Booking, BookingPage, Notification
from app.routes_bookings import _apply
from test_native_tasks import task_people


def _fixture_booking(db, owner, provider=None, *, settings=None, status="requested"):
    page = BookingPage(
        owner_id=owner.id,
        title="Test-Sprechstunde",
        public_token=secrets.token_hex(20),
        integration_json=json.dumps(settings or {}),
        notify_owner=True,
    )
    db.add(page)
    db.flush()
    now = datetime(2027, 1, 1, 12)
    appointment = Booking(
        page_id=page.id,
        provider_id=provider.id if provider else None,
        name="Geheim Mustermann", email="geheim@example.org",
        token=secrets.token_hex(20),
        starts_at=now + timedelta(days=4),
        ends_at=now + timedelta(days=4, minutes=30),
        created_at=now - timedelta(days=2),
        status=status,
    )
    db.add(appointment)
    db.flush()
    return page, appointment, now


def test_owner_can_filter_information_but_assigned_staff_still_notified(db, task_people, monkeypatch):
    owner, provider = task_people[:2]
    page, booking, _ = _fixture_booking(db, owner, provider, settings={
        "owner_mail_events": ["request"]
    })
    sent = []
    monkeypatch.setattr(bookings.notify, "enqueue",
                        lambda db, to_addr, subject, body, kind, cfg, **kwargs:
                        sent.append((to_addr, kind, body)) or True)
    try:
        bookings._notify_owner(db, booking, "Neue Buchung")
        assert [email for email, _, _ in sent] == [provider.email]
        sent.clear()
        bookings._notify_owner(db, booking, "Neue Anfrage – bitte bestätigen")
        assert {email for email, _, _ in sent} == {owner.email, provider.email}

        # A pending request with an inactive provider must still notify the
        # page owner, even when they disabled informational booking messages.
        sent.clear()
        page.notify_owner = False
        provider.active = False
        db.flush()
        bookings._notify_owner(db, booking, "Neue Anfrage – bitte bestätigen")
        assert [email for email, _, _ in sent] == [owner.email]
    finally:
        provider.active = True
        db.delete(booking)
        db.delete(page)
        db.commit()


def test_esc_due_only_once_and_contains_no_guest_data(db, task_people, monkeypatch):
    owner = task_people[0]
    page, booking, now = _fixture_booking(db, owner, settings={
        "request_escalation_hours": 24,
    })
    messages = []
    monkeypatch.setattr(bookings.notify, "enqueue",
                        lambda db, email, subject, body, kind, cfg, **kwargs:
                        messages.append((email, subject, body, kind)) or True)
    try:
        assert bookings.escalate_pending_requests(db, now=now) == 1
        assert booking.escalated_at == now
        assert bookings.escalate_pending_requests(db, now=now) == 0
        assert len(messages) == 1
        assert messages[0][0] == owner.email
        assert messages[0][3] == "booking_escalation"
        assert "Geheim Mustermann" not in messages[0][2]
        assert "geheim@example.org" not in messages[0][2]
        assert booking.token not in messages[0][2]
        assert f"/bookings/{page.id}" in messages[0][2]

        booking.escalated_at = None
        booking.status = "booked"
        db.flush()
        assert bookings.escalate_pending_requests(db, now=now) == 0
    finally:
        db.delete(booking)
        db.delete(page)
        db.commit()


def test_escalation_retry_when_queue_unavailable(db, task_people, monkeypatch):
    owner = task_people[0]
    page, booking, now = _fixture_booking(db, owner, settings={
        "request_escalation_hours": 4,
    })
    monkeypatch.setattr(bookings.notify, "enqueue", lambda *args, **kwargs: False)
    try:
        assert bookings.escalate_pending_requests(db, now=now) == 0
        assert booking.escalated_at is None
    finally:
        db.delete(booking)
        db.delete(page)
        db.commit()


def test_notification_settings_validate_and_keep_page_defaults(db, task_people):
    owner = task_people[0]
    page = BookingPage(owner_id=owner.id, title="Alt", public_token=secrets.token_hex(12),
                       notify_owner=True, integration_json='{"external_calendar":"busy"}')
    # Only use the existing entry point to save these settings; do not add
    # a second route that bypasses booking-page EDIT access checks.
    data = FormData([
        ("title", "Termine"),
        ("notify_owner", "1"),
        ("integration_form", "1"),
        ("owner_mail_events", "new"),
        ("owner_mail_events", "cancel"),
        ("request_escalation_hours", "24"),
    ])
    _apply(page, data)
    assert booking_integration.owner_mail_enabled(page, "Neue Buchung")
    assert booking_integration.owner_mail_enabled(page, "Absage")
    assert not booking_integration.owner_mail_enabled(page, "Termin verschoben")
    assert booking_integration.escalation_hours(page) == 24

    opts = booking_integration.options(page)
    assert opts["owner_mail_events"] == ["new", "cancel"]
    assert opts["request_escalation_hours"] == 24
    assert opts["external_calendar"] == "busy"
    assert booking_integration.escalation_hours(
        BookingPage(integration_json='{"request_escalation_hours":99999}')
    ) == 0


def test_esc_is_blocked_at_delivery_if_request_or_owner_changed(db, task_people):
    owner = task_people[0]
    page, booking, _ = _fixture_booking(db, owner, settings={
        "request_escalation_hours": 24,
    })
    guard = json.dumps({
        "type": "booking_escalation",
        "booking_id": booking.id,
        "owner_id": owner.id,
    })
    notice = Notification(
        kind="booking_escalation", to_addr=owner.email,
        subject="Offene Anfrage", body="Nur interner Link", guard_json=guard,
    )
    try:
        assert notify._booking_delivery_allowed(db, notice)
        booking.status = "booked"
        assert not notify._booking_delivery_allowed(db, notice)
        booking.status = "requested"
        owner.active = False
        assert not notify._booking_delivery_allowed(db, notice)
        owner.active = True
        notice.to_addr = "unberechtigt@example.org"
        assert not notify._booking_delivery_allowed(db, notice)
        notice.to_addr = owner.email
        notice.guard_json = '{"booking_id": "irrelevant"}'
        assert not notify._booking_delivery_allowed(db, notice)
    finally:
        booking.status = "requested"
        owner.active = True
        db.delete(booking)
        db.delete(page)
        db.commit()


def test_confirmed_citizen_booking_sends_real_ics_to_guest_and_creator(db, task_people, monkeypatch):
    from email import policy
    from email.parser import BytesParser
    from icalendar import Calendar
    from app.db import BookingWindow, utcnow
    owner = task_people[0]
    page, fixture, _ = _fixture_booking(db, owner, settings={"staff_calendar_attachment": False})
    db.delete(fixture)
    page.min_notice_hours = 0
    start = (utcnow() + timedelta(days=5)).replace(hour=9, minute=0, second=0, microsecond=0)
    window = BookingWindow(page_id=page.id, starts_at=start, ends_at=start+timedelta(hours=2))
    db.add(window)
    db.flush()
    messages = []
    def queue(db, address, subject, body, kind, cfg, **kwargs):
        messages.append((address, subject, body, kind, kwargs.get("attachments")))
        return True
    monkeypatch.setattr(bookings.notify, "enqueue", queue)
    try:
        appointment, error = bookings.book(db, page, start, "Bürger Test", "guest-ics@example.org")
        assert not error and appointment.status == "booked"
        assert {m[0] for m in messages} == {owner.email, "guest-ics@example.org"}
        assert len(messages) == 2
        uids = {}
        for address, subject, body, kind, attachments in messages:
            assert len(attachments) == 1
            msg = notify._build({"mail_from":"portal@example.org", "ui_mail_frame":"0"},
                                address, subject, body, attachments=attachments, kind=kind)
            parsed = BytesParser(policy=policy.default).parsebytes(msg.as_bytes())
            assert parsed.get_content_type() == "multipart/mixed"
            assert parsed.get_payload(0).get_content_type() == "multipart/alternative"
            assert parsed.get_body(preferencelist=("html",)).get_content_type() == "text/html"
            files = [p for p in parsed.iter_attachments() if (p.get_filename() or "").endswith(".ics")]
            assert len(files) == 1 and files[0].get_content_disposition() == "attachment"
            raw = files[0].get_payload(decode=True)
            assert raw == attachments[0]["content"].encode("utf-8")
            cal = Calendar.from_ical(raw)
            event = cal.walk("VEVENT")[0]
            assert event.decoded("DTSTART").replace(tzinfo=None) == appointment.starts_at
            assert event.decoded("DTEND").replace(tzinfo=None) == appointment.ends_at
            assert str(cal["METHOD"]) == ("REQUEST" if address != owner.email else "PUBLISH")
            assert str(event["STATUS"]) == "CONFIRMED"
            assert str(event["SEQUENCE"]) == str(appointment.sequence)
            uids[address] = str(event["UID"])
            if address == owner.email:
                assert appointment.token.encode() not in raw
                assert b"guest-ics@example.org" not in raw
            else:
                assert appointment.token.encode() in raw
        messages.clear()
        bookings.cancel(db, appointment, "guest")
        assert len(messages) == 2
        for address, subject, body, kind, attachments in messages:
            cal = Calendar.from_ical(attachments[0]["content"])
            event = cal.walk("VEVENT")[0]
            assert str(cal["METHOD"]) == "CANCEL" and str(event["UID"]) == uids[address]
            assert int(event["SEQUENCE"]) == 1
    finally:
        db.rollback()


def test_creator_and_additional_provider_attachment_settings(db, task_people, monkeypatch):
    owner, provider = task_people[:2]
    page, booking, _ = _fixture_booking(db, owner, provider, status="booked")
    sent = []
    monkeypatch.setattr(bookings.notify, "enqueue",
                        lambda db, address, subject, body, kind, cfg, **kw:
                        sent.append((address, kw.get("attachments"))) or True)
    try:
        bookings._notify_owner(db, booking, "Neue Buchung")
        assert {address for address, att in sent if att} == {owner.email, provider.email}
        assert len(sent) == 2
        sent.clear()
        page.integration_json = '{"staff_calendar_attachment":false}'
        bookings._notify_owner(db, booking, "Neue Buchung")
        assert {address for address, att in sent if att} == {owner.email}
        assert len(sent) == 2
        sent.clear()
        page.integration_json = "{}"
        booking.provider_id = owner.id
        db.flush()
        db.refresh(booking)
        bookings._notify_owner(db, booking, "Neue Buchung")
        assert len(sent) == 1 and sent[0][0] == owner.email and sent[0][1]
    finally:
        db.rollback()


def test_pending_request_has_no_calendar_file_until_confirmation(db, task_people, monkeypatch):
    owner, provider = task_people[:2]
    page, booking, _ = _fixture_booking(db, owner, provider, status="requested")
    sent = []
    monkeypatch.setattr(bookings.notify, "enqueue",
                        lambda db, address, subject, body, kind, cfg, **kw:
                        sent.append((address, kw.get("attachments"))) or True)
    try:
        bookings._send_guest(db, booking, "booking_requested", "")
        bookings._notify_owner(db, booking, "Neue Anfrage – bitte bestätigen")
        assert len(sent) == 3 and not any(att for _, att in sent)
        sent.clear()
        bookings.confirm(db, booking)
        assert len(sent) == 3 and all(att for _, att in sent)
        assert {address for address, att in sent} == {owner.email, provider.email, booking.email}
    finally:
        db.rollback()



def test_invitation_batches_calculate_availability_only_once(db, task_people, monkeypatch):
    owner = task_people[0]
    page, existing_booking, now = _fixture_booking(db, owner, status="booked")
    calls = []
    queued = []
    def availability(session, current):
        calls.append(current.id)
        return [{"start": now, "end": now + timedelta(minutes=30), "free": 1}]
    monkeypatch.setattr(bookings, "free_slots", availability)
    monkeypatch.setattr(bookings.notify, "enqueue",
                        lambda db, email, subject, body, kind, cfg, **kwargs:
                        queued.append((email, body, kind)) or True)
    try:
        # Adding multiple guests and re-inviting all duplicates is one snapshot.
        guests = [("a.invite@example.org", "A"), ("b.invite@example.org", "B"),
                  (existing_booking.email, "Schon gebucht")]
        assert bookings.invite(db, page, owner, [], [], guests) == (3, 0)
        assert [mail[0] for mail in queued] == [mail for mail, _ in guests]
        assert all("/b/" in mail[1] for mail in queued)
        assert calls == [page.id]
        assert bookings.invite(db, page, owner, [], [], guests) == (0, 3)
        assert calls == [page.id]
        # An upcoming confirmed appointment is not a reminder recipient.
        existing_booking.starts_at = bookings.utcnow() + timedelta(days=2)
        db.flush()
        queued.clear()
        assert bookings.remind_invites(db, page, owner) == 2
        assert calls == [page.id, page.id]
        assert {mail[0] for mail in queued} == {guests[0][0], guests[1][0]}
        assert all(mail[2] == "booking_invite_reminder" for mail in queued)
    finally:
        db.delete(page)
        db.commit()
