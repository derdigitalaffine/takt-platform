"""Digital Signage acceptance and privacy regressions."""
import json
import re
from datetime import timedelta
from urllib.parse import urlsplit

from sqlalchemy import select

from conftest import client, csrf_of, login, settings
from app import signage
from app.db import LOCAL_TZ, Resource, ResourceBooking, SessionLocal, User, utcnow
from app.calendar_models import Calendar, CalendarEvent
from app.signage_models import (SignageBuilding, SignageDevice, SignageFloor, SignageLink,
                                SignageOffice, SignageRoom, SignageScreen, SignageRevision,
                                SignageWayNode, SignageWayEdge, SignageDisplayAnchor)


ADMIN = ("admin@example.org", "admin-passwort-123")


def _admin():
    settings(module_signage="1")
    return login(*ADMIN)


def _screen(admin, name="Signage Test", kind="agenda", visibility="private", data_level="busy", resource_id=None):
    page = admin.get("/signage")
    csrf = csrf_of(page.text)
    result = admin.post("/signage/new", data={"csrf": csrf, "name": name, "kind": kind})
    assert result.status_code == 303, result.text
    match = re.search(r"/signage/(\d+)/edit", result.headers["location"])
    assert match
    sid = int(match.group(1))
    if visibility != "private" or resource_id:
        csrf = csrf_of(admin.get(f"/signage/{sid}/edit").text)
        response = admin.post(f"/signage/{sid}/save", data={
            "csrf": csrf, "name": name, "kind": kind, "visibility": visibility,
            "data_level": data_level, "resource_id": str(resource_id or ""),
            "enabled": "1", "background": "#111e30", "foreground": "#f8fafc",
            "accent": "#42d4ad", "layout_json": '["clock","agenda","status"]',
        })
        assert response.status_code == 303, response.text
    return sid


def test_module_disabled_blocks_even_public_routes():
    settings(module_signage="0")
    assert client().get("/signage/view/10").status_code == 404


def test_admin_studio_and_default_private_screen():
    c = _admin()
    sid = _screen(c, "Sitzungszimmer")
    assert "Signage Studio" in c.get(f"/signage/{sid}/edit").text
    assert client().get(f"/signage/view/{sid}").status_code == 404
    assert c.get(f"/signage/{sid}/preview").status_code == 200
    assert "Sitzungszimmer" in c.get(f"/signage/{sid}/preview").text


def test_public_display_never_shows_booking_titles_or_applicants():
    c = _admin()
    with SessionLocal() as db:
        resource = Resource(name="Sitzungsraum Signage", slug="signage-privacy-room")
        db.add(resource)
        db.flush()
        row = ResourceBooking(ref="signage-confidential", token="signage-fixture-secret", resource_id=resource.id,
            starts_at=utcnow() - timedelta(minutes=5),
            ends_at=utcnow() + timedelta(minutes=45), status="confirmed",
            title="VERTRAULICHE PERSONALBERATUNG", name="DATENSCHUTZ TESTPERSON",
            email="private@example.org")
        db.add(row)
        db.commit()
        resource_id = resource.id
    sid = _screen(c, name="Sitzungsanzeige", kind="room", visibility="public",
                  data_level="title", resource_id=resource_id)
    r = client().get(f"/signage/view/{sid}")
    assert r.status_code == 200
    assert "Belegt" in r.text
    assert "VERTRAULICHE PERSONALBERATUNG" not in r.text
    assert "DATENSCHUTZ TESTPERSON" not in r.text
    assert "private@example.org" not in r.text
    assert r.headers["cache-control"].startswith("no-store")
    assert r.headers["referrer-policy"] == "no-referrer"


