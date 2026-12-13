from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from conftest import client, csrf_of
from test_signage import _admin, _screen
from app.db import SessionLocal, utcnow
from app.signage_models import (
    SignageBuilding, SignageFloor, SignageRoom, SignageScreen, SignageWayNode, SignageWayEdge,
)


@pytest.fixture
def place():
    with SessionLocal() as db:
        building = SignageBuilding(name="Passives Rathaus")
        db.add(building)
        db.flush()
        floor = SignageFloor(building_id=building.id, name="Erdgeschoss")
        db.add(floor)
        db.flush()
        target = SignageRoom(floor_id=floor.id, number="P1", name="Bürgerbüro Passiv")
        private = SignageRoom(floor_id=floor.id, number="P2", name="Vertraulicher Raum Passiv")
        db.add_all([target, private])
        db.flush()
        origin = SignageWayNode(floor_id=floor.id, label="Passiver Eingang", x_pct=50, y_pct=50)
        arrival = SignageWayNode(floor_id=floor.id, room_id=target.id, label="Interne Graphbezeichnung",
                                 x_pct=70, y_pct=50)
        db.add_all([origin, arrival])
        db.flush()
        db.add(SignageWayEdge(from_node_id=origin.id, to_node_id=arrival.id))
        result = building.id, floor.id, target.id, origin.id
        db.commit()
    return result


def _post(c, path, fields, page="/signage"):
    return c.post(path, data={"csrf": csrf_of(c.get(page).text), **fields})


def _setup(c, place, kind="sign_corridor"):
    building, floor, room, origin = place
    response = _post(c, f"/signage/room/{room}/destination", {"listed": "1"})
    assert response.status_code == 303
    response = _post(c, "/signage/new", {"name": "Passiver Test", "kind": kind,
                                        "building_id": building, "floor_id": floor,
                                        "node_id": origin, "facing": "north"})
    assert response.status_code == 303, response.text
    edit = response.headers["location"]
    sid = int(edit.split("/")[2])
    with SessionLocal() as db:
        screen = db.get(SignageScreen, sid)
        screen.visibility = "public"
        db.commit()
    return sid, edit


def test_corridor_public_projection_and_display_orientation(place):
    c = _admin()
    sid, edit = _setup(c, place)
    page = client().get(f"/signage/view/{sid}")
    assert page.status_code == 200
    assert "Bürgerbüro Passiv" in page.text and "Rechts" in page.text
    assert "Vertraulicher Raum Passiv" not in page.text
    assert "Interne Graphbezeichnung" not in page.text
    assert "<input" not in page.text and "<details" not in page.text
    _, _, room, _ = place
    assert _post(c, f"/signage/{sid}/destination", {"room_id": room, "arrow": "left",
                 "label": "Bürgerservice", "rank": 10}, edit).status_code == 303
    page = client().get(f"/signage/view/{sid}")
    assert "Links" in page.text and "Bürgerservice" in page.text


def test_special_priority_and_return_to_normal(place):
    from app.signage_models import SignageSpecial

    c = _admin()
    sid, edit = _setup(c, place, "sign_building")
    _, _, room, _ = place
    now = utcnow()
    for title, priority in (("Niedrige Anzeige", 1), ("Briefwahl geöffnet", 90)):
        result = _post(c, f"/signage/{sid}/special", {
            "preset": "postal", "title": title, "room_id": room, "priority": priority,
            "mode": "replace", "published": "1",
            "starts_at": (now - timedelta(hours=1)).replace(tzinfo=timezone.utc).isoformat(),
            "ends_at": (now + timedelta(hours=1)).replace(tzinfo=timezone.utc).isoformat(),
        }, edit)
        assert result.status_code == 303, result.text
    page = client().get(f"/signage/view/{sid}")
    assert "Briefwahl geöffnet" in page.text and "Niedrige Anzeige" not in page.text
    with SessionLocal() as db:
        for special in db.scalars(select(SignageSpecial).where(SignageSpecial.screen_id == sid)):
            special.ends_at = now - timedelta(seconds=1)
        db.commit()
    assert "Briefwahl geöffnet" not in client().get(f"/signage/view/{sid}").text
    assert "Bürgerbüro Passiv" in client().get(f"/signage/view/{sid}").text


