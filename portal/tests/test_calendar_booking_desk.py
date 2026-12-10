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


def test_booking_page_and_status_filters_apply_before_candidate_budget(db, task_people):
    from sqlalchemy import insert

    owner, outsider = task_people[:2]
    old = get_settings(db)
    settings(module_bookings="1", module_calendars="1")
    early, late = [
        BookingPage(owner_id=owner.id, title=title, public_token=secrets.token_hex(20))
        for title in ("Frühe Buchungsseite", "Späte Buchungsseite")
    ]
    db.add_all([early, late])
    db.flush()
    start = utcnow() + timedelta(days=1)
    # Earlier eligible entries for another status and page occupy the entire
    # candidate budget, so neither filter may be applied only after that limit.
    db.execute(insert(Booking), [
        dict(page_id=early.id, starts_at=start, ends_at=start + timedelta(minutes=15),
             status="booked", name="Früher Testtermin", email="test@example.invalid",
             token=secrets.token_hex(20))
        for _ in range(4000)
    ])
    wanted = Booking(page_id=late.id, starts_at=start + timedelta(days=1),
                     ends_at=start + timedelta(days=1, minutes=15), status="requested",
                     name="Passender später Termin", email="test@example.invalid", token=secrets.token_hex(20))
    db.add(wanted)
    db.commit()
    try:
        manager = login(owner.email, "task-passwort-123")
        for query in ("status=requested", f"page={late.id}"):
            response = manager.get(f"/kalender/buchungen?scope=team&{query}")
            assert response.status_code == 200
            assert "Passender später Termin" in response.text
            assert "Früher Testtermin" not in response.text
            assert f'value="{early.id}"' in response.text
            assert f'value="{late.id}"' in response.text

        outside = login(outsider.email, "task-passwort-123")
        response = outside.get(f"/kalender/buchungen?scope=team&status=requested&page={late.id}")
        assert response.status_code == 200
        assert "Passender später Termin" not in response.text
        assert "Späte Buchungsseite" not in response.text
    finally:
        db.delete(early)
        db.delete(late)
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


def test_calendar_assignment_checks_exact_person_and_current_availability(db, task_people):
    from datetime import time
    from sqlalchemy import select
    from app import bookings
    from app.db import BookingHours, BookingType, Notification, to_local

    owner, previous, target, unauthorized = task_people
    old = get_settings(db)
    settings(module_bookings="1", module_calendars="1", smtp_host="smtp.example.org",
             mail_from="portal@example.org")
    page = BookingPage(owner_id=owner.id, title="Team-Sprechstunde", public_token=secrets.token_urlsafe(24),
                       step_minutes=30, holidays_closed=False, notify_owner=False)
    db.add(page)
    db.flush()
    kind = BookingType(page_id=page.id, name="Beratung", duration_minutes=30, min_notice_hours=0)
    kind.providers = [previous, target]
    db.add(kind)
    db.flush()
    day = to_local(utcnow()).date() + timedelta(days=3)
    start = bookings.to_utc(datetime.combine(day, time(9)))
    end = start + timedelta(minutes=30)
    for person in (previous, target):
        db.add(BookingHours(page_id=page.id, user_id=person.id, weekday=day.weekday(),
                            start="09:00", end="10:00"))
    booking = Booking(page_id=page.id, type_id=kind.id, provider_id=previous.id,
                      starts_at=start, ends_at=end, status="booked",
                      name="Testgast A", email="test-assign@example.org", token=secrets.token_urlsafe(24))
    db.add(booking)
    db.commit()

    def ui(person):
        c = login(person.email, "task-passwort-123")
        return c, csrf_of(c.get("/kalender/buchungen").text)

    try:
        detail = f"/kalender/buchungen/{booking.id}"
        assign = detail + "/zuweisen"
        manager, csrf = ui(owner)
        former, former_csrf = ui(previous)
        stranger, stranger_csrf = ui(unauthorized)

        def post(c, token, provider_id, sequence="0"):
            return c.post(assign, data={"csrf": token, "provider_id": provider_id,
                                       "sequence": sequence, "status": "booked"})

        initial = manager.get(detail)
        assert f'action="{assign}"' in initial.text and target.name in initial.text
        assert f'action="{assign}"' not in former.get(detail).text
        assert post(former, former_csrf, target.id).status_code == 403
        assert post(stranger, stranger_csrf, target.id).status_code == 404

        # A caller cannot select anyone outside the eligible list or let the
        # service fall back to another person when their chosen slot is taken.
        assert post(manager, csrf, unauthorized.id).status_code == 303
        concurrent = Booking(page_id=page.id, type_id=kind.id, provider_id=target.id,
                             starts_at=start, ends_at=end, status="booked",
                             name="Testgast B", email="test-conflict@example.org",
                             token=secrets.token_urlsafe(24))
        db.add(concurrent)
        db.commit()
        assert post(manager, csrf, target.id).status_code == 303
        db.refresh(booking)
        assert (booking.provider_id, booking.sequence) == (previous.id, 0)
        db.delete(concurrent)
        db.commit()

        page.integration_json = json.dumps({"calendar_privacy": "busy"})
        db.commit()
        assert post(manager, csrf, target.id).status_code == 403
        page.integration_json = "{}"
        db.commit()

        saved = post(manager, csrf, target.id)
        assert saved.status_code == 303 and saved.headers["location"] == detail
        db.refresh(booking)
        assert (booking.provider_id, booking.starts_at, booking.ends_at, booking.sequence) == (
            target.id, start, end, 1)
        assert former.get(detail).status_code == 404
        assert ui(target)[0].get(detail).status_code == 200
        assert post(manager, csrf, previous.id).status_code == 303  # stale sequence
        db.refresh(booking)
        assert booking.provider_id == target.id and booking.sequence == 1
        mail = {row.to_addr: row for row in db.scalars(select(Notification).where(
            Notification.to_addr.in_([previous.email, target.email, booking.email])))}
        assert set(mail) == {previous.email, target.email}
        assert json.loads(mail[previous.email].attachments_json)[0]["calendar_method"] == "CANCEL"
        assert json.loads(mail[target.email].attachments_json)[0]["calendar_method"] == "PUBLISH"
    finally:
        db.query(Notification).filter(Notification.to_addr.in_([previous.email, target.email])).delete()
        db.delete(page)
        db.commit()
        settings(module_bookings=old.get("module_bookings", "1"),
                 module_calendars=old.get("module_calendars", "0"),
                 smtp_host=old.get("smtp_host", ""), mail_from=old.get("mail_from", ""))