def test_secure_link_is_hash_only_and_revocable():
    c = _admin()
    sid = _screen(c, "Link Display", visibility="link")
    csrf = csrf_of(c.get(f"/signage/{sid}/edit").text)
    response = c.post(f"/signage/{sid}/share", data={"csrf": csrf, "days": "7"})
    assert response.status_code == 200
    secret = re.search(r'<pre id="sg-secret">([^<]+)</pre>', response.text)
    assert secret
    url = secret.group(1)
    token = url.rsplit("/", 1)[-1]
    with SessionLocal() as db:
        row = db.scalar(select(SignageLink).where(SignageLink.screen_id == sid))
        assert row and row.token_hash == signage.digest(token)
        assert token not in row.token_hash
        key_id = row.id
    path = urlsplit(url).path
    visitor = client()
    exchange = visitor.get(path)
    assert exchange.status_code == 303
    assert exchange.headers["location"] == f"/signage/access/{sid}"
    assert "httponly" in exchange.headers["set-cookie"].lower()
    assert "secure" in exchange.headers["set-cookie"].lower()
    assert visitor.get(f"/signage/access/{sid}").status_code == 200
    assert client().get(f"/signage/access/{sid}").status_code == 404
    csrf = csrf_of(c.get(f"/signage/{sid}/edit").text)
    revoked = c.post(f"/signage/{sid}/link/{key_id}/revoke", data={"csrf": csrf})
    assert revoked.status_code == 303
    assert client().get(path).status_code == 404
    assert visitor.get(f"/signage/access/{sid}").status_code == 404


def test_directory_requires_explicit_public_approval():
    with SessionLocal() as db:
        user = User(name="Nur intern hinterlegt", email="sg-internal@example.org", password_hash="unused")
        building = SignageBuilding(name="Rathaus Test")
        db.add_all([user, building])
        db.flush()
        floor = SignageFloor(building_id=building.id, name="EG", level=0)
        db.add(floor)
        db.flush()
        room = SignageRoom(floor_id=floor.id, name="Büro", number="0.1")
        db.add(room)
        db.flush()
        office = SignageOffice(user_id=user.id, room_id=room.id, public=False)
        db.add(office)
        screen = SignageScreen(name="Wegweiser", kind="directory")
        db.add(screen)
        db.commit()
        rows = signage.staff_directory(db, screen)
        assert not any("Nur intern hinterlegt" == item["name"] for item in rows)
        office.public = True
        db.commit()
        assert any("Nur intern hinterlegt" == item["name"] for item in signage.staff_directory(db, screen))


def test_widget_and_theme_whitelists():
    assert signage.widgets('["clock","<script>","agenda","clock"]') == ["clock", "agenda"]
    assert signage.widgets('{"not":"a-list"}', "room") == signage.TEMPLATES["room"]
    colors = signage.theme({"background": "red; x", "foreground": "#123456", "accent": "#42d4ad"})
    assert colors["background"] == signage.THEME_DEFAULTS["background"]
    assert colors["foreground"] == "#123456"


def test_device_heartbeat_needs_valid_bearer():
    c = _admin()
    sid = _screen(c, "Device Display")
    csrf = csrf_of(c.get(f"/signage/{sid}/edit").text)
    response = c.post(f"/signage/{sid}/device", data={"csrf": csrf, "name": "Lobby"})
    assert response.status_code == 200
    m = re.search(r"Gerät-ID: (\d+)\s+Bearer: ([\w-]+)", response.text)
    assert m
    did, secret = int(m.group(1)), m.group(2)
    assert client().post(f"/signage/api/device/{did}/heartbeat").status_code == 403
    ok = client().post(f"/signage/api/device/{did}/heartbeat", headers={"Authorization": f"Bearer {secret}"})
    assert ok.status_code == 200 and ok.json()["screen_id"] == sid
    feed = client().get(f"/signage/api/device/{did}/manifest",
                        headers={"Authorization": f"Bearer {secret}"})
    assert feed.status_code == 200 and feed.json()["screen"]["id"] == sid
    assert feed.headers["cache-control"] == "no-store"
    assert client().get(f"/signage/api/device/{did}/manifest").status_code == 403
    csrf = csrf_of(c.get(f"/signage/{sid}/edit").text)
    assert c.post(f"/signage/{sid}/device/{did}/revoke",
                  data={"csrf": csrf}).status_code == 303
    assert client().get(f"/signage/api/device/{did}/manifest",
                        headers={"Authorization": f"Bearer {secret}"}).status_code == 403