def test_manual_time_rejects_ambiguous_or_nonexistent_berlin_times():
    from app.signage_passive import schedule_time

    for value in ("2026-10-25T02:30", "2026-03-29T02:30"):
        with pytest.raises(ValueError):
            schedule_time(value)
    assert schedule_time("2026-10-25T02:30+02:00") == datetime(2026, 10, 25, 0, 30)


def test_calendar_release_follows_time_and_respects_source_visibility(place):
    from app.calendar_models import Calendar, CalendarEvent
    from app.db import User

    c = _admin()
    sid, edit = _setup(c, place, "sign_building")
    _, _, room, _ = place
    now = utcnow().replace(tzinfo=timezone.utc)
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == "admin@example.org"))
        calendar = Calendar(owner_id=user.id, title="Sonderbetrieb Testkalender")
        db.add(calendar)
        db.flush()
        event = CalendarEvent(calendar_id=calendar.id, uid="passive-calendar",
                              starts_at=(now - timedelta(minutes=30)).isoformat(),
                              ends_at=(now + timedelta(minutes=30)).isoformat(),
                              title="Interner Sitzungstitel", description="Internes Protokoll")
        db.add(event)
        db.flush()
        event_id, calendar_id = event.id, calendar.id
        db.commit()
    assert "Interner Sitzungstitel" in c.get(f"{edit}?calendar={calendar_id}").text
    payload = {"preset": "council", "room_id": room, "event_id": event_id, "title": "Öffentliche Sitzung"}
    result = _post(c, f"/signage/{sid}/special", payload, edit)
    assert result.status_code == 303, result.text
    public_url = f"/signage/view/{sid}"
    assert "Öffentliche Sitzung" not in client().get(public_url).text
    result = _post(c, f"/signage/{sid}/special", {**payload, "published": "1"}, edit)
    assert result.status_code == 303, result.text
    page = client().get(public_url).text
    assert "Öffentliche Sitzung" in page and "Bürgerbüro Passiv" in page
    assert "Interner Sitzungstitel" not in page and "Internes Protokoll" not in page

    with SessionLocal() as db:
        event = db.get(CalendarEvent, event_id)
        event.starts_at = (now + timedelta(hours=1)).isoformat()
        event.ends_at = (now + timedelta(hours=2)).isoformat()
        db.commit()
    assert "Öffentliche Sitzung" not in client().get(public_url).text

    with SessionLocal() as db:
        event = db.get(CalendarEvent, event_id)
        event.starts_at = (now - timedelta(hours=1)).isoformat()
        db.get(Calendar, calendar_id).source = "birthdays"
        db.commit()
    assert "Öffentliche Sitzung" not in client().get(public_url).text


def test_passive_scope_and_room_revocation(place):
    c = _admin()
    sid, edit = _setup(c, place, "sign_floor")
    building, floor, room, origin = place
    with SessionLocal() as db:
        other = SignageBuilding(name="Anderes Gebäude")
        db.add(other)
        db.flush()
        other_id = other.id
        db.commit()
    response = _post(c, f"/signage/{sid}/passive",
                     {"building_id": other_id, "floor_id": floor, "node_id": origin}, edit)
    assert response.status_code == 422
    assert client().post(f"/signage/{sid}/passive", data={"building_id": building}).status_code == 400
    assert _post(c, f"/signage/room/{room}/destination", {}).status_code == 303
    assert "Bürgerbüro Passiv" not in client().get(f"/signage/view/{sid}").text


