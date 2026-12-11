"""Isolated fixtures for the passive-signage browser smoke test."""
import json
from datetime import timedelta

from sqlalchemy import select
from app.db import Organization, SessionLocal, User, init_db, set_setting, utcnow
from app.org_models import OrgMembership
from app.main import app
from app.security import hash_password
from app.signage_models import (SignageBuilding, SignageDestinationOverride, SignageFloor,
                                SignageOffice, SignagePassiveConfig, SignagePublicDestination,
                                SignageRoom, SignageScreen, SignageSpecial, SignageWayEdge, SignageWayNode)

init_db()
with SessionLocal() as db:
    set_setting(db, "module_signage", "1")
    db.add(User(name="Signage-Redaktion", email="signage@example.org",
                password_hash=hash_password("browser-test-password"), permissions="signage_manage"))
    root = Organization(name="Verwaltung", kind="verwaltung")
    db.add(root); db.flush()
    team = Organization(name="Service", kind="team", parent_id=root.id)
    finance = Organization(name="Finanzen", kind="team", parent_id=root.id)
    db.add_all([team, finance]); db.flush()
    for name, address, org_id in [
        ("Anja Zander", "anja-sg@example.org", team.id),
        ("Lars Berg", "lars-sg@example.org", team.id),
        ("Tina Bereich", "tina-sg@example.org", finance.id),
    ]:
        worker = User(name=name, email=address, password_hash=hash_password("browser-test-password"))
        db.add(worker); db.flush()
        db.add(OrgMembership(user_id=worker.id, org_id=org_id, is_primary=True))
        building = SignageBuilding(name="Rathaus")
    db.add(building)
    db.flush()
    floor = SignageFloor(building_id=building.id, name="Erdgeschoss")
    db.add(floor)
    db.flush()
    room = SignageRoom(floor_id=floor.id, number="01", name="Bürgerbüro")
    db.add(room)
    db.flush()
    start = SignageWayNode(floor_id=floor.id, label="Eingang", x_pct=20, y_pct=50)
    destination = SignageWayNode(floor_id=floor.id, room_id=room.id, label="Zimmer 01", x_pct=60, y_pct=50)
    db.add_all([start, destination])
    db.flush()
    db.add(SignageWayEdge(from_node_id=start.id, to_node_id=destination.id))
    # A legacy explicit public name still appears in the directory even
    # before the destination is released. Browser-created assignments are
    # eligible only after the separate room publication.
    public_user = db.scalar(select(User).where(User.email == "anja-sg@example.org"))
    db.add(SignageOffice(user_id=public_user.id, room_id=room.id,
                         public=True, is_primary=True))
    annex = SignageBuilding(name="Standort Otterberg")
    db.add(annex)
    db.flush()
    floors = [SignageFloor(building_id=annex.id, name=label, level=i) for i, label in
              enumerate(("3. Obergeschoss", "4. Obergeschoss"), start=3)]
    db.add_all(floors)
    db.flush()
    names = ("Bürgerservice für Melde- und Passangelegenheiten", "Wohngeld und Wohnberechtigung",
             "Verkehrsangelegenheiten und Sondernutzung", "Soziale Leistungen und Familienberatung",
             "Standesamt und Eheschließungen", "Gemeindekasse und Vollstreckung",
             "Bauverwaltung und Genehmigungsverfahren", "Rentenberatung und Versicherungsfragen")
    rooms = [SignageRoom(floor_id=floors[i // 4].id, number=f"N-{i+1:02d}", name=name)
             for i, name in enumerate(names)]
    db.add_all(rooms)
    db.flush()
    db.add_all(SignagePublicDestination(room_id=room.id) for room in rooms)
    for i, name in enumerate(("Marlène Löwenstein-Sommer", "Alexander Schmitt-Birkenfeld",
                              "Katharina Winter-Neumann")):
        staff = User(name=name, email=f"annex-{i}@example.org", password_hash=public_user.password_hash)
        db.add(staff)
        db.flush()
        db.add(SignageOffice(user_id=staff.id, room_id=rooms[0].id, public=True, is_primary=True))
    floor_sign = SignageScreen(id=130, name="Wegweiser", kind="sign_floor", visibility="public")
    db.add(floor_sign)
    db.flush()
    db.add(SignagePassiveConfig(screen_id=floor_sign.id, building_id=annex.id, floor_id=floors[0].id))
    for i, design in enumerate(("modern", "vg_classic", "civic")):
        db.add(SignageScreen(id=120 + i, name="Standort Otterberg · Bürgerservice · Terminübersicht",
                             kind="info", visibility="public", layout_json='["message"]',
                             theme_json=json.dumps({"design": design})))
        for overlay in (False, True):
            sid = 101 + i * 2 + overlay
            db.add(SignageScreen(id=sid, name="Standort Otterberg · 3. Obergeschoss · Geschossübersicht", kind="sign_building",
                                 visibility="public", theme_json=json.dumps({"design": design})))
            db.flush()
            db.add(SignagePassiveConfig(screen_id=sid, building_id=annex.id))
            db.add(SignageDestinationOverride(screen_id=sid, room_id=rooms[0].id, arrow="left"))
            if overlay:
                now = utcnow()
                db.add(SignageSpecial(screen_id=sid, room_id=rooms[-1].id, preset="event",
                                      title="Heute: zusätzliche Beratung", message="Termine bitte am Empfang bestätigen lassen.",
                                      priority=50, starts_at=now-timedelta(hours=1),
                                      ends_at=now+timedelta(hours=1), published=True, mode="overlay"))
    db.add(SignageScreen(id=107, name="Deaktivierte Testanzeige", kind="info",
                         visibility="public", enabled=False))
    db.add(SignageScreen(id=108, name="Besucherverzeichnis Test", kind="directory",
                         visibility="public", layout_json='["directory"]'))
    db.commit()