def test_calendar_event_occupancy_requires_explicit_room_binding_and_does_not_leak_title():
    c = _admin()
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.email == ADMIN[0]))
        cal = Calendar(owner_id=admin.id, title="Vertraulicher Raumkalender", visibility="private", source="free")
        building = SignageBuilding(name="Kalender Testgebäude")
        db.add_all([cal, building]); db.flush()
        floor = SignageFloor(building_id=building.id, name="EG", level=0)
        db.add(floor); db.flush()
        room = SignageRoom(floor_id=floor.id, number="K1", name="Konferenz")
        db.add(room); db.flush()
        from datetime import datetime
        local_now = datetime.now(LOCAL_TZ)
        event = CalendarEvent(
            calendar_id=cal.id, uid="private-signage-room-event",
            title="GEHEIMER PERSONALTERMIN", starts_at=(local_now - timedelta(minutes=10)).isoformat(),
            ends_at=(local_now + timedelta(minutes=60)).isoformat())
        db.add(event); db.commit()
        room_id, calendar_id = room.id, cal.id
    sid = _screen(c, name="Kalenderraum", kind="room", visibility="public", data_level="title")
    with SessionLocal() as db:
        row = db.get(SignageScreen, sid)
        row.room_id = room_id
        db.commit()
    url = f"/signage/view/{sid}"
    assert "GEHEIMER PERSONALTERMIN" not in client().get(url).text
    # No accidental calendar publication merely because the screen exists.
    assert "Keine verlässlichen Belegungsdaten verfügbar" in client().get(url).text
    assert "GEHEIMER PERSONALTERMIN" not in client().get(url).text
    csrf = csrf_of(c.get("/signage").text)
    r = c.post(f"/signage/room/{room_id}/calendar",
               data={"csrf": csrf, "calendar_id": str(calendar_id)})
    assert r.status_code == 303
    page = client().get(url)
    assert page.status_code == 200
    assert "Belegt" in page.text
    assert "GEHEIMER PERSONALTERMIN" not in page.text
    # Internal admin preview with explicit title option and existing calendar ACL.
    assert "GEHEIMER PERSONALTERMIN" in c.get(f"/signage/{sid}/preview").text


def test_calendar_date_conversion_uses_local_timezone_for_day_and_aware_iso():
    from datetime import datetime
    day = signage._calendar_date("2026-11-11")
    assert day.hour == 0 and day.tzinfo == LOCAL_TZ
    dt = signage._calendar_date("2026-11-11T13:00:00+00:00")
    assert dt.hour == 14

def test_studio_revision_restore_leaves_publication_and_links_unchanged():
    c = _admin()
    sid = _screen(c, name="Original", kind="room", visibility="link")
    with SessionLocal() as db:
        created = db.scalar(select(SignageRevision).where(
            SignageRevision.screen_id == sid, SignageRevision.version == 1))
        assert created
        revision_id = created.id
        starting_version = db.get(SignageScreen, sid).version
    editor = c.get(f"/signage/{sid}/edit")
    assert "Designverlauf" in editor.text
    csrf = csrf_of(editor.text)
    changed = c.post(f"/signage/{sid}/save", data={
        "csrf": csrf, "version": str(starting_version), "name": "Neues Design",
        "kind": "info", "visibility": "public", "enabled": "1",
        "background": "#000000", "foreground": "#ffffff", "accent": "#42d4ad",
        "layout_json": '["clock","message"]',
    })
    assert changed.status_code == 303
    with SessionLocal() as db:
        row = db.get(SignageScreen, sid)
        assert row.version == starting_version + 1 and row.visibility == "public"
        assert db.scalar(select(SignageRevision).where(SignageRevision.screen_id == sid,
                                                       SignageRevision.version == starting_version + 1))
    stale = c.post(f"/signage/{sid}/save", data={"csrf": csrf, "version": "1",
             "name": "Old tab", "kind": "agenda", "visibility": "link"})
    assert stale.status_code == 409
    restored = c.post(f"/signage/{sid}/revision/{revision_id}/restore",
                      data={"csrf": csrf, "version": str(starting_version + 1)})
    assert restored.status_code == 303
    with SessionLocal() as db:
        row = db.get(SignageScreen, sid)
        assert row.name == "Original" and row.kind == "room"
        assert row.version == starting_version + 2
        assert row.visibility == "public"  # Never restore publication state.
        assert db.scalar(select(SignageRevision).where(SignageRevision.screen_id == sid,
                                                       SignageRevision.version == starting_version + 2))