def test_static_direction_uses_manual_arrow_without_graph(place):
    c = _admin()
    sid, edit = _setup(c, place, "sign_direction")
    building, _, _, _ = place
    response = _post(c, f"/signage/{sid}/passive", {
        "building_id": building, "manual_label": "Ausgang zum Innenhof", "manual_arrow": "left",
        "manual_only": "1",
    }, edit)
    assert response.status_code == 303, response.text
    page = client().get(f"/signage/view/{sid}").text
    assert "Ausgang zum Innenhof" in page and "Links" in page
    assert "Bürgerbüro Passiv" not in page


def test_room_rename_updates_live_projection_without_republishing(place):
    c = _admin()
    sid, _ = _setup(c, place, "sign_building")
    _, _, room, _ = place
    result = _post(c, f"/signage/structure/room/{room}",
                   {"name": "P1A", "label": "Bürgerservice aktualisiert", "accessible": "1"})
    assert result.status_code == 303
    page = client().get(f"/signage/view/{sid}").text
    assert "Bürgerservice aktualisiert" in page and '>P1A</span>' in page
    assert "Bürgerbüro Passiv" not in page


def test_passive_building_floor_and_corridor_honor_exclusions(place):
    """Root cause: passive room projection previously ignored consented offices."""
    from app.signage_models import SignageOffice
    from test_signage_rooms_picker import _person

    c = _admin()
    _, _, room, _ = place
    acker = _person("Berta Acker", "display-acker")
    zander = _person("Anton Zander", "display-zander")
    private = _person("Clara Privat", "display-private")
    inactive = _person("Emil Inaktiv", "display-inactive")

    with SessionLocal() as db:
        from app.db import User
        db.add_all([
            SignageOffice(user_id=acker, room_id=room, public=True, is_primary=True),
            SignageOffice(user_id=zander, room_id=room, public=True, is_primary=True),
            SignageOffice(user_id=private, room_id=room, public=False, display_visible=False, is_primary=True),
            SignageOffice(user_id=inactive, room_id=room, public=True, is_primary=True),
        ])
        db.get(User, inactive).active = False
        db.commit()

    directory = _screen(c, "Personenverzeichnis", kind="directory")
    # Default widget layout for this fixture is set on creation; publishing it
    # directly leaves that layout intact, unlike the generic _screen helper.
    with SessionLocal() as db:
        db.get(SignageScreen, directory).visibility = "public"
        db.commit()
    directory_url = f"/signage/view/{directory}"
    directory_html = client().get(directory_url).text
    assert "Berta Acker" in directory_html and "Anton Zander" in directory_html
    assert "Clara Privat" not in directory_html and "Emil Inaktiv" not in directory_html

    for kind in ("sign_building", "sign_floor", "sign_corridor"):
        screen_id, _ = _setup(c, place, kind)
        html = client().get(f"/signage/view/{screen_id}").text
        assert "Bürgerbüro Passiv" in html
        assert '<th scope="col">Raum</th>' in html and ">P1</span>" in html
        assert "Berta Acker" in html and "Anton Zander" in html
        assert html.index("Berta Acker") < html.index("Anton Zander")
        assert "Clara Privat" not in html and "Emil Inaktiv" not in html
        assert "Auf dieser Anzeige sichtbare Ansprechpersonen" in html

    # Consent revoked: the *next request* must no longer contain the name.
    with SessionLocal() as db:
        db.scalar(select(SignageOffice).where(SignageOffice.user_id == acker)).display_visible = False
        db.commit()
    html = client().get(f"/signage/view/{screen_id}").text
    assert "Berta Acker" not in html and "Anton Zander" in html
    directory_html = client().get(directory_url).text
    assert "Berta Acker" not in directory_html and "Anton Zander" in directory_html

    # An archived building must no longer expose the still-consented person.
    with SessionLocal() as db:
        db.get(SignageBuilding, place[0]).active = False
        db.commit()
    assert "Anton Zander" not in client().get(directory_url).text
    assert "Anton Zander" not in client().get(f"/signage/view/{screen_id}").text



