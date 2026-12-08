"""Calendar booking desk shows only assigned or genuinely shared appointment data."""
import json
import secrets
from datetime import datetime, timedelta

from app.db import Booking, BookingPage, get_settings, utcnow
from conftest import csrf_of, login, settings
from test_native_tasks import task_people


def test_booking_calendar_overview_redacts_and_scopes_private_guests(db, task_people):
    owner, assigned, outsider = task_people[:3]
    old = get_settings(db)
    settings(module_bookings="1", module_calendars="1")
    page = BookingPage(
        owner_id=owner.id, title="Beratungsstelle",
        public_token=secrets.token_hex(20),
        integration_json=json.dumps({"calendar_privacy": "assigned"}),
    )
    db.add(page)
    db.flush()
    starts = utcnow() + timedelta(days=6)
    booking = Booking(
        page_id=page.id, provider_id=assigned.id,
        starts_at=starts, ends_at=starts + timedelta(minutes=45),
        status="requested", name="Erika Geheim", email="erika@example.org",
        token=secrets.token_hex(20),
    )
    db.add(booking)
    db.commit()
    try:
        own = login(assigned.email, "task-passwort-123")
        response = own.get("/kalender/buchungen")
        assert response.status_code == 200
        assert "Erika Geheim" in response.text
        assert f"/kalender/buchungen/{booking.id}/bestaetigen" in response.text
        assert "Bestätigung ausstehend" in response.text

        without_role = login(outsider.email, "task-passwort-123")
        invisible = without_role.get("/kalender/buchungen?scope=team")
        assert invisible.status_code == 200
        assert "Erika Geheim" not in invisible.text
        assert "Beratungsstelle" not in invisible.text

        manager = login(owner.email, "task-passwort-123")
        mine = manager.get("/kalender/buchungen")
        assert "Erika Geheim" not in mine.text
        team = manager.get("/kalender/buchungen?scope=team")
        assert team.status_code == 200
        assert "Erika Geheim" not in team.text
        assert "Bürgertermin (belegt)" in team.text

        page.integration_json = json.dumps({"calendar_privacy": "staff"})
        db.commit()
        authorized = manager.get("/kalender/buchungen?scope=team&status=requested")
        assert "Erika Geheim" in authorized.text
        confirmed = manager.get("/kalender/buchungen?scope=team&status=booked")
        assert "Erika Geheim" not in confirmed.text

        # The team filter must not allow an outsider to infer citizen identity.
        rejected = without_role.get(
            f"/kalender/buchungen?scope=team&page={page.id}&q=Erika")
        assert rejected.status_code == 200
        assert "Erika Geheim" not in rejected.text
        detail_path = f"/kalender/buchungen/{booking.id}"
        confirmation_path = f"{detail_path}/bestaetigen"
        detail = own.get(detail_path)
        assert detail.status_code == 200 and "Erika Geheim" in detail.text
        csrf = csrf_of(detail.text)
        outsider_csrf = csrf_of(invisible.text)
        assert without_role.post(confirmation_path, data={"csrf": outsider_csrf}).status_code == 403
        booking.status = "booked"
        db.commit()
        assert without_role.post(confirmation_path, data={"csrf": outsider_csrf}).status_code == 403
        assert own.post(confirmation_path, data={"csrf": csrf}).status_code == 409
        booking.status = "requested"
        db.commit()

        # Previously opened links and valid forms must obey the same live
        # module setting as the overview, not just rely on menu visibility.
        settings(module_bookings="0")
        assert own.get("/kalender/buchungen").status_code == 404
        assert own.get(detail_path).status_code == 404
        assert own.post(confirmation_path, data={"csrf": csrf}).status_code == 404
        db.refresh(booking)
        assert booking.status == "requested"
        settings(module_bookings="1")
        assert own.get(detail_path).status_code == 200
    finally:
        db.delete(booking)
        db.delete(page)
        db.commit()
        settings(module_bookings=old.get("module_bookings", "1"),
                 module_calendars=old.get("module_calendars", "0"))