def test_live_preview_changes_are_not_persisted():
    c = _admin()
    sid = _screen(c, name="Original Preview", kind="agenda")
    editor = c.get(f"/signage/{sid}/edit")
    assert "sg-live-status" in editor.text
    csrf = csrf_of(editor.text)
    preview = c.post(f"/signage/{sid}/preview-live", data={
        "csrf": csrf, "name": "Entwurf nur in Vorschau",
        "kind": "info", "subtitle": "Nicht gespeichert",
        "visibility": "public", "resource_id": "", "room_id": "", "org_id": "",
        "background": "#162b3e", "foreground": "#f8fafc", "accent": "#42d4ad",
        "layout_json": '["clock","message"]'
    })
    assert preview.status_code == 200, preview.text[:400]
    assert "Entwurf nur in Vorschau" in preview.text
    assert "Nicht gespeichert" in preview.text
    assert preview.headers["cache-control"].startswith("no-store")
    with SessionLocal() as db:
        row = db.get(SignageScreen, sid)
        assert row.name == "Original Preview" and row.kind == "agenda"
        assert row.visibility == "private"
        assert row.version == 1

def test_indoor_shortest_path_can_detour_around_stairs_and_obey_one_way_edges():
    from types import SimpleNamespace as Row
    nodes = [Row(id=1, kind="entrance", accessible=True),
             Row(id=2, kind="stairs", accessible=False),
             Row(id=3, kind="elevator", accessible=True),
             Row(id=4, kind="room", accessible=True)]
    edges = [Row(from_node_id=1, to_node_id=2, distance_m=2, accessible=False, bidirectional=True),
             Row(from_node_id=2, to_node_id=4, distance_m=3, accessible=False, bidirectional=True),
             Row(from_node_id=1, to_node_id=3, distance_m=6, accessible=True, bidirectional=True),
             Row(from_node_id=3, to_node_id=4, distance_m=5, accessible=True, bidirectional=False)]
    shortest = signage.shortest_paths(nodes, edges, 1)
    assert shortest[4]["distance_m"] == 5
    assert shortest[4]["nodes"] == [1, 2, 4]
    accessible = signage.shortest_paths(nodes, edges, 1, barrier_free=True)
    assert accessible[4]["distance_m"] == 11
    assert accessible[4]["nodes"] == [1, 3, 4]
    reverse = signage.shortest_paths(nodes, edges, 4, barrier_free=True)
    assert 1 not in reverse  # One-way elevator corridor cannot be traversed backward.