def test_public_person_requires_separate_public_room_release(place):
    """Opting into the directory does not override room publication approval."""
    from app.signage_models import SignageOffice, SignagePublicDestination
    from test_signage_rooms_picker import _person

    c = _admin()
    person_id = _person("Tina Geschützt", "display-protected")
    building, floor, room, origin = place
    with SessionLocal() as db:
        db.add(SignageOffice(user_id=person_id, room_id=room, public=True))
        db.commit()

    result = _post(c, "/signage/new", {
        "name": "Unveröffentlichte Zimmer", "kind": "sign_building",
        "building_id": building, "floor_id": floor, "node_id": origin, "facing": "north"
    })
    assert result.status_code == 303, result.text
    sid = int(result.headers["location"].split("/")[2])
    with SessionLocal() as db:
        db.get(SignageScreen, sid).visibility = "public"
        db.commit()
    html = client().get(f"/signage/view/{sid}").text
    assert "Tina Geschützt" not in html
    _post(c, f"/signage/room/{room}/destination", {"listed": "1"})
    assert "Tina Geschützt" in client().get(f"/signage/view/{sid}").text
    # Withdrawing room publicity immediately hides the entire destination.
    _post(c, f"/signage/room/{room}/destination", {"listed": "0"})
    assert "Tina Geschützt" not in client().get(f"/signage/view/{sid}").text


@pytest.mark.parametrize("design", ["modern", "vg_classic", "civic"])
def test_room_first_display_omits_placeholder_direction(place, design):
    import json
    c = _admin()
    sid, edit = _setup(c, place, "sign_building")
    _, _, room, _ = place
    with SessionLocal() as db:
        db.get(SignageScreen, sid).theme_json = json.dumps({"design": design})
        db.commit()
    assert _post(c, f"/signage/{sid}/destination", {"room_id": room, "arrow": "none"}, edit).status_code == 303
    page = client().get(f"/signage/view/{sid}")
    assert page.status_code == 200
    assert "sd-target-directory sd-target-has-room" in page.text
    assert '<table class="sd-target-table"' in page.text
    assert '<th scope="col">Raum</th>' in page.text
    assert '<th scope="row"><span class="sd-target-room">P1</span></th>' in page.text
    assert "Raum P1" not in page.text and "Bürgerbüro Passiv" in page.text
    assert 'class="sd-target-direction-cell"' not in page.text
    assert "sd-target-route-label" not in page.text
    assert 'class="sd-target-arrow"' not in page.text
    assert _post(c, f"/signage/{sid}/destination", {"room_id": room, "arrow": "right"}, edit).status_code == 303
    directed = client().get(f"/signage/view/{sid}").text
    assert "sd-target-has-direction sd-target-has-room" in directed
    assert 'class="sd-target-arrow"' in directed and "Rechts" in directed
    assert '<th scope="col" class="sd-target-direction-cell">Richtung</th>' in directed