def test_calendar_provider_filter_only_matches_detail_visible_rows(db, task_people):
    owner, one, two = task_people[:3]
    old = get_settings(db)
    settings(module_bookings="1", module_calendars="1")
    page = BookingPage(owner_id=owner.id, title="Personenfilter Test", public_token=secrets.token_hex(20),
                       integration_json=json.dumps({"calendar_privacy": "staff"}))
    db.add(page)
    db.flush()
    start = utcnow() + timedelta(days=3)
    bookings = [Booking(page_id=page.id, provider_id=provider.id, starts_at=start,
                        ends_at=start + timedelta(minutes=30), status="booked", name=guest,
                        email="demo@example.org", token=secrets.token_hex(20))
                for provider, guest in [(one, "Testgast A"), (two, "Testgast B")]]
    db.add_all(bookings)
    db.commit()
    try:
        manager = login(owner.email, "task-passwort-123")
        result = manager.get(f"/kalender/buchungen?scope=team&provider={one.id}")
        assert result.status_code == 200 and 'name="provider"' in result.text
        assert one.name in result.text and two.name in result.text
        assert "Testgast A" in result.text and "Testgast B" not in result.text

        page.integration_json = json.dumps({"calendar_privacy": "busy"})
        db.commit()
        base = manager.get("/kalender/buchungen?scope=team")
        selected = manager.get(f"/kalender/buchungen?scope=team&provider={one.id}")
        unknown = manager.get("/kalender/buchungen?scope=team&provider=9999999")
        assert "Bürgertermin (belegt)" in base.text and 'name="provider"' not in base.text
        for response in (selected, unknown):
            assert response.status_code == 200 and 'name="provider"' not in response.text
            assert "keine Termine mit sichtbaren Details" in response.text
            assert "Bürgertermin (belegt)" not in response.text
            assert "Testgast A" not in response.text and "Testgast B" not in response.text
    finally:
        db.delete(page)
        db.commit()
        settings(module_bookings=old.get("module_bookings", "1"),
                 module_calendars=old.get("module_calendars", "0"))


def test_calendar_routing_org_filter_requires_both_org_and_booking_visibility(db, task_people):
    from app.db import BookingType, Organization
    from app.org_models import OrgMembership

    owner, assigned, outsider = task_people[:3]
    old = get_settings(db)
    settings(module_bookings="1", module_calendars="1")
    unit = Organization(name="Testfachbereich Routing")
    page = BookingPage(owner_id=owner.id, title="Organisation Test", public_token=secrets.token_hex(20),
                       integration_json=json.dumps({"calendar_privacy": "staff"}))
    db.add_all([unit, page])
    db.flush()
    membership = OrgMembership(user_id=owner.id, org_id=unit.id)
    routed = BookingType(page_id=page.id, name="Termin mit Zuordnung",
                         routing_json=json.dumps({"mode": "organization", "org_id": unit.id}))
    manual = BookingType(page_id=page.id, name="Termin ohne Zuordnung",
                         routing_json=json.dumps({"mode": "manual", "org_id": unit.id}))
    db.add_all([membership, routed, manual])
    db.flush()
    start = utcnow() + timedelta(days=3)
    bookings = [Booking(page_id=page.id, type_id=kind.id, provider_id=assigned.id,
                        starts_at=start, ends_at=start + timedelta(minutes=30),
                        status="booked", name=guest, email="demo@example.org",
                        token=secrets.token_hex(20))
                for kind, guest in [(routed, "Gast mit Routing"), (manual, "Gast ohne Routing")]]
    db.add_all(bookings)
    db.commit()
    try:
        manager = login(owner.email, "task-passwort-123")
        all_filters = manager.get("/kalender/buchungen?scope=team&page=&provider=&booking_org=")
        assert all_filters.status_code == 200 and "Gast ohne Routing" in all_filters.text
        result = manager.get(f"/kalender/buchungen?scope=team&page=&provider=&booking_org={unit.id}")
        assert result.status_code == 200 and 'name="booking_org"' in result.text
        assert unit.name in result.text and "Gast mit Routing" in result.text
        assert "Gast ohne Routing" not in result.text

        # A booking assignee without org access can still see existing
        # appointment details, but never learn the booking's org by filtering.
        mine = login(assigned.email, "task-passwort-123")
        baseline = mine.get("/kalender/buchungen")
        assert "Gast mit Routing" in baseline.text and unit.name not in baseline.text
        for viewer in (mine, login(outsider.email, "task-passwort-123")):
            for oid in (unit.id, 999999999):
                denied = viewer.get(f"/kalender/buchungen?scope=team&booking_org={oid}")
                assert denied.status_code == 200
                assert unit.name not in denied.text and "Gast mit Routing" not in denied.text
                assert 'name="booking_org"' not in denied.text
                assert "keine Termine mit sichtbaren Details" in denied.text

        # Even with organization access, a busy-only slot is not assigned
        # to a visible department by the filter.
        page.integration_json = json.dumps({"calendar_privacy": "busy"})
        db.commit()
        occupied = manager.get("/kalender/buchungen?scope=team")
        assert "Bürgertermin (belegt)" in occupied.text and 'name="booking_org"' not in occupied.text
        private = manager.get(f"/kalender/buchungen?scope=team&booking_org={unit.id}")
        assert "Bürgertermin (belegt)" not in private.text and unit.name not in private.text
    finally:
        db.delete(page)
        db.delete(membership)
        db.flush()
        db.delete(unit)
        db.commit()
        settings(module_bookings=old.get("module_bookings", "1"),
                 module_calendars=old.get("module_calendars", "0"))