def test_kiosk_wayfinder_shows_real_route_and_accessible_alternative():
    c = _admin()
    with SessionLocal() as db:
        building = SignageBuilding(name="Rathaus Navigation")
        db.add(building); db.flush()
        floor = SignageFloor(building_id=building.id, name="Erdgeschoss", level=0)
        db.add(floor); db.flush()
        room = SignageRoom(floor_id=floor.id, name="Bürgerbüro", number="0.19", accessible=True)
        db.add(room); db.flush()
        start = SignageWayNode(floor_id=floor.id, label="Haupteingang", kind="entrance", accessible=True)
        stairs = SignageWayNode(floor_id=floor.id, label="Treppe", kind="stairs", accessible=False)
        lift = SignageWayNode(floor_id=floor.id, label="Aufzug", kind="elevator", accessible=True)
        target = SignageWayNode(floor_id=floor.id, room_id=room.id,
                                label="Zimmer 0.19", kind="room", accessible=True)
        db.add_all([start, stairs, lift, target]); db.flush()
        db.add_all([
            SignageWayEdge(from_node_id=start.id, to_node_id=stairs.id,
                           distance_m=2, accessible=False),
            SignageWayEdge(from_node_id=stairs.id, to_node_id=target.id,
                           distance_m=3, accessible=False),
            SignageWayEdge(from_node_id=start.id, to_node_id=lift.id,
                           distance_m=6, accessible=True),
            SignageWayEdge(from_node_id=lift.id, to_node_id=target.id,
                           distance_m=5, accessible=True),
        ])
        db.commit()
        start_id = start.id
    sid = _screen(c, name="Wegweiser Rathaus", kind="wayfinder", visibility="public")
    csrf = csrf_of(c.get(f"/signage/{sid}/edit").text)
    assert c.post(f"/signage/{sid}/save", data={
        "csrf": csrf, "kind": "wayfinder", "name": "Wegweiser Rathaus",
        "visibility": "public", "enabled": "1",
        "background": "#111e30", "foreground": "#f8fafc", "accent": "#42d4ad",
        "layout_json": '["clock","wayfinder"]'
    }).status_code == 303
    assert c.post(f"/signage/{sid}/anchor", data={
        "csrf": csrf, "node_id": str(start_id)
    }).status_code == 303
    display = client().get(f"/signage/view/{sid}")
    assert display.status_code == 200
    assert "Bürgerbüro" in display.text
    assert "Weg anzeigen" in display.text
    assert "Barrierefreier Weg" in display.text
    assert "Aufzug" in display.text


def test_navigation_graph_respects_organizational_boundaries():
    from app.db import Organization
    with SessionLocal() as db:
        org_a = Organization(name="Signage Organisation A")
        org_b = Organization(name="Signage Organisation B")
        db.add_all([org_a, org_b]); db.flush()
        building_a = SignageBuilding(name="Gebäude A", org_id=org_a.id)
        building_b = SignageBuilding(name="Gebäude B – NICHT ÖFFENTLICH", org_id=org_b.id)
        db.add_all([building_a, building_b]); db.flush()
        floor_a = SignageFloor(building_id=building_a.id, name="EG", level=0)
        floor_b = SignageFloor(building_id=building_b.id, name="EG", level=0)
        db.add_all([floor_a, floor_b]); db.flush()
        room_a = SignageRoom(floor_id=floor_a.id, name="A Raum", number="A1")
        room_b = SignageRoom(floor_id=floor_b.id, name="B Raum", number="B1")
        db.add_all([room_a, room_b]); db.flush()
        node_a = SignageWayNode(floor_id=floor_a.id, room_id=room_a.id,
                                label="A Start", kind="room", accessible=True)
        node_b = SignageWayNode(floor_id=floor_b.id, room_id=room_b.id,
                                label="VERTRAULICH B", kind="room", accessible=True)
        db.add_all([node_a, node_b]); db.flush()
        db.add(SignageWayEdge(from_node_id=node_a.id, to_node_id=node_b.id,
                              distance_m=2, accessible=True))
        screen = SignageScreen(name="Nur A", kind="wayfinder", org_id=org_a.id)
        db.add(screen); db.flush()
        db.add(SignageDisplayAnchor(screen_id=screen.id, node_id=node_a.id))
        db.commit()
        points = signage.waypoints(db, screen)
        assert [point["number"] for point in points] == ["A1"]
        assert "VERTRAULICH B" not in str(points)