def test_public_default_and_account_opt_out_survive_room_moves(place):
    from sqlalchemy import null
    from app import signage, signage_offices
    from app.signage_models import SignageOffice, SignageDevice, SignageLink, SignagePublicDestination
    from conftest import login
    from test_signage_rooms_picker import _person

    admin = _admin()
    screen_id, _ = _setup(admin, place, "sign_building")
    _, floor, room, _ = place
    public_url = f"/signage/view/{screen_id}"
    new = _person("Neuzugang Sichtbar", "display-optout-move")
    legacy_default = _person("Alt Ohne Extra", "display-legacy-default")
    opted_out = _person("Alt Zurückgezogen", "display-legacy-hidden")
    legacy_public = _person("Alt Freigegeben", "display-legacy-public")
    token = "synthetic-test-token-for-display-00000"
    with SessionLocal() as db:
        signage_offices.assign(db, user_id=new, room_id=room)
        db.add_all([
            SignageOffice(user_id=legacy_default, room_id=room, public=False, display_visible=null()),
            SignageOffice(user_id=opted_out, room_id=room, public=True, display_visible=False),
            SignageOffice(user_id=legacy_public, room_id=room, public=True, display_visible=null()),
        ])
        device = SignageDevice(screen_id=screen_id, name="Testgerät", secret_hash=signage.digest(token))
        moved_room = SignageRoom(floor_id=floor, number="P-MOVE", name="Raummarker nach Umzug")
        db.add_all([device, moved_room]); db.flush()
        device_id, moved_id = device.id, moved_room.id
        db.add(SignagePublicDestination(room_id=moved_id, label="Raummarker nach Umzug"))
        db.commit()

    browser = client()
    html = browser.get(public_url).text
    assert "Neuzugang Sichtbar" in html and "Alt Freigegeben" in html
    assert "Alt Ohne Extra" in html
    assert "Alt Zurückgezogen" not in html and "Bürgerbüro Passiv" in html
    headers = {"Authorization": f"Bearer {token}"}
    paths = [f"/signage/api/device/{device_id}/{suffix}" for suffix in ("display", "manifest")]
    for path in paths:
        assert browser.get(path).status_code == 403
        response = browser.get(path, headers=headers)
        assert response.status_code == 200 and "Neuzugang Sichtbar" in response.text

    own = login("display-optout-move-sgpicker@example.org", "person-pass-123")
    profile = own.get("/profile")
    assert "Namen überall ausblenden" in profile.text
    assert "Zusatzfreigabe" not in profile.text
    preference = "/profile/signage/name-visibility"
    assert own.post(preference, data={"signage_names_visible": "0"}).status_code == 400
    assert own.post(preference, data={"csrf": csrf_of(profile.text), "signage_names_visible": "0"}).status_code == 303

    with SessionLocal() as db:
        old = db.scalar(select(SignageOffice).where(SignageOffice.user_id == new))
        signage_offices.remove(db, old)
        signage_offices.assign(db, user_id=new, room_id=moved_id)
        signage_offices.assign(db, user_id=new, room_id=room)
        db.commit()
    assert "Neuzugang Sichtbar" not in browser.get(public_url).text
    assert "Raummarker nach Umzug" in browser.get(public_url).text
    assert "Neuzugang Sichtbar" not in admin.get(f"/signage/{screen_id}/preview").text
    assert "Neuzugang Sichtbar" not in browser.get(paths[1], headers=headers).text

    assert own.post(preference, data={"csrf": csrf_of(own.get("/profile").text),
                                      "signage_names_visible": "1"}).status_code == 303
    assert "Neuzugang Sichtbar" in browser.get(public_url).text
    with SessionLocal() as db:
        screen = db.get(SignageScreen, screen_id)
        screen.visibility = "private"
        db.commit()
    assert browser.get(public_url).status_code == 404
    assert "Neuzugang Sichtbar" in admin.get(f"/signage/{screen_id}/preview").text
    assert "Neuzugang Sichtbar" in browser.get(paths[1], headers=headers).text
    assert "Alt Ohne Extra" in browser.get(paths[1], headers=headers).text
    assert "Alt Zurückgezogen" not in browser.get(paths[1], headers=headers).text

    link_token = "synthetic-test-token-for-link-00000001"
    with SessionLocal() as db:
        db.get(SignageScreen, screen_id).visibility = "link"
        db.add(SignageLink(screen_id=screen_id, token_hash=signage.digest(link_token),
                           expires_at=utcnow() + timedelta(hours=1)))
        db.commit()
    link_browser = client()
    assert link_browser.get(f"/signage/access/{screen_id}").status_code == 404
    linked = link_browser.get(f"/signage/l/{screen_id}/{link_token}", follow_redirects=True)
    assert linked.status_code == 200
    assert "Alt Freigegeben" in linked.text and "Neuzugang Sichtbar" in linked.text
    assert "Alt Ohne Extra" in linked.text and "Alt Zurückgezogen" not in linked.text
    assert own.post(preference, data={"csrf": csrf_of(own.get("/profile").text),
                                      "signage_names_visible": "0"}).status_code == 303
    assert "Neuzugang Sichtbar" not in link_browser.get(f"/signage/access/{screen_id}").text
    assert own.post(preference, data={"csrf": csrf_of(own.get("/profile").text),
                                      "signage_names_visible": "1"}).status_code == 303

    with SessionLocal() as db:
        screen = db.get(SignageScreen, screen_id)
        screen.visibility = "public"
        db.delete(db.get(SignagePublicDestination, room))
        db.delete(db.get(SignagePublicDestination, moved_id))
        db.commit()
    html = browser.get(public_url).text
    assert "Neuzugang Sichtbar" not in html and "Raummarker nach Umzug" not in html
    assert "Raummarker nach Umzug" not in browser.get(paths[1], headers=headers).text

    preview_url = f"/signage/{screen_id}/preview"
    assert "Neuzugang Sichtbar" not in admin.get(preview_url).text
    with SessionLocal() as db:
        db.get(SignageScreen, screen_id).visibility = "private"
        db.commit()
    preview = admin.get(preview_url).text
    assert "Neuzugang Sichtbar" in preview and "Raummarker nach Umzug" in preview
    assert "Neuzugang Sichtbar" not in browser.get(preview_url, follow_redirects=False).text
    assert "Neuzugang Sichtbar" not in browser.get(paths[1], headers=headers).text
    assert own.post(preference, data={"csrf": csrf_of(own.get("/profile").text),
                                      "signage_names_visible": "0"}).status_code == 303
    preview = admin.get(preview_url).text
    assert "Neuzugang Sichtbar" not in preview and "Raummarker nach Umzug" not in preview