def test_calendar_cancellation_reuses_booking_and_obeys_live_rights(db, task_people):
    from sqlalchemy import select
    from app.db import BookingShare, Notification

    owner, assigned, viewer, outsider = task_people
    old = get_settings(db)
    settings(module_bookings="1", module_calendars="1", smtp_host="smtp.example.org",
             mail_from="portal@example.org")
    page = BookingPage(owner_id=owner.id, title="Sprechstunde", public_token=secrets.token_urlsafe(24))
    db.add(page)
    db.flush()
    grant = BookingShare(page_id=page.id, user_id=viewer.id, level=1)
    db.add(grant)
    start = utcnow() + timedelta(days=3)
    booking = Booking(page_id=page.id, provider_id=assigned.id, starts_at=start,
                      ends_at=start + timedelta(minutes=30), status="booked",
                      name="Testgast", email=f"{secrets.token_hex(8)}@example.org",
                      token=secrets.token_urlsafe(24))
    second = Booking(page_id=page.id, provider_id=assigned.id, starts_at=start + timedelta(hours=1),
                     ends_at=start + timedelta(hours=2), status="requested",
                     name="Zweiter Testgast", email=f"{secrets.token_hex(8)}@example.org",
                     token=secrets.token_urlsafe(24))
    db.add_all([booking, second])
    db.commit()

    def ui(person):
        c = login(person.email, "task-passwort-123")
        return c, csrf_of(c.get("/kalender/buchungen").text)

    try:
        detail = f"/kalender/buchungen/{booking.id}"
        cancel = detail + "/absagen"
        manager, csrf = ui(owner)
        provider, provider_token = ui(assigned)
        reader, reader_token = ui(viewer)
        stranger, stranger_token = ui(outsider)
        assert "Absage senden" in manager.get(detail).text
        assert "Absage senden" not in provider.get(detail).text
        assert "Absage senden" not in reader.get(detail).text
        assert stranger.post(cancel, data={"csrf": stranger_token}).status_code == 404
        assert provider.post(cancel, data={"csrf": provider_token}).status_code == 403
        assert reader.post(cancel, data={"csrf": reader_token}).status_code == 403
        assert manager.post(cancel, data={"reason": "Ohne CSRF"}).status_code == 400

        # A stale form cannot override module or detail visibility changes.
        settings(module_bookings="0")
        assert manager.post(cancel, data={"csrf": csrf}).status_code == 404
        settings(module_bookings="1")
        page.integration_json = json.dumps({"calendar_privacy": "busy"})
        db.commit()
        assert "Absage senden" not in manager.get(detail).text
        assert manager.post(cancel, data={"csrf": csrf}).status_code == 403
        page.integration_json = "{}"
        db.commit()
        assert manager.post(cancel, data={"csrf": csrf, "reason": "x" * 1001}).status_code == 422

        done = manager.post(cancel, data={"csrf": csrf, "reason": "  Raum   nicht verfügbar  "})
        assert done.status_code == 303 and done.headers["location"] == "/kalender/buchungen?scope=team"
        db.refresh(booking)
        assert (booking.status, booking.cancelled_by, booking.cancel_reason, booking.sequence) == (
            "cancelled", "owner", "Raum nicht verfügbar", 1,
        )
        assert manager.get(detail).status_code == 404
        assert manager.post(cancel, data={"csrf": csrf}).status_code == 409
        message = db.scalars(select(Notification).where(Notification.to_addr == booking.email)).one()
        assert message.kind == "booking_cancelled"
        assert json.loads(message.attachments_json)[0]["calendar_method"] == "CANCEL"

        other = f"/kalender/buchungen/{second.id}"
        assert "Ablehnung senden" in manager.get(other).text
        assert manager.post(other + "/absagen", data={"csrf": csrf}).status_code == 303
        db.refresh(second)
        assert second.status == "cancelled"
        notice = db.scalars(select(Notification).where(Notification.to_addr == second.email)).one()
        assert notice.kind == "booking_declined" and not notice.attachments_json
    finally:
        db.query(Notification).filter(
            Notification.to_addr.in_([booking.email, second.email, owner.email, assigned.email])
        ).delete(synchronize_session=False)
        db.delete(page)
        db.commit()
        settings(module_bookings=old.get("module_bookings", "1"),
                 module_calendars=old.get("module_calendars", "0"),
                 smtp_host=old.get("smtp_host", ""), mail_from=old.get("mail_from", ""))