def test_self_service_public_office_opt_in_and_revocation():
    c = _admin()
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.email == ADMIN[0]))
        building = SignageBuilding(name="Profilbüro Rathaus")
        db.add(building); db.flush()
        floor = SignageFloor(building_id=building.id, name="1. OG", level=1)
        db.add(floor); db.flush()
        room = SignageRoom(floor_id=floor.id, number="1.20", name="Büro")
        db.add(room); db.flush()
        office = SignageOffice(user_id=admin.id, room_id=room.id, public=False)
        db.add(office); db.commit()
        office_id = office.id
    view = c.get("/profile")
    assert view.status_code == 200
    assert "Profilbüro Rathaus" in view.text
    assert "Namen überall ausblenden" in view.text
    csrf = csrf_of(view.text)
    response = c.post(f"/profile/signage/office/{office_id}/visibility",
                      data={"csrf": csrf, "public": "1"})
    assert response.status_code == 303
    with SessionLocal() as db:
        assert db.get(SignageOffice, office_id).public is True
    assert "Namensanzeige erlaubt" in c.get("/profile").text
    assert c.post(f"/profile/signage/office/{office_id}/visibility",
                  data={"csrf": csrf, "public": "0"}).status_code == 303
    with SessionLocal() as db:
        assert db.get(SignageOffice, office_id).public is False


def test_employee_cannot_modify_a_colleagues_public_office_entry():
    c = _admin()
    with SessionLocal() as db:
        person = User(name="Other signaged staff", email="other-sg@example.org", password_hash="unused")
        building = SignageBuilding(name="Büro anderer Person")
        db.add_all([person, building]); db.flush()
        floor = SignageFloor(building_id=building.id, name="EG", level=0)
        db.add(floor); db.flush()
        room = SignageRoom(floor_id=floor.id, number="R12")
        db.add(room); db.flush()
        office = SignageOffice(user_id=person.id, room_id=room.id, public=False)
        db.add(office); db.commit()
        office_id = office.id
    csrf = csrf_of(c.get("/profile").text)
    assert c.post(f"/profile/signage/office/{office_id}/visibility",
                  data={"csrf": csrf, "public": "1"}).status_code == 404
    with SessionLocal() as db:
        assert db.get(SignageOffice, office_id).public is False


def test_signage_access_log_redaction_avoids_bearer_token_leak():
    import logging
    from app.routes_signage import _RedactSignageLinks
    secret = signage.token()
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1,
                               "%s", (f"GET /signage/l/91/{secret} HTTP/1.1",), None)
    assert _RedactSignageLinks().filter(record)
    assert secret not in record.args[0]
    assert "/signage/l/91/[redacted]" in record.args[0]


def test_design_switch_preview_and_revision_preserve_publication():
    c=_admin()
    sid=_screen(c,name="Erdgeschoss",kind="directory")
    page=c.get(f"/signage/{sid}/edit")
    assert "VG-Wegweiser" in page.text and "TAKT – modern" in page.text
    csrf=csrf_of(page.text)
    with SessionLocal() as db:
        row=db.get(SignageScreen,sid)
        revision=db.scalar(select(SignageRevision).where(SignageRevision.screen_id==sid,SignageRevision.version==row.version))
        original_revision=revision.id
        version=row.version
    values={"csrf":csrf,"name":"Erdgeschoss","kind":"directory","enabled":"1","visibility":"private","subtitle":"Standort Otterbach","background":"#111e30","foreground":"#f8fafc","accent":"#42d4ad","layout_json":'["directory"]',"design":"vg_classic"}
    preview=c.post(f"/signage/{sid}/preview-live",data=values)
    assert preview.status_code==200 and 'data-sg-design="vg_classic"' in preview.text and "signage-design-vg-classic.css" in preview.text
    assert "Standort Otterbach" in preview.text
    assert 'data-sg-design="modern"' in c.get(f"/signage/{sid}/preview").text
    saved=c.post(f"/signage/{sid}/save",data={**values,"version":str(version)})
    assert saved.status_code==303
    assert 'data-sg-design="vg_classic"' in c.get(f"/signage/{sid}/preview").text
    with SessionLocal() as db:
        row=db.get(SignageScreen,sid)
        assert signage.theme(row.theme_json)["design"]=="vg_classic"
        assert signage.theme(row.theme_json)["background"]=="#111e30"
        assert row.visibility=="private"
        assert json.loads(signage.design_snapshot(row))["theme"]["design"]=="vg_classic"
    assert c.post(f"/signage/{sid}/revision/{original_revision}/restore",data={"csrf":csrf,"version":str(version+1)}).status_code==303
    assert 'data-sg-design="modern"' in c.get(f"/signage/{sid}/preview").text
    assert signage.theme({"design":"../../bad"})["design"]=="modern"