def test_signage_upgrade_does_not_promote_legacy_flags(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from app import db as database

    scratch = create_engine(f"sqlite:///{tmp_path / 'legacy.sqlite3'}")
    try:
        database.Base.metadata.create_all(scratch)
        with scratch.begin() as conn:
            conn.exec_driver_sql("ALTER TABLE signage_offices DROP COLUMN display_visible")
            conn.exec_driver_sql("ALTER TABLE users DROP COLUMN signage_names_visible")
            conn.exec_driver_sql("INSERT INTO signage_offices VALUES (1, 1, 1, 1, 0), (2, 2, 1, 1, 1)")
        monkeypatch.setattr(database, "engine", scratch)
        database._migrate()
        database._migrate()
        with scratch.connect() as conn:
            rows = conn.exec_driver_sql("SELECT public, display_visible FROM signage_offices ORDER BY id").all()
            columns = conn.exec_driver_sql("PRAGMA table_info(users)").all()
        assert rows == [(0, None), (1, None)]
        assert next(row for row in columns if row[1] == "signage_names_visible")[3:5] == (1, "1")
    finally:
        scratch.dispose()


def test_private_floor_target_is_explicit_and_never_part_of_released_displays(place):
    from app import signage
    from app.signage_models import (SignageDevice, SignageInternalFloorTarget, SignageLink,
                                    SignageOffice, SignagePublicDestination)
    from test_signage_rooms_picker import _person

    c = _admin()
    building, floor, _, _ = place
    created = _post(c, "/signage/new", {"name": "Private Testetage", "kind": "sign_floor",
                                        "building_id": building, "floor_id": floor})
    assert created.status_code == 303
    edit = created.headers["location"]
    sid = int(edit.split("/")[2])
    preview = f"/signage/{sid}/preview"
    save = f"/signage/{sid}/internal-floor-target"
    label = "Interner benannter Prüfraum"
    token = "synthetic-private-floor-device-auth-00000"
    link_token = "synthetic-private-floor-link-token-00000"
    opted_out = _person("Nicht sichtbare Musterperson", "internal-target-optout")
    with SessionLocal() as db:
        other_building = SignageBuilding(name="Separates Gebäude")
        db.add(other_building)
        db.flush()
        elsewhere = SignageFloor(building_id=other_building.id, name="Anderes Gebäude")
        db.add(elsewhere)
        later = SignageFloor(building_id=building, name="Anderes Geschoss", level=1)
        db.add(later)
        db.flush()
        target = SignageRoom(floor_id=floor, number="IN-01", name=label)
        excluded = SignageRoom(floor_id=later.id, number="IN-02", name="Anderer Bereich bleibt draußen")
        foreign = SignageRoom(floor_id=elsewhere.id, number="IN-03", name="Fremdes Gebäude")
        device = SignageDevice(screen_id=sid, name="Testgerät", secret_hash=signage.digest(token))
        db.add_all([target, excluded, foreign, device])
        db.flush()
        target_id, excluded_id, foreign_id, device_id, later_id = target.id, excluded.id, foreign.id, device.id, later.id
        db.add(SignageOffice(user_id=opted_out, room_id=target_id, public=True, display_visible=False))
        db.add(SignageLink(screen_id=sid, token_hash=signage.digest(link_token),
                           expires_at=utcnow() + timedelta(hours=1)))
        db.commit()

    browser = client()
    assert label not in c.get(preview).text
    studio = c.get(edit).text.split('id="internal-floor-targets"', 1)[1]
    assert label in studio and "Anderer Bereich bleibt draußen" not in studio
    assert "Fremdes Gebäude" not in studio
    for invalid_id in (excluded_id, foreign_id):
        assert _post(c, save, {"room_id": invalid_id, "action": "add"}, edit).status_code == 422
    assert _post(c, f"/signage/{sid}/special", {"room_id": target_id, "published": "1"}, edit).status_code == 422
    assert c.post(save, data={"room_id": target_id, "action": "add"}).status_code == 400
    assert browser.get(preview).status_code != 200
    assert _post(c, save, {"room_id": target_id, "action": "add"}, edit).status_code == 303
    assert _post(c, save, {"room_id": target_id, "action": "add"}, edit).status_code == 303
    private = c.get(preview).text
    assert label in private and "IN-01" in private and "Nicht sichtbare Musterperson" not in private
    assert label in _post(c, f"/signage/{sid}/preview-live", {"kind": "sign_floor"}, edit).text
    headers = {"Authorization": f"Bearer {token}"}
    for path in ("display", "manifest"):
        response = browser.get(f"/signage/api/device/{device_id}/{path}", headers=headers)
        assert response.status_code == 200 and label not in response.text and "IN-01" not in response.text
    with SessionLocal() as db:
        assert db.get(SignagePublicDestination, target_id) is None
        assert db.get(SignageInternalFloorTarget, (sid, target_id)) is not None
        db.get(SignageRoom, target_id).floor_id = later_id
        db.commit()
    assert label not in c.get(preview).text
    assert _post(c, save, {"room_id": target_id, "action": "add"}, edit).status_code == 422
    with SessionLocal() as db:
        db.get(SignageRoom, target_id).floor_id = floor
        db.get(SignageScreen, sid).visibility = "public"
        db.commit()
    assert label not in c.get(preview).text
    assert label not in browser.get(f"/signage/view/{sid}").text
    assert _post(c, save, {"room_id": target_id, "action": "add"}, edit).status_code == 404
    with SessionLocal() as db:
        db.get(SignageScreen, sid).visibility = "link"
        db.commit()
    linked = browser.get(f"/signage/l/{sid}/{link_token}", follow_redirects=True)
    assert linked.status_code == 200 and label not in linked.text and "IN-01" not in linked.text
    with SessionLocal() as db:
        db.get(SignageScreen, sid).visibility = "private"
        db.get(SignageBuilding, building).active = False
        db.commit()
    assert label not in c.get(preview).text
    assert _post(c, save, {"room_id": target_id, "action": "add"}, edit).status_code == 422
    with SessionLocal() as db:
        db.get(SignageBuilding, building).active = True
        db.commit()
    assert _post(c, save, {"room_id": target_id, "action": "remove"}, edit).status_code == 303
    assert label not in c.get(preview).text