def test_calendar_team_resolves_shares_once_per_relevant_page_and_rechecks_after_change(db, task_people):
    from sqlalchemy import event
    from app import shares
    from app.db import BookingShare, engine

    owner, assigned, viewer = task_people[:3]
    old = get_settings(db)
    settings(module_bookings="1", module_calendars="1")
    pages = [
        BookingPage(owner_id=owner.id, title=label, public_token=secrets.token_hex(20))
        for label in ("Geteilter Testkalender", "Leere Testbuchungsseite", "Alte Testbuchungsseite")
    ]
    db.add_all(pages)
    db.flush()
    page, empty, historic = pages
    start = utcnow() + timedelta(days=4)
    past = start - timedelta(days=60)
    rows = [
        Booking(page_id=page.id, provider_id=assigned.id, starts_at=start,
                ends_at=start + timedelta(minutes=30), status="requested", name=f"Testgast {i:03d}",
                email="gast@example.invalid", token=secrets.token_hex(20))
        for i in range(120)
    ]
    rows.append(Booking(page_id=historic.id, starts_at=past, ends_at=past + timedelta(minutes=30),
                        status="booked", name="Testgast Historisch", email="gast@example.invalid",
                        token=secrets.token_hex(20)))
    grant = BookingShare(page_id=page.id, user_id=viewer.id, level=shares.VIEW)
    db.add_all([grant, *rows])
    db.commit()

    def levels(conn, cursor, statement, params, context, executemany):
        if statement.lstrip().startswith("SELECT booking_shares.level"):
            queried_ids.append(params[0])

    queried_ids = []
    try:
        browser = login(viewer.email, "task-passwort-123")
        event.listen(engine, "before_cursor_execute", levels)
        url = "/kalender/buchungen?scope=team"
        response = browser.get(url)
        assert response.status_code == 200 and response.text.count("Bürgertermin (belegt)") == 120
        assert "Testgast 119" not in response.text and "/bestaetigen" not in response.text
        assert queried_ids.count(page.id) == 1
        assert empty.id not in queried_ids and historic.id not in queried_ids

        grant.level = shares.EDIT
        db.commit()
        response = browser.get(url)
        assert "Testgast 119" in response.text and "/bestaetigen" in response.text
        assert queried_ids.count(page.id) == 2

        db.delete(grant)
        db.commit()
        response = browser.get(url)
        assert page.title not in response.text and "Testgast 119" not in response.text
        assert queried_ids.count(page.id) == 3
        assert browser.get(f"/kalender/buchungen/{rows[0].id}").status_code == 404

        personal = login(assigned.email, "task-passwort-123")
        queried_ids.clear()
        mine = personal.get("/kalender/buchungen")
        assert "Testgast 119" in mine.text
        assert queried_ids == [page.id]
    finally:
        if event.contains(engine, "before_cursor_execute", levels):
            event.remove(engine, "before_cursor_execute", levels)
        for item in pages:
            db.delete(item)
        db.commit()
        settings(module_bookings=old.get("module_bookings", "1"),
                 module_calendars=old.get("module_calendars", "0"))