def test_classic_directory_public_projection_and_table():
    c=_admin()
    sid=_screen(c,name="Klassisches Verzeichnis",kind="directory")
    with SessionLocal() as db:
        building=SignageBuilding(name="Teststandort Klassiker")
        approved=User(name="Klassiker Freigegeben",email="sg-classic-yes@example.org",password_hash="unused")
        private=User(name="Klassiker Vertraulich",email="sg-classic-no@example.org",password_hash="unused")
        db.add_all([building,approved,private]);db.flush()
        floor=SignageFloor(building_id=building.id,name="Erdgeschoss",level=0)
        db.add(floor);db.flush()
        room=SignageRoom(floor_id=floor.id,name="Ordnungsverwaltung",number="K-17")
        db.add(room);db.flush()
        db.add_all([SignageOffice(user_id=approved.id,room_id=room.id,public=True),SignageOffice(user_id=private.id,room_id=room.id,public=False)])
        screen=db.get(SignageScreen,sid)
        screen.visibility="public"
        screen.layout_json='["directory"]'
        screen.theme_json=json.dumps({"design":"vg_classic"})
        db.commit()
    response=client().get(f"/signage/view/{sid}")
    assert response.status_code==200
    assert 'class="sd-classic-table"' in response.text
    assert "Klassiker Freigegeben" in response.text and "K-17" in response.text
    assert "Ordnungsverwaltung" in response.text and "Teststandort Klassiker" in response.text
    assert "Klassiker Vertraulich" not in response.text


def test_continuous_occupancy_includes_overlapping_and_adjacent_bookings():
    now = utcnow()
    def event(start, end):
        return {"start": now + timedelta(minutes=start), "end": now + timedelta(minutes=end)}
    busy, later = signage.occupancy([event(50, 60), event(-5, 10), event(5, 25), event(25, 40)], now)
    assert busy["end"] == now + timedelta(minutes=40)
    assert later["start"] == now + timedelta(minutes=50)
    assert signage.occupancy([event(-20, -1), event(5, 10)], now)[0] is None


def test_unbound_room_status_is_unknown_not_free():
    c = _admin()
    sid = _screen(c, "Ohne Belegungsquelle", kind="room", visibility="public")
    result = client().get(f"/signage/view/{sid}")
    assert result.status_code == 200
    assert "sd-unknown" in result.text
    assert "Belegungsdaten sind nicht vollständig verfügbar" in result.text
    assert 'class="sd-tile sd-availability sd-free"' not in result.text


def test_org_scope_precedes_directory_and_wayfinding_limits():
    from app.db import Organization
    with SessionLocal() as db:
        org = Organization(name="Zielorganisation Limit")
        db.add(org); db.flush()
        other = SignageBuilding(name="AAA Fremdgebäude")
        own = SignageBuilding(name="ZZZ Zielgebäude", org_id=org.id)
        db.add_all([other, own]); db.flush()
        a = SignageFloor(building_id=other.id, name="EG", level=0)
        b = SignageFloor(building_id=own.id, name="EG", level=0)
        db.add_all([a, b]); db.flush()
        person = User(name="AAA Fremdpersonal", email="sg-limit-other@example.org", password_hash="unused")
        target = User(name="ZZZ Zielperson", email="sg-limit-target@example.org", password_hash="unused")
        db.add_all([person, target]); db.flush()
        rooms = [SignageRoom(floor_id=a.id, number=f"{i:03d}") for i in range(205)]
        own_room = SignageRoom(floor_id=b.id, number="Z1")
        db.add_all(rooms + [own_room]); db.flush()
        db.add_all([SignageOffice(user_id=person.id, room_id=r.id, public=True) for r in rooms])
        db.add(SignageOffice(user_id=target.id, room_id=own_room.id, public=True))
        screen = SignageScreen(name="Nur Zielorganisation", kind="directory", org_id=org.id)
        db.add(screen); db.flush()
        assert [p["name"] for p in signage.staff_directory(db, screen)] == ["ZZZ Zielperson"]
        assert [p["number"] for p in signage.waypoints(db, screen)] == ["Z1"]
        # Keep the large fixture out of unrelated display tests.
        db.rollback()

def test_civic_monitor_design_and_inventory_keep_publication_separate():
    c = _admin()
    sid = _screen(c, "Behördenmonitor Test", kind="directory")
    csrf = csrf_of(c.get(f"/signage/{sid}/edit").text)
    response = c.post(f"/signage/{sid}/save", data={
        "csrf": csrf, "name": "Behördenmonitor Test", "kind": "directory",
        "visibility": "private", "enabled": "1", "data_level": "busy", "design": "civic",
        "background": "#111e30", "foreground": "#f8fafc", "accent": "#42d4ad",
        "layout_json": '["directory"]',
    })
    assert response.status_code == 303
    preview = c.get(f"/signage/{sid}/preview")
    assert preview.status_code == 200 and 'data-sg-design="civic"' in preview.text
    assert "signage-design-civic.css" in preview.text and "sd-civic-header" in preview.text
    assert client().get(f"/signage/view/{sid}").status_code == 404
    inventory = c.get("/signage/screens")
    assert inventory.status_code == 200 and "sg-thumb-civic" in inventory.text
    assert "data-sg-screen-visibility" in inventory.text and "data-sg-screen-enabled" in inventory.text


def test_editor_explains_room_resource_vs_explicit_override():
    c = _admin()
    sid = _screen(c, "Belegungsquellen", "room")
    with SessionLocal() as db:
        inherited = Resource(name="Ressource aus Raum", slug="signage-inherited-source")
        override = Resource(name="Ressource aus Anzeige", slug="signage-override-source")
        building = SignageBuilding(name="Gebäude Belegungsquellen")
        db.add_all([inherited, override, building])
        db.flush()
        floor = SignageFloor(building_id=building.id, name="EG")
        db.add(floor)
        db.flush()
        room = SignageRoom(number="R-1", name="Sitzung", floor_id=floor.id, resource_id=inherited.id)
        db.add(room)
        db.flush()
        rid, iid, oid = room.id, inherited.id, override.id
        db.commit()

    def save(resource_id=""):
        edit = c.get(f"/signage/{sid}/edit")
        response = c.post(f"/signage/{sid}/save", data={
            "csrf": csrf_of(edit.text), "name": "Belegungsquellen", "kind": "room",
            "visibility": "private", "enabled": "1", "room_id": str(rid),
            "resource_id": str(resource_id), "layout_json": '["status"]',
        })
        assert response.status_code == 303, response.text
        return c.get(f"/signage/{sid}/edit").text.split('id="sg-resource-source">')[1].split('</p>', 1)[0]

    assert "keine Buchungsressource verknüpft" in c.get(f"/signage/{sid}/edit").text
    implicit_notice = save()
    assert "Buchungsressource aus dem Raum" in implicit_notice
    assert "Ressource aus Raum" in implicit_notice
    assert "eigene Ressource der Anzeige" in save(oid)
    with SessionLocal() as db:
        screen = db.get(SignageScreen, sid)
        room = db.get(SignageRoom, rid)
        assert signage.resource_binding(screen, room) == ("screen", oid)
        assert room.resource_id == iid
        db.get(Resource, oid).active = False
        db.commit()
    edit = c.get(f"/signage/{sid}/edit").text
    assert f'<option value="{oid}" selected>Gespeicherte Ressource' in edit
    assert "Buchungsressource aus dem Raum" in save()
    with SessionLocal() as db:
        screen = db.get(SignageScreen, sid)
        room = db.get(SignageRoom, rid)
        assert screen.resource_id is None
        assert signage.resource_binding(screen, room) == ("room", iid)
