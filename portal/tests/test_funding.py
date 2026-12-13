"""Actual portal requests exercise default-off and exact funding boundaries."""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from hashlib import sha256
from threading import Barrier, local
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app import dms
from app.db import DmsAccess, DmsArea, DmsFile, DmsRecord, Organization, Setting, User
from app.funding_models import (
    FundingDeadlineComparison, FundingDeadlineComparisonWithdrawal, FundingDeadlineCorrection,
    FundingDeadlineConfirmation, FundingDeadlineConfirmationWithdrawal, FundingDeadlineDraft, FundingDeadlineReview,
    FundingEvidenceDraft,
    FundingEvent, FundingObligation, FundingObligationSourceRevision, FundingObligationSourceWithdrawal,
    FundingProcedure, FundingProject,
)
from app.org_models import OrgAudit, OrgMembership, OrgRoleGrant, OrgState
from app.security import hash_password
from conftest import csrf_of, login, settings

ROOT = "/foerdercockpit"
ADMIN = ("admin@example.org", "admin-passwort-123")
PASSWORD = "finanz-fixture-123"


@pytest.fixture
def funding_fixture(db):
    suffix = uuid4().hex[:8]
    vg = Organization(name=f"Muster-VG {suffix}", kind="vg")
    db.add(vg)
    db.flush()
    og = Organization(name=f"Muster-OG {suffix}", kind="og", parent_id=vg.id)
    other = Organization(name=f"Musterstadt {suffix}", kind="stadt")
    unit = Organization(name=f"Kämmerei {suffix}", kind="fachbereich", parent_id=vg.id)
    db.add_all([og, other, unit])
    db.flush()
    subunit = Organization(name=f"Fachamt {suffix}", kind="fachbereich", parent_id=og.id)
    db.add(subunit)
    users = [User(email=f"funding-{i}-{suffix}@example.org", name=f"Testperson {i}", permissions=p,
                  password_hash=hash_password(PASSWORD))
             for i, p in enumerate(("", "", "", "users,org_roles"))]
    db.add_all(users)
    db.flush()
    db.add_all([
        OrgRoleGrant(org_id=vg.id, user_id=users[0].id, role="funding_capture", include_children=False),
        OrgRoleGrant(org_id=vg.id, user_id=users[1].id, role="funding_read", include_children=False),
        OrgRoleGrant(org_id=og.id, user_id=users[2].id, role="funding_capture", include_children=False),
        OrgMembership(org_id=other.id, user_id=users[1].id),
    ])
    db.commit()
    try:
        yield vg, og, other, unit, subunit, users
    finally:
        ids = [vg.id, og.id, other.id, unit.id, subunit.id]
        projects = select(FundingProject.id).where(FundingProject.applicant_id.in_(ids))
        db.execute(delete(FundingEvent).where(FundingEvent.project_id.in_(projects)))
        procedures = select(FundingProcedure.id).where(FundingProcedure.project_id.in_(projects))
        drafts = select(FundingEvidenceDraft.id).where(FundingEvidenceDraft.procedure_id.in_(procedures))
        deadlines = select(FundingDeadlineDraft.id).where(FundingDeadlineDraft.evidence_id.in_(drafts))
        obligations = select(FundingObligation.id).where(FundingObligation.deadline_id.in_(deadlines))
        db.execute(delete(FundingObligationSourceWithdrawal).where(
            FundingObligationSourceWithdrawal.obligation_id.in_(obligations)))
        db.execute(delete(FundingObligationSourceRevision).where(
            FundingObligationSourceRevision.obligation_id.in_(obligations)))
        db.execute(delete(FundingObligation).where(FundingObligation.deadline_id.in_(deadlines)))
        db.execute(delete(FundingDeadlineConfirmationWithdrawal).where(
            FundingDeadlineConfirmationWithdrawal.deadline_id.in_(deadlines)))
        db.execute(delete(FundingDeadlineConfirmation).where(
            FundingDeadlineConfirmation.deadline_id.in_(deadlines)))
        db.execute(delete(FundingDeadlineComparisonWithdrawal).where(
            FundingDeadlineComparisonWithdrawal.before_id.in_(deadlines)))
        db.execute(delete(FundingDeadlineComparison).where(FundingDeadlineComparison.before_id.in_(deadlines)))
        db.execute(delete(FundingDeadlineCorrection).where(FundingDeadlineCorrection.previous_id.in_(deadlines)))
        db.execute(delete(FundingDeadlineDraft).where(FundingDeadlineDraft.evidence_id.in_(drafts)))
        db.execute(delete(FundingEvidenceDraft).where(FundingEvidenceDraft.procedure_id.in_(procedures)))
        db.execute(delete(FundingProcedure).where(FundingProcedure.project_id.in_(projects)))
        db.execute(delete(FundingProject).where(FundingProject.applicant_id.in_(ids)))
        for model in (OrgAudit, OrgMembership, OrgRoleGrant):
            db.execute(delete(model).where(model.org_id.in_(ids)))
        db.execute(delete(Organization).where(Organization.id.in_(ids)))
        db.execute(delete(User).where(User.id.in_([u.id for u in users])))
        db.commit()
        settings(module_funding="0")


def connect(user):
    return login(user.email, PASSWORD)


def post_project(c, body, unit, title):
    return c.post(ROOT + "/neu", data={"body": body, "unit": unit, "title": title,
                                      "csrf": csrf_of(c.get("/").text)})


def test_default_and_disabled_module_hides_entry_and_all_routes(db, funding_fixture):
    *_, users = funding_fixture
    fixture_setting = db.get(Setting, "module_funding")
    assert fixture_setting.value == "0"
    c = connect(users[0])
    assert c.get(ROOT).status_code == 404
    assert ROOT not in c.get("/module").text
    db.delete(fixture_setting)
    db.commit()
    from app.main import _module_cache
    _module_cache["at"] = 0.0
    assert c.get(ROOT + "/neu").status_code == 404
    settings(module_funding="1")
    assert c.get(ROOT).status_code == 200
    assert ROOT in c.get("/module").text
    settings(module_funding="0")
    assert c.get(ROOT + "/" + uuid4().hex).status_code == 404


def test_scope_applies_to_choices_list_counts_direct_access_and_mutations(db, funding_fixture):
    vg, og, other, unit, subunit, users = funding_fixture
    settings(module_funding="1")
    c, reader, neighbor, registrar = map(connect, users)
    admin = login(*ADMIN)
    assert admin.get(ROOT).status_code == 403
    assert ROOT not in admin.get("/module").text
    assert registrar.get(ROOT).status_code == 403
    form = c.get(ROOT + "/neu").text
    assert unit.name in form and subunit.name not in form and other.name not in form
    assert c.post(ROOT + "/neu", data={"title": "Ohne CSRF", "body": vg.id, "unit": unit.id}).status_code == 400
    invalid = post_project(c, vg.id, subunit.id, "Meine Eingabe bleibt")
    assert invalid.status_code == 422 and "Meine Eingabe bleibt" in invalid.text
    assert subunit.name not in invalid.text
    assert post_project(c, og.id, subunit.id, "Außerhalb des Mandats").status_code == 422

    created = post_project(c, vg.id, unit.id, "Nur VG: Schulwegsicherung")
    assert created.status_code == 303
    link = created.headers["location"]
    secret = post_project(neighbor, og.id, subunit.id, "Nur OG: Spielplatzsanierung")
    assert secret.status_code == 303
    page = reader.get(ROOT)
    assert page.headers["cache-control"] == "no-store"
    assert "1 Vorhaben" in page.text and "Schulwegsicherung" in page.text and "Spielplatzsanierung" not in page.text
    assert "0 Vorhaben" in reader.get(ROOT, params={"q": "Spielplatzsanierung"}).text
    assert "0 Vorhaben" in reader.get(ROOT, params={"body": og.id}).text
    assert reader.get(secret.headers["location"]).status_code == 404
    assert reader.get(ROOT + "/neu").status_code == 403
    assert reader.get(link).status_code == 200
    assert reader.post(link + "/verfahren", data={"csrf": csrf_of(reader.get(link).text)}).status_code == 403
    assert neighbor.post(link + "/verfahren", data={"csrf": csrf_of(neighbor.get(ROOT).text)}).status_code == 404

    unit.active = False
    db.commit()
    assert reader.get(link).status_code == 404
    assert "0 Vorhaben" in reader.get(ROOT).text
    vg.active = False
    db.commit()
    assert reader.get(ROOT).status_code == 403
    assert neighbor.get(ROOT).status_code == 403  # broken/inactive ancestry denies rather than widens
    assert ROOT not in reader.get("/module").text
    users[2].active = False
    db.commit()
    assert neighbor.get(ROOT).status_code in (303, 403)


def test_duplicate_procedure_warns_only_within_project_and_can_be_kept_separate(db, funding_fixture):
    vg, _, _, unit, _, users = funding_fixture
    settings(module_funding="1")
    c = connect(users[0])
    link = post_project(c, vg.id, unit.id, "Vorhaben mit ähnlichen Verfahren").headers["location"]
    sibling = post_project(c, vg.id, unit.id, "Anderes Vorhaben").headers["location"]
    csrf = csrf_of(c.get(link).text)
    entry = dict(csrf=csrf, version=1, program="Förderprogramm Radweg", authority="Förderstelle Beispiel",
                 file_number="RAD-01")
    assert c.post(link + "/verfahren", data=entry).status_code == 303
    assert c.post(sibling + "/verfahren", data=entry).status_code == 303
    assert c.post(link + "/verfahren", data=dict(entry, version=2, file_number="RAD-02")).status_code == 303
    project_id = link.rsplit("/", 1)[-1]
    procedures = select(FundingProcedure).where(FundingProcedure.project_id == project_id)
    events = select(FundingEvent).where(FundingEvent.project_id == project_id,
                                        FundingEvent.action == "procedure_added")
    similar = dict(entry, version=3, program="förderprogramm  radweg", file_number="")
    warn = c.post(link + "/verfahren", data=similar)
    assert warn.status_code == 409
    assert "Möglicher Doppeleintrag" in warn.text and "Separates Verfahren speichern" in warn.text
    assert 'value="förderprogramm  radweg"' in warn.text
    assert len(db.scalars(procedures).all()) == len(db.scalars(events).all()) == 2
    token = re.search(r'name="duplicate_confirmation" value="([a-f0-9]{64})"', warn.text).group(1)
    changed = c.post(link + "/verfahren", data=dict(similar, duplicate_confirmation=token, file_number="RAD-02"))
    assert changed.status_code == 409 and "Möglicher Doppeleintrag" in changed.text
    assert len(db.scalars(procedures).all()) == len(db.scalars(events).all()) == 2
    assert c.post(link + "/verfahren", data=dict(similar, duplicate_confirmation=token)).status_code == 303
    assert len(db.scalars(procedures).all()) == len(db.scalars(events).all()) == 3
    replay = c.post(link + "/verfahren", data=dict(similar, duplicate_confirmation=token))
    assert replay.status_code == 409 and "inzwischen geändert" in replay.text
    assert len(db.scalars(procedures).all()) == len(db.scalars(events).all()) == 3


def test_procedure_uses_optimistic_version_and_atomic_audit(db, funding_fixture):
    vg, _, _, unit, _, users = funding_fixture
    settings(module_funding="1")
    c = connect(users[0])
    link = post_project(c, vg.id, unit.id, "Internes Testvorhaben").headers["location"]
    csrf = csrf_of(c.get(link).text)
    entry = dict(csrf=csrf, version=1, program="Programm Test", authority="Fördergeber Test", file_number="TEST-001")
    invalid = c.post(link + "/verfahren", data=dict(entry, authority=""))
    assert invalid.status_code == 422 and "Programm Test" in invalid.text
    assert c.post(link + "/verfahren", data=entry).status_code == 303
    stale = c.post(link + "/verfahren", data=dict(entry, program="Nicht gespeicherter Test"))
    assert stale.status_code == 409 and "Nicht gespeicherter Test" in stale.text
    detail = c.get(link)
    assert "TEST-001" in detail.text and "Förderverfahren erfasst" in detail.text
    assert "Nicht gespeicherter Test" not in detail.text
    pid = link.rsplit("/", 1)[-1]
    assert len(list(db.scalars(select(FundingProcedure).where(FundingProcedure.project_id == pid)))) == 1
    assert list(db.scalars(select(FundingEvent.action).where(FundingEvent.project_id == pid)
                           .order_by(FundingEvent.id))) == ["created", "procedure_added"]


@pytest.mark.parametrize("role", ("funding_read", "funding_review"))
def test_existing_org_role_admin_issues_and_revokes_exact_mandates(db, funding_fixture, role):
    vg, _, _, unit, _, users = funding_fixture
    settings(module_funding="1")
    recipient = users[3]
    admin = login(*ADMIN)
    manager = connect(recipient)

    def grant(c, node, target, action="role", **extra):
        state = db.get(OrgState, 1)
        db.refresh(state)
        return c.post("/admin/organization", data=dict(csrf=csrf_of(c.get("/").text), version=state.version,
                      action=action, org_id=node.id, role=role, target=target,
                      include_children="1", **extra))

    assert grant(manager, vg, "user:" + str(recipient.id)).status_code == 403
    assert grant(admin, unit, "user:" + str(recipient.id)).status_code == 422
    assert grant(admin, vg, "group:1").status_code == 422
    assert grant(admin, vg, "user:" + str(recipient.id)).status_code == 303
    row = db.scalar(select(OrgRoleGrant).where(OrgRoleGrant.user_id == recipient.id))
    assert row.include_children is False
    assert manager.get(ROOT).status_code == 200
    from app.main import _can_manage
    assert not _can_manage(recipient, users[0])  # delegated account admin cannot take over a funded account
    assert grant(manager, vg, "user:" + str(recipient.id), action="role_remove", grant=row.id).status_code == 403
    assert grant(admin, vg, "user:" + str(recipient.id), action="role_remove", grant=row.id).status_code == 303
    assert manager.get(ROOT).status_code == 403
    # Malformed legacy/imported grants must not imply inherited or unit access.
    db.expunge(row)
    db.add_all([
        OrgRoleGrant(org_id=vg.id, user_id=recipient.id, role="funding_read", include_children=True),
        OrgRoleGrant(org_id=unit.id, user_id=recipient.id, role="funding_read", include_children=False),
    ])
    db.commit()
    assert manager.get(ROOT).status_code == 403


def test_unit_change_retains_applicant_rights_and_records_only_real_changes(db, funding_fixture):
    vg, og, _, unit, subunit, users = funding_fixture
    settings(module_funding="1")
    c, reader, neighbor, _ = map(connect, users)
    link = post_project(c, vg.id, unit.id, "Interner Zuständigkeitswechsel").headers["location"]
    edit_link = link + "/zustaendigkeit"
    org_page = c.get(edit_link)
    assert org_page.status_code == 200 and subunit.name not in org_page.text
    data = {"csrf": csrf_of(org_page.text), "version": 1, "unit": vg.id}
    assert c.post(edit_link, data=dict(data, csrf="")).status_code == 400
    assert reader.get(edit_link).status_code == 403
    assert reader.post(edit_link, data=dict(data, csrf=csrf_of(reader.get(link).text))).status_code == 403
    assert neighbor.get(edit_link).status_code == 404
    assert neighbor.post(edit_link, data=dict(data, csrf=csrf_of(neighbor.get(ROOT).text))).status_code == 404
    invalid = c.post(edit_link, data=dict(data, unit=subunit.id))
    assert invalid.status_code == 422 and subunit.name not in invalid.text
    assert c.post(edit_link, data=dict(data, unit=unit.id)).status_code == 303
    assert c.post(edit_link, data=data).status_code == 303
    stale = c.post(edit_link, data=dict(data, unit=unit.id))
    assert stale.status_code == 409 and "Nach Prüfung Einheit speichern" in stale.text
    assert f'value="{unit.id}" selected' in stale.text
    pid = link.rsplit("/", 1)[-1]
    db.expire_all()
    project = db.get(FundingProject, pid)
    assert (project.applicant_id, project.unit_id, project.version) == (vg.id, vg.id, 2)
    events = list(db.scalars(select(FundingEvent).where(FundingEvent.project_id == pid).order_by(FundingEvent.id)))
    assert [e.action for e in events] == ["created", "unit_changed"]
    assert (events[1].previous_unit_id, events[1].next_unit_id, events[1].actor_id) == (unit.id, vg.id, users[0].id)
    assert f"von {unit.name} zu {vg.name}" in reader.get(link).text
    unit.parent_id = og.id
    db.commit()
    assert unit.name not in reader.get(link).text
    assert "Zuständige Einheit geändert" in reader.get(link).text


def test_new_unit_history_columns_are_nullable_for_legacy_rows(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from app import db as database

    scratch = create_engine(f"sqlite:///{tmp_path / 'old.sqlite3'}")
    try:
        database.Base.metadata.create_all(scratch)
        with scratch.begin() as conn:
            conn.exec_driver_sql("DROP TABLE funding_events")
            conn.exec_driver_sql("""CREATE TABLE funding_events (
                id INTEGER NOT NULL PRIMARY KEY,
                project_id VARCHAR(32) NOT NULL REFERENCES funding_projects(id) ON DELETE RESTRICT,
                actor_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
                action VARCHAR(32) NOT NULL,
                at DATETIME NOT NULL
            )""")
            conn.exec_driver_sql("INSERT INTO funding_events (id, project_id, action, at) VALUES (1, 'fixture', 'created', '2026-01-01')")
        monkeypatch.setattr(database, "engine", scratch)
        database._migrate()
        database._migrate()
        with scratch.connect() as conn:
            assert conn.exec_driver_sql(
                "SELECT action, previous_unit_id, next_unit_id FROM funding_events"
            ).one() == ("created", None, None)
            targets = {row[3]: (row[2], row[6]) for row in conn.exec_driver_sql(
                "PRAGMA foreign_key_list(funding_events)"
            ) if row[3] in ("previous_unit_id", "next_unit_id")}
        assert targets == {"previous_unit_id": ("organizations", "SET NULL"),
                           "next_unit_id": ("organizations", "SET NULL")}
    finally:
        scratch.dispose()


def test_unit_change_rolls_back_audit_if_version_changes_during_request(db, funding_fixture, monkeypatch):
    from app import routes_funding
    from app.db import SessionLocal

    vg, _, _, unit, _, users = funding_fixture
    settings(module_funding="1")
    c = connect(users[0])
    link = post_project(c, vg.id, unit.id, "Test vor paralleler Änderung").headers["location"]
    pid = link.rsplit("/", 1)[-1]
    original_audit = routes_funding.audit

    def audit_after_parallel_edit(session, project, user, action, **changes):
        with SessionLocal() as parallel:
            parallel.get(FundingProject, pid).title = "Parallel gespeichert"
            parallel.commit()
        original_audit(session, project, user, action, **changes)

    monkeypatch.setattr(routes_funding, "audit", audit_after_parallel_edit)
    csrf = csrf_of(c.get(link).text)
    response = c.post(link + "/zustaendigkeit", data=dict(csrf=csrf, version=1, unit=vg.id))
    assert response.status_code == 409 and "Parallel gespeichert" in response.text
    project = db.get(FundingProject, pid)
    assert project.unit_id == unit.id and project.version == 2
    assert list(db.scalars(select(FundingEvent.action).where(FundingEvent.project_id == pid))) == ["created"]


def test_program_source_stays_scoped_and_preserves_review_state(db, funding_fixture):
    vg, og, _, unit, subunit, users = funding_fixture
    settings(module_funding="1")
    editor, reader, neighbor, _ = map(connect, users)
    link = post_project(editor, vg.id, unit.id, "Interne Quelle").headers["location"]
    other = post_project(neighbor, og.id, subunit.id, "Anderes Vorhaben").headers["location"]
    form = editor.get(link)
    assert editor.post(link + "/verfahren", data={
        "csrf": csrf_of(form.text), "version": 1, "program": "Fiktives Programm", "authority": "Musterstelle",
    }).status_code == 303
    pid = link.rsplit("/", 1)[-1]
    procedure = db.scalar(select(FundingProcedure).where(FundingProcedure.project_id == pid))
    key = f"/verfahren/{procedure.id}/quelle"
    url = link + key
    assert neighbor.get(other + key).status_code == 404
    assert neighbor.get(url).status_code == 404
    assert reader.get(url).status_code == 403
    response = editor.get(url)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    data = {"csrf": csrf_of(response.text), "version": 2, "url": "https://foerderung.example.org/programm",
            "checked": "2024-01-15"}
    assert editor.post(url, data=dict(data, csrf="")).status_code == 400
    assert reader.post(url, data=dict(data, csrf=csrf_of(reader.get(link).text))).status_code == 403
    for supplied_url in ("javascript:alert(1)", "http://example.org", "https://user@example.org",
                         "https://127.0.0.1", "https://foo.example.org:8443", "https://foo\\example.org",
                         "https://example.org/\nabc"):
        assert editor.post(url, data=dict(data, url=supplied_url)).status_code == 422
    for bad_date in ("2999-01-15", "2024-02-31", "24-1-2"):
        assert editor.post(url, data=dict(data, checked=bad_date)).status_code == 422
    assert editor.post(url, data=dict(data, url="")).status_code == 422
    assert editor.post(url, data=data).status_code == 303
    stale = editor.post(url, data=dict(data, url="https://neue.example.org/programm"))
    assert stale.status_code == 409 and "https://neue.example.org/programm" in stale.text
    db.expire_all()
    assert procedure.program_source_url == data["url"]
    assert procedure.program_source_checked.isoformat() == data["checked"]
    assert db.get(FundingProject, pid).version == 3
    assert list(db.scalars(select(FundingEvent.action).where(FundingEvent.project_id == pid))) == [
        "created", "procedure_added", "program_source_changed",
    ]
    text = reader.get(link).text
    assert data["url"] in text and "15.01.2024" in text
    assert "Programmquelle bearbeiten" not in text and data["url"] not in neighbor.get(ROOT).text
    assert editor.post(url, data=dict(data, version=3, url="", checked="")).status_code == 303
    db.expire_all()
    assert procedure.program_source_url is None and procedure.program_source_checked is None


def test_program_source_columns_migrate_legacy_data_idempotently(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from app import db as database

    scratch = create_engine(f"sqlite:///{tmp_path / 'old-procedures.sqlite3'}")
    try:
        database.Base.metadata.create_all(scratch)
        with scratch.begin() as conn:
            conn.exec_driver_sql("DROP TABLE funding_procedures")
            conn.exec_driver_sql("""CREATE TABLE funding_procedures (
                id VARCHAR(32) NOT NULL PRIMARY KEY, project_id VARCHAR(32) NOT NULL,
                program VARCHAR(200) NOT NULL, authority VARCHAR(200) NOT NULL, file_number VARCHAR(80) NOT NULL
            )""")
            conn.exec_driver_sql("INSERT INTO funding_procedures VALUES ('test', 'parent', 'Altprogramm', 'Behörde', '')")
        monkeypatch.setattr(database, "engine", scratch)
        database._migrate()
        database._migrate()
        with scratch.connect() as conn:
            assert conn.exec_driver_sql(
                "SELECT program, program_source_url, program_source_checked, status FROM funding_procedures"
            ).one() == ("Altprogramm", None, None, "unclassified")
    finally:
        scratch.dispose()

def test_procedure_status_is_internal_scoped_and_versioned(db, funding_fixture):
    vg, og, _, unit, subunit, users = funding_fixture
    settings(module_funding="1")
    editor, reader, neighbor, registrar = map(connect, users)
    link = post_project(editor, vg.id, unit.id, "Interner Stand").headers["location"]
    other = post_project(neighbor, og.id, subunit.id, "Andere Körperschaft").headers["location"]
    for name in ("Programm A", "Programm B"):
        page = editor.get(link)
        version = re.search(r'name="version" value="(\d+)"', page.text).group(1)
        assert editor.post(link + "/verfahren", data={
            "csrf": csrf_of(page.text), "version": version, "program": name, "authority": "Musterstelle",
        }).status_code == 303
    project_id = link.rsplit("/", 1)[-1]
    first, second = db.scalars(select(FundingProcedure).where(
        FundingProcedure.project_id == project_id).order_by(FundingProcedure.program)).all()
    url = f"{link}/verfahren/{first.id}/status"
    other_url = f"{other}/verfahren/{first.id}/status"
    assert first.status == second.status == "unclassified"
    assert reader.get(url).status_code == 403
    assert neighbor.get(url).status_code == neighbor.get(other_url).status_code == 404
    assert registrar.get(url).status_code == 403
    page = editor.get(url)
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    csrf = csrf_of(page.text)
    data = {"csrf": csrf, "version": "3", "procedure_status": "submitted"}
    assert editor.post(url, data=dict(data, csrf="")).status_code == 400
    assert reader.post(url, data=dict(data, csrf=csrf_of(reader.get(link).text))).status_code == 403
    assert neighbor.post(other_url, data=dict(data, csrf=csrf_of(neighbor.get(other).text))).status_code == 404
    invalid = editor.post(url, data=dict(data, procedure_status="automatically sent"))
    assert invalid.status_code == 422 and "gültigen internen Status" in invalid.text
    result = editor.post(url, data=data)
    assert result.status_code == 303 and result.headers["location"] == f"{link}#procedure-{first.id}"
    stale = editor.post(url, data=dict(data, procedure_status="closed"))
    assert stale.status_code == 409 and "Aktuell gespeichert:" in stale.text
    assert re.search(r'value="closed"\s+selected', stale.text)
    assert editor.post(url, data=dict(data, version="4")).status_code == 303  # same value: no event/version bump
    assert editor.post(url, data=dict(data, version="4", procedure_status="unclassified")).status_code == 303
    db.expire_all()
    assert first.status == second.status == "unclassified"
    audit = db.scalars(select(FundingEvent).where(
        FundingEvent.project_id == project_id, FundingEvent.action == "procedure_status_changed"
    ).order_by(FundingEvent.id)).all()
    assert [(e.procedure_id, e.previous_status, e.next_status) for e in audit] == [
        (first.id, "unclassified", "submitted"), (first.id, "submitted", "unclassified"),
    ]
    assert db.get(FundingProject, project_id).version == 5
    reader_page = reader.get(link)
    assert "Einreichung dokumentiert" in reader_page.text and "Status ändern" not in reader_page.text
    assert "Einreichung dokumentiert" not in neighbor.get(other).text
    settings(module_funding="0")
    assert editor.get(url).status_code == 404


def test_named_assignments_use_current_membership_and_exact_capture_mandate(db, funding_fixture):
    vg, og, other, unit, subunit, users = funding_fixture
    owner, deputy, neighbor, registrar = users
    settings(module_funding="1")
    c, reader, foreign = map(connect, [owner, deputy, neighbor])
    project_url = post_project(c, vg.id, unit.id, "Muster-Fördervorhaben").headers["location"]
    url = project_url + "/personen"
    assert reader.get(url).status_code == 403
    assert foreign.get(url).status_code == 404
    assert c.post(url, data={"lead": owner.id}).status_code == 400
    db.add_all([OrgMembership(org_id=unit.id, user_id=u.id) for u in users])
    db.commit()

    def update(lead, backup, version=1):
        return c.post(url, data={"csrf": csrf_of(c.get(url).text), "version": version,
                                 "lead": lead, "deputy": backup})

    choices = c.get(url).text
    assert f'value="{owner.id}" ' in choices
    assert f'value="{deputy.id}" ' not in choices  # read only, despite membership
    assert f'value="{neighbor.id}" ' not in choices  # capture in another body
    assert update(deputy.id, "").status_code == 422
    assert update(neighbor.id, "").status_code == 422
    assert update("", owner.id).status_code == 422
    assert update(owner.id, owner.id).status_code == 422

    db.add(OrgRoleGrant(org_id=vg.id, user_id=deputy.id, role="funding_capture", include_children=False))
    db.commit()
    assert update(owner.id, deputy.id).status_code == 303
    project_id = project_url.rsplit("/", 1)[1]
    row = db.get(FundingProject, project_id)
    assert (row.lead_id, row.deputy_id, row.version) == (owner.id, deputy.id, 2)
    assert update(owner.id, deputy.id).status_code == 409
    assert update(owner.id, deputy.id, version=2).status_code == 303
    events = list(db.scalars(select(FundingEvent).where(FundingEvent.project_id == row.id)))
    assert {(e.action, e.previous_assignee_id, e.next_assignee_id) for e in events} == {
        ("created", None, None), ("lead_changed", None, owner.id), ("deputy_changed", None, deputy.id),
    }

    db.execute(delete(OrgRoleGrant).where(OrgRoleGrant.user_id == deputy.id,
                 OrgRoleGrant.org_id == vg.id, OrgRoleGrant.role == "funding_capture"))
    db.commit()
    assert reader.get(url).status_code == 403
    page = reader.get(project_url)
    assert page.status_code == 200 and "<dt>Vertretung</dt><dd class=\"mb-0\">Zuordnung prüfen</dd>" in page.text
    assert update(owner.id, deputy.id, version=2).status_code == 422

    move = project_url + "/zustaendigkeit"
    assert c.post(move, data={"csrf": csrf_of(c.get(move).text), "version": 2, "unit": vg.id}).status_code == 303
    db.expire_all()
    assert (row.unit_id, row.lead_id, row.deputy_id, row.version) == (vg.id, None, None, 3)
    audit = list(db.scalars(select(FundingEvent).where(
        FundingEvent.project_id == row.id, FundingEvent.next_assignee_id.is_(None))))
    assert {(e.action, e.previous_assignee_id) for e in audit if e.previous_assignee_id} == {
        ("lead_changed", owner.id), ("deputy_changed", deputy.id),
    }


def test_assignment_columns_migrate_legacy_projects_and_events(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from app import db as database

    scratch = create_engine(f"sqlite:///{tmp_path / 'old-assignments.sqlite3'}")
    try:
        database.Base.metadata.create_all(scratch)
        with scratch.begin() as conn:
            conn.exec_driver_sql("DROP TABLE funding_events")
            conn.exec_driver_sql("DROP TABLE funding_projects")
            conn.exec_driver_sql("""CREATE TABLE funding_projects (
                id VARCHAR(32) NOT NULL PRIMARY KEY, title VARCHAR(200) NOT NULL,
                applicant_id INTEGER NOT NULL, unit_id INTEGER NOT NULL, version INTEGER NOT NULL
            )""")
            conn.exec_driver_sql("INSERT INTO funding_projects VALUES ('fixture', 'Altprojekt', 1, 1, 3)")
            conn.exec_driver_sql("""CREATE TABLE funding_events (
                id INTEGER NOT NULL PRIMARY KEY, project_id VARCHAR(32) NOT NULL,
                action VARCHAR(32) NOT NULL, at DATETIME NOT NULL
            )""")
            conn.exec_driver_sql("INSERT INTO funding_events VALUES (1, 'fixture', 'created', '2026-01-01')")
        monkeypatch.setattr(database, "engine", scratch)
        database._migrate()
        database._migrate()
        with scratch.connect() as conn:
            assert conn.exec_driver_sql(
                "SELECT version, lead_id, deputy_id FROM funding_projects"
            ).one() == (3, None, None)
            assert conn.exec_driver_sql(
                "SELECT action, previous_assignee_id, next_assignee_id, reviewed_version FROM funding_events"
            ).one() == ("created", None, None, None)
    finally:
        scratch.dispose()


def test_review_mandate_is_independent_and_confirms_only_current_project(db, funding_fixture):
    vg, og, _, unit, subunit, (owner, reviewer, foreign, _) = funding_fixture
    settings(module_funding="1")
    capture, review, other = map(connect, [owner, reviewer, foreign])
    path = post_project(capture, vg.id, unit.id, "Prüfvorhaben").headers["location"]
    outside = post_project(other, og.id, subunit.id, "Fremdvorhaben").headers["location"]
    assert capture.post(path + "/pruefung", data={"csrf":csrf_of(capture.get(path).text),"version":"1"}).status_code == 403
    db.add_all([
        OrgRoleGrant(org_id=vg.id,user_id=reviewer.id,role="funding_review",include_children=False),
        OrgRoleGrant(org_id=og.id,user_id=foreign.id,role="funding_review",include_children=False),
    ])
    db.commit()
    assert "Prüfung intern vermerken" in review.get(path).text
    assert review.get(ROOT + "/neu").status_code == 403
    assert review.get(outside).status_code == 404
    assert review.post(outside + "/pruefung", data={"csrf":csrf_of(review.get(path).text),"version":"1"}).status_code == 404
    assert review.post(path + "/pruefung", data={"version":"1"}).status_code == 400
    token = csrf_of(review.get(path).text)
    assert review.post(path + "/pruefung", data={"csrf":token,"version":"1"}).status_code == 303
    assert review.post(path + "/pruefung", data={"csrf":token,"version":"1"}).status_code == 409
    assert "aktuellen Vorhabenstands" in capture.get(path).text
    event = db.scalar(select(FundingEvent).where(FundingEvent.action == "project_reviewed"))
    assert event.reviewed_version == 2 and event.actor_id == reviewer.id
    assert capture.post(path + "/verfahren", data={
        "csrf":csrf_of(capture.get(path).text), "version":"2", "program":"Musterförderung", "authority":"Beispielstelle"
    }).status_code == 303
    viewed = review.get(path).text
    assert "Prüfung intern vermerken" in viewed and "Interne Prüfung vermerkt" in viewed
    assert "aktuellen Vorhabenstands" not in viewed
    db.add(OrgRoleGrant(org_id=vg.id,user_id=reviewer.id,role="funding_capture",include_children=False))
    db.commit()
    assert review.post(path + "/pruefung", data={"csrf":token,"version":"3"}).status_code == 403


def test_funding_pagination_preserves_filters_and_mandate_counts(db, funding_fixture):
    from html import unescape

    vg, og, _, unit, subunit, users = funding_fixture
    settings(module_funding="1")
    query = "Ausbau & Wege"
    db.add_all([FundingProject(title=f"{query} {i:03}", applicant_id=vg.id, unit_id=unit.id)
                for i in range(101)])
    db.add_all([
        FundingProject(title=f"{query} Nur fremde Körperschaft", applicant_id=og.id, unit_id=subunit.id),
        FundingProject(title="Anderer Bereichstitel", applicant_id=vg.id, unit_id=unit.id),
    ])
    db.commit()
    reader = connect(users[1])
    first = reader.get(ROOT, params={"q": query, "body": vg.id})
    assert first.status_code == 200 and "101 Vorhaben" in first.text
    assert "Seite 1 von 3" in first.text
    next_link = unescape(re.search(r'href="([^"]*)" rel="next"', first.text)[1])
    second = reader.get(next_link)
    assert "Seite 2 von 3" in second.text and "101 Vorhaben" in second.text
    assert "Ausbau &amp; Wege 050" in second.text
    assert "Ausbau &amp; Wege 000" not in second.text
    assert "Nur fremde Körperschaft" not in second.text and "Anderer Bereichstitel" not in second.text
    third = reader.get(ROOT, params={"q": query, "body": vg.id, "seite": "999"})
    assert "Seite 3 von 3" in third.text and "Ausbau &amp; Wege 100" in third.text
    assert 'rel="next"' not in third.text and 'rel="prev"' in third.text
    denied = reader.get(ROOT, params={"body": og.id, "seite": "3"})
    assert "0 Vorhaben" in denied.text and 'rel="next"' not in denied.text
    invalid = reader.get(ROOT, params={"q": query, "body": vg.id, "seite": "-1"})
    assert invalid.status_code == 200 and "Seite 1 von 3" in invalid.text


def test_revoking_funding_mandates_applies_to_already_open_forms(db, funding_fixture):
    vg, _, _, unit, _, (owner, reviewer, _, _) = funding_fixture
    settings(module_funding="1")
    capture, review = map(connect, [owner, reviewer])
    db.add_all([
        OrgRoleGrant(org_id=vg.id, user_id=owner.id, role="funding_read", include_children=False),
        OrgRoleGrant(org_id=vg.id, user_id=reviewer.id, role="funding_review", include_children=False),
    ])
    db.commit()

    project = post_project(capture, vg.id, unit.id, "Vorhaben mit Mandatswechsel").headers["location"]
    capture_page = capture.get(project)
    review_page = review.get(project)
    assert capture_page.status_code == review_page.status_code == 200
    assert "Zuständige Einheit ändern" in capture_page.text
    assert "Prüfung intern vermerken" in review_page.text
    capture_token = csrf_of(capture_page.text)
    review_token = csrf_of(review_page.text)
    project_id = project.rsplit("/", 1)[1]

    db.execute(delete(OrgRoleGrant).where(
        OrgRoleGrant.org_id == vg.id,
        OrgRoleGrant.user_id == owner.id,
        OrgRoleGrant.role == "funding_capture",
    ))
    db.execute(delete(OrgRoleGrant).where(
        OrgRoleGrant.org_id == vg.id,
        OrgRoleGrant.user_id == reviewer.id,
        OrgRoleGrant.role == "funding_review",
    ))
    db.commit()

    assert capture.post(project + "/verfahren", data={
        "csrf": capture_token, "version": "1", "program": "Verspätet", "authority": "Muster",
    }).status_code == 403
    assert review.post(project + "/pruefung", data={"csrf": review_token, "version": "1"}).status_code == 403
    after_capture = capture.get(project)
    after_review = review.get(project)
    assert after_capture.status_code == after_review.status_code == 200
    assert "Zuständige Einheit ändern" not in after_capture.text
    assert "Prüfung intern vermerken" not in after_review.text
    assert "1 Vorhaben" in capture.get(ROOT).text and "1 Vorhaben" in review.get(ROOT).text

    db.expire_all()
    assert db.get(FundingProject, project_id).version == 1
    assert db.scalar(select(FundingProcedure).where(FundingProcedure.project_id == project_id)) is None
    assert list(db.scalars(select(FundingEvent.action).where(FundingEvent.project_id == project_id))) == ["created"]

@pytest.fixture
def funding_dms_module(db):
    from app.main import _module_cache

    saved = db.get(Setting, "module_dms")
    previous = saved.value if saved is not None else None
    try:
        settings(module_dms="1")
        yield
    finally:
        db.expire_all()
        if previous is None:
            current = db.get(Setting, "module_dms")
            if current is not None:
                db.delete(current)
                db.commit()
            _module_cache["at"] = 0.0
        else:
            settings(module_dms=previous)


def test_dms_draft_is_an_exact_private_reference_not_a_deadline(db, funding_fixture, funding_dms_module):
    vg, og, _, unit, subunit, users = funding_fixture
    settings(module_funding="1")
    capture, reader, neighbor = map(connect, users[:3])
    root = post_project(capture, vg.id, unit.id, "Belegprobe").headers["location"]
    other = post_project(neighbor, og.id, subunit.id, "Anderes Vorhaben").headers["location"]
    def make_procedure(client, link):
        assert client.post(link + "/verfahren", data={
            "csrf": csrf_of(client.get(link).text), "version": "1",
            "program": "Förderprogramm", "authority": "Musterstelle",
        }).status_code == 303
        return db.scalar(select(FundingProcedure).where(
            FundingProcedure.project_id == link.rsplit("/", 1)[-1])).id
    procedure_id = make_procedure(capture, root)
    other_procedure = make_procedure(neighbor, other)
    path = f"{root}/verfahren/{procedure_id}/belege"

    area = DmsArea(name="Ablage Förder-Test")
    db.add(area)
    db.flush()
    record, sibling = (DmsRecord(area_id=area.id, title=title) for title in ("Bescheidakte", "Andere Akte"))
    db.add_all([record, sibling, DmsAccess(area_id=area.id, user_id=users[0].id, level=dms.READ)])
    db.flush()
    payload = b"%PDF-1.4\n%%EOF"
    file = DmsFile(record_id=record.id, name="Interner-Beleg.pdf", file="1" * 24 + ".pdf",
                   sha256=sha256(payload).hexdigest(), mime="application/pdf")
    db.add(file)
    db.flush()
    file_path = dms.files_dir(record.id) / file.file
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(payload)
    db.commit()
    rel = f"/dms/r/{record.id}/files/{file.id}"
    data = {"csrf": csrf_of(capture.get(root).text), "file_link": rel, "version": "2",
            "kind": "amendment", "citation": "Seite 7 — interner Text",
            "issued": "2025-03-17", "received": "2025-03-19"}
    history = select(FundingEvent.id).where(FundingEvent.project_id == root.rsplit("/", 1)[-1]).order_by(FundingEvent.id)
    previous_events = list(db.scalars(history))
    try:
        assert capture.post(path, data=dict(data, version="1")).status_code == 409
        invalid = capture.post(path, data=dict(data, issued="2025-02-31"))
        assert invalid.status_code == 422 and "Seite 7" in invalid.text
        assert "Nur einen internen DMS-Dateilink und gültige Datumsangaben verwenden." in invalid.text
        assert capture.post(path, data=dict(data, file_link="https://example.net" + rel)).status_code == 422
        assert capture.post(path, data=dict(data, file_link=f"/dms/r/{sibling.id}/files/{file.id}")).status_code == 404
        assert capture.post(f"{root}/verfahren/{other_procedure}/belege", data=data).status_code == 404
        assert reader.post(path, data=dict(data, csrf=csrf_of(reader.get(root).text))).status_code == 403
        assert capture.post(path, data=data).status_code == 303
        assert capture.post(path, data=data).status_code == 409
        db.expire_all()
        draft = db.scalar(select(FundingEvidenceDraft).where(FundingEvidenceDraft.procedure_id == procedure_id))
        assert draft.file_id == file.id and draft.source_key == file.file and draft.source_digest == file.sha256
        project = db.get(FundingProject, root.rsplit("/", 1)[-1])
        assert project.version == 2  # no hidden draft signal in project state or history
        assert db.get(FundingProcedure, procedure_id).status == "unclassified"
        assert list(db.scalars(history)) == previous_events
        download = f"{path}/{draft.id}/datei"
        deadline = f"{path}/{draft.id}/frist-entwuerfe"
        date_form = {"csrf": data["csrf"], "version": "2", "due_on": "2028-02-29", "citation": "Friststelle 9"}
        assert "2028-02-29" not in capture.get(root).text
        assert capture.post(deadline, data=dict(date_form, version="1")).status_code == 409
        for changes in ({"due_on": ""}, {"due_on": "2026-02-29"}, {"due_on": "14 Tage"},
                        {"citation": ""}, {"citation": "x" * 161}, {"citation": ["Teil A", "Teil B"]}):
            response = capture.post(deadline, data=dict(date_form, **changes))
            assert response.status_code == 422 and 'role="alert"' in response.text
        assert db.scalar(select(FundingDeadlineDraft.id).where(FundingDeadlineDraft.evidence_id == draft.id)) is None
        assert capture.post(deadline, data={k: v for k, v in date_form.items() if k != "csrf"}).status_code == 400
        assert capture.post(f"{root}/verfahren/{other_procedure}/belege/{draft.id}/frist-entwuerfe",
                            data=date_form).status_code == 404
        assert neighbor.post(f"{other}/verfahren/{other_procedure}/belege/{draft.id}/frist-entwuerfe",
                             data=dict(date_form, csrf=csrf_of(neighbor.get(other).text))).status_code == 404
        assert capture.post(path, data=dict(data, kind="application")).status_code == 303
        separate = db.scalar(select(FundingEvidenceDraft).where(
            FundingEvidenceDraft.procedure_id == procedure_id, FundingEvidenceDraft.kind == "application"
        ))
        assert capture.post(f"{path}/{separate.id}/frist-entwuerfe", data=date_form).status_code == 404
        assert capture.post(deadline, data=date_form).status_code == 303
        assert capture.post(deadline, data=date_form).status_code == 303
        assert capture.post(deadline, data=dict(date_form, due_on="2028-03-01", citation="Friststelle 11")).status_code == 303
        db.expire_all()
        saved_dates = db.scalars(select(FundingDeadlineDraft).where(
            FundingDeadlineDraft.evidence_id == draft.id
        ).order_by(FundingDeadlineDraft.due_on)).all()
        assert [(d.due_on.isoformat(), d.citation) for d in saved_dates] == [
            ("2028-02-29", "Friststelle 9"), ("2028-03-01", "Friststelle 11")
        ]
        assert project.version == 2 and list(db.scalars(history)) == previous_events
        assert db.get(FundingProcedure, procedure_id).status == "unclassified"
        own = capture.get(root)
        assert all(t in own.text for t in ("Nicht bestätigt", "29.02.2028", "Friststelle 9", "Friststelle 11"))
        assert own.headers["cache-control"] == "no-store"
        assert "Friststelle 9" not in reader.get(root).text
        assert reader.post(deadline, data=dict(date_form, csrf=csrf_of(reader.get(root).text))).status_code == 403

        assert all(t in own.text for t in (download, file.name, "Seite 7", "17.03.2025", "19.03.2025"))
        response = capture.get(download)
        assert response.content == payload and response.headers["cache-control"] == "private, no-store"
        assert response.headers["content-disposition"].startswith("attachment")
        no_dms = reader.get(root)
        assert all(t not in no_dms.text for t in (draft.id, file.name, "Seite 7", "Interne Belegentwürfe"))
        assert reader.get(download).status_code == 404
        assert neighbor.get(download).status_code == 404

        grant = DmsAccess(area_id=area.id, user_id=users[1].id, level=dms.READ)
        db.add(grant)
        db.commit()
        assert reader.get(download).content == payload and file.name in reader.get(root).text
        scoped_reader = reader.get(root).text
        assert "Friststelle 9" in scoped_reader and "Als Fristentwurf vormerken" not in scoped_reader
        # Exact funding review alone must not reveal or review a DMS-backed record.
        reviewer_grant = OrgRoleGrant(org_id=vg.id, user_id=users[3].id,
                                      role="funding_review", include_children=False)
        db.add(reviewer_grant)
        db.commit()
        reviewer = connect(users[3])
        target = f"{deadline}/{saved_dates[0].id}/pruefung"
        review_form = {"version": "2", "csrf": csrf_of(reviewer.get(root).text)}
        assert "Abschrift am Bescheid geprüft" not in reviewer.get(root).text
        assert reviewer.post(target, data=review_form).status_code == 404
        assert reader.post(target, data={**review_form, "csrf": csrf_of(scoped_reader)}).status_code == 403
        assert capture.post(target, data={**review_form, "csrf": data["csrf"]}).status_code == 403

        # A change in the author's grants must not permit approving their own draft.
        author_capture = db.scalar(select(OrgRoleGrant).where(
            OrgRoleGrant.org_id == vg.id, OrgRoleGrant.user_id == users[0].id,
            OrgRoleGrant.role == "funding_capture",
        ))
        author_capture.role = "funding_review"
        db.commit()
        assert "Abschrift am Bescheid geprüft" not in capture.get(root).text
        assert capture.post(target, data={**review_form, "csrf": data["csrf"]}).status_code == 403
        author_capture.role = "funding_capture"
        access_review = DmsAccess(area_id=area.id, user_id=users[3].id, level=dms.READ)
        db.add(access_review)
        db.commit()
        assert "Abschrift am Bescheid geprüft" in reviewer.get(root).text
        assert reviewer.post(target, data={"version": "2"}).status_code == 400
        assert reviewer.post(target, data=dict(review_form, version="1")).status_code == 409
        assert reviewer.post(target, data=dict(review_form, version=["2", "2"])).status_code == 409
        foreign_source = target.replace(draft.id, separate.id)
        assert reviewer.post(foreign_source, data=review_form).status_code == 404
        assert db.get(FundingDeadlineReview, saved_dates[0].id) is None
        assert reviewer.post(target, data=review_form).status_code == 303
        assert reviewer.post(target, data=review_form).status_code == 303
        db.expire_all()
        mark = db.get(FundingDeadlineReview, saved_dates[0].id)
        assert mark is not None and mark.reviewed_by_id == users[3].id and mark.reviewed_at is not None
        assert db.get(FundingDeadlineReview, saved_dates[1].id) is None
        assert project.version == 2 and list(db.scalars(history)) == previous_events
        assert db.get(FundingProcedure, procedure_id).status == "unclassified"
        checked = "Abschrift am Bescheid geprüft, keine wirksame Frist festgelegt"
        assert checked in capture.get(root).text and checked in reader.get(root).text
        db.delete(access_review)
        db.commit()
        assert reviewer.post(target, data=review_form).status_code == 404
        assert checked not in reviewer.get(root).text and "Friststelle 9" not in reviewer.get(root).text

        db.delete(grant)
        db.commit()
        assert reader.get(download).status_code == 404 and file.name not in reader.get(root).text
        assert "Friststelle 9" not in reader.get(root).text
        db.execute(delete(DmsAccess).where(DmsAccess.area_id == area.id, DmsAccess.user_id == users[0].id))
        db.commit()
        assert capture.post(deadline, data=date_form).status_code == 404
        assert "Friststelle 9" not in capture.get(root).text
        db.add(DmsAccess(area_id=area.id, user_id=users[0].id, level=dms.READ))
        db.commit()

        settings(module_dms="0")
        assert capture.post(deadline, data=date_form).status_code == 404
        assert capture.get(download).status_code == 404 and file.name not in capture.get(root).text
        settings(module_dms="1")
        saved_key = file.file
        file.file = "2" * 24 + ".pdf"  # replacement with the same digest is a different stored identity
        replacement = file_path.with_name(file.file)
        replacement.write_bytes(payload)
        db.commit()
        assert capture.get(rel).status_code == 200
        assert capture.post(deadline, data=date_form).status_code == 404
        assert capture.get(download).status_code == 404 and file.name not in capture.get(root).text
        replacement.unlink()
        file.file = saved_key
        db.commit()
        assert capture.get(download).status_code == 200
        file_path.unlink()
        assert capture.get(download).status_code == 404 and file.name not in capture.get(root).text
    finally:
        if file_path.exists():
            file_path.unlink()
        db.rollback()
        db.execute(delete(DmsFile).where(DmsFile.record_id == record.id))
        db.execute(delete(DmsRecord).where(DmsRecord.id.in_([record.id, sibling.id])))
        db.execute(delete(DmsAccess).where(DmsAccess.area_id == area.id))
        db.delete(area)
        db.commit()


def test_deadline_comparison_requires_two_currently_readable_checked_sources(
        db, funding_fixture, funding_dms_module, monkeypatch, tmp_path):
    vg, og, _, unit, subunit, users = funding_fixture
    settings(module_funding="1")
    monkeypatch.setattr(dms, "files_dir", lambda record_id: tmp_path / str(record_id))
    capture, reader, neighbor = map(connect, users[:3])
    root = post_project(capture, vg.id, unit.id, "Fristvergleich").headers["location"]
    other = post_project(neighbor, og.id, subunit.id, "Fremder Fristvergleich").headers["location"]
    project = db.get(FundingProject, root.rsplit("/", 1)[-1])
    procedure, sibling, foreign = (
        FundingProcedure(project_id=link.rsplit("/", 1)[-1], program=title, authority="Muster")
        for link, title in ((root, "Hauptverfahren"), (root, "Nebenverfahren"), (other, "Fremdes Verfahren"))
    )
    db.add_all([procedure, sibling, foreign])
    areas = [DmsArea(name=f"Vergleich {uuid4().hex}") for _ in range(3)]
    db.add_all(areas)
    db.flush()
    records = [DmsRecord(area_id=area.id, title=label) for area, label in
               zip(areas, ("Bescheidakte", "Nachtrag I", "Nachtrag II"))]
    db.add_all(records)
    db.flush()
    files = []
    payload = b"%PDF-1.4\n%%EOF"
    for i, record in enumerate(records, 1):
        for user in users[:2] if i == 1 else users[:1]:
            grant = DmsAccess(area_id=record.area_id, user_id=user.id, level=dms.READ)
            db.add(grant)
        file = DmsFile(record_id=record.id, name=f"Beweis-{i}.pdf", file=f"{i:024d}.pdf",
                       sha256=sha256(payload).hexdigest(), mime="application/pdf")
        files.append(file)
        db.add(file)
        location = dms.files_dir(record.id)
        location.mkdir()
        (location / file.file).write_bytes(payload)
    db.flush()

    def draft_for(owner, file, kind, day, citation, *, checked=True):
        evidence = FundingEvidenceDraft(procedure_id=owner.id, record_id=file.record_id, file_id=file.id,
                                        source_digest=file.sha256, source_key=file.file, kind=kind, citation=citation,
                                        created_by_id=users[0].id)
        db.add(evidence)
        db.flush()
        draft = FundingDeadlineDraft(evidence_id=evidence.id, due_on=date(2028, 3, day),
                                     citation=citation, created_by_id=users[0].id)
        db.add(draft)
        db.flush()
        if checked:
            db.add(FundingDeadlineReview(deadline_id=draft.id, reviewed_by_id=users[3].id))
        return draft

    same_file = draft_for(procedure, files[0], "amendment", 3, "Dieselbe Datei")
    unchecked = draft_for(procedure, files[2], "amendment", 10, "Ungeprüfte Stelle", checked=False)
    unrelated = draft_for(sibling, files[1], "amendment", 11, "Anderes Verfahren")

    db.add(OrgRoleGrant(org_id=vg.id, user_id=users[3].id, role="funding_review", include_children=False))
    db.add_all(DmsAccess(area_id=r.area_id, user_id=users[3].id, level=dms.READ) for r in records)
    db.commit()
    reviewer = connect(users[3])
    source_path = f"{root}/verfahren/{procedure.id}/belege"
    capture_form = {"version": str(project.version), "csrf": csrf_of(capture.get(root).text)}
    review_form = {"version": str(project.version), "csrf": csrf_of(reviewer.get(root).text)}

    def transcribe_and_review(file, kind, day, issued_day, citation, received=""):
        # Exercise the actual author and reviewer forms, not synthetic review rows.
        assert capture.post(source_path, data={
            **capture_form, "file_link": f"/dms/r/{file.record_id}/files/{file.id}",
            "kind": kind, "citation": "", "issued": f"2028-02-{issued_day:02}", "received": received,
        }, follow_redirects=False).status_code == 303
        db.expire_all()
        source = db.scalar(select(FundingEvidenceDraft).where(
            FundingEvidenceDraft.procedure_id == procedure.id,
            FundingEvidenceDraft.file_id == file.id, FundingEvidenceDraft.kind == kind,
            FundingEvidenceDraft.citation == "",
        ))
        drafts_path = f"{source_path}/{source.id}/frist-entwuerfe"
        assert capture.post(drafts_path, data={
            **capture_form, "due_on": f"2028-03-{day:02}", "citation": citation,
        }, follow_redirects=False).status_code == 303
        draft = db.scalar(select(FundingDeadlineDraft).where(FundingDeadlineDraft.evidence_id == source.id))
        review_path = f"{drafts_path}/{draft.id}/pruefung"
        assert review_path in reviewer.get(root).text
        assert reviewer.post(review_path, data=review_form, follow_redirects=False).status_code == 303
        assert db.get(FundingDeadlineReview, draft.id).reviewed_by_id == users[3].id
        return draft

    endpoint = f"{root}/verfahren/{procedure.id}/fristvergleich"
    button = "Geprüfte Fristabschriften vergleichen"
    try:
        old = transcribe_and_review(files[0], "notice", 6, 20, "Ursprung Abschnitt 7", "2028-02-26")
        new = transcribe_and_review(files[1], "amendment", 4, 21, "Nachtrag Abschnitt 8")
        latest = transcribe_and_review(files[2], "amendment", 9, 22, "Nachtrag Abschnitt 9", "2028-02-19")
        # A reviewed transcription is not adopted by opening the page or comparing it.
        confirm_url = f"{source_path}/{old.evidence_id}/frist-entwuerfe/{old.id}/festhalten"
        assert confirm_url in reviewer.get(root).text
        assert confirm_url not in capture.get(root).text
        assert db.get(FundingDeadlineConfirmation, old.id) is None
        confirm = {**review_form, "deadline_confirmation": "yes"}
        assert reviewer.post(confirm_url, data=review_form).status_code == 422
        assert reviewer.post(confirm_url, data={**confirm, "version": "0"}).status_code == 409
        assert reviewer.post(confirm_url, data={**confirm, "csrf": "wrong"}).status_code == 400
        assert capture.post(confirm_url, data={**capture_form, "deadline_confirmation": "yes"}).status_code == 403
        assert reviewer.post(confirm_url.replace(old.id, unchecked.id), data=confirm).status_code == 404
        unchecked_url = f"{source_path}/{unchecked.evidence_id}/frist-entwuerfe/{unchecked.id}/festhalten"
        assert reviewer.post(unchecked_url, data=confirm).status_code == 404
        assert reviewer.post(confirm_url.replace(procedure.id, sibling.id), data=confirm).status_code == 404
        assert db.get(FundingDeadlineConfirmation, old.id) is None
        response = reviewer.post(confirm_url, data={**confirm, "due_on": "2040-01-01", "citation": "Ignoriert"})
        assert response.status_code == 303 and response.headers["location"].endswith("#deadline-" + old.id)
        recorded = db.get(FundingDeadlineConfirmation, old.id)
        assert recorded.confirmed_by_id == users[3].id
        recorded_at = recorded.confirmed_at
        assert reviewer.post(confirm_url, data=confirm).status_code == 303
        db.expire_all()
        assert db.get(FundingDeadlineConfirmation, old.id).confirmed_at == recorded_at
        assert db.get(FundingDeadlineDraft, old.id).due_on == date(2028, 3, 6)
        assert "Belegtes Datum intern festgehalten" in reader.get(root).text
        # The same operation may record two distinct sources without silently
        # replacing either or deciding which one is the effective obligation.
        new_confirm = f"{source_path}/{new.evidence_id}/frist-entwuerfe/{new.id}/festhalten"
        assert reviewer.post(new_confirm, data=confirm).status_code == 303
        assert len(list(db.scalars(select(FundingDeadlineConfirmation)))) == 2

        # Withdraw only this independently held date. The first reason is
        # immutable even on resubmit and does not change the checked transcription.
        date_withdraw = {**review_form, "deadline_action": "withdraw", "date_withdrawal_reason": "wrong_date"}
        latest_date_url = f"{source_path}/{latest.evidence_id}/frist-entwuerfe/{latest.id}/festhalten"
        display = "Festhalten des Datums zurückgenommen"
        assert 'name="date_withdrawal_reason"' in reviewer.get(root).text
        assert 'name="date_withdrawal_reason"' not in capture.get(root).text
        assert reviewer.post(latest_date_url, data=date_withdraw).status_code == 409
        assert reviewer.post(confirm_url, data={**date_withdraw, "date_withdrawal_reason": ["wrong_date", "wrong_evidence"]}).status_code == 422
        assert reviewer.post(confirm_url, data={**date_withdraw, "deadline_confirmation": "yes"}).status_code == 422
        assert reviewer.post(confirm_url, data={**date_withdraw, "csrf": "wrong"}).status_code == 400
        assert reviewer.post(confirm_url, data={**date_withdraw, "version": "0"}).status_code == 409
        assert capture.post(confirm_url, data={**date_withdraw, "csrf": capture_form["csrf"]}).status_code == 403
        assert reviewer.post(confirm_url.replace(procedure.id, sibling.id), data=date_withdraw).status_code == 404
        assert db.get(FundingDeadlineConfirmationWithdrawal, old.id) is None
        for reason in ("wrong_date", "wrong_evidence"):
            response = reviewer.post(confirm_url, data={**date_withdraw, "date_withdrawal_reason": reason})
            assert response.status_code == 303
        db.expire_all()
        withdrawn = db.get(FundingDeadlineConfirmationWithdrawal, old.id)
        assert withdrawn.reason == "wrong_date" and withdrawn.withdrawn_at and withdrawn.withdrawn_by_id == users[3].id
        assert db.get(FundingDeadlineConfirmation, old.id).confirmed_at == recorded_at
        assert db.get(FundingDeadlineReview, old.id) is not None
        assert db.get(FundingDeadlineConfirmationWithdrawal, new.id) is None
        assert reviewer.post(confirm_url, data=confirm).status_code == 409
        assert display in reader.get(root).text
        assert display not in neighbor.get(root).text
        assert "Falsches Datum festgehalten" in reviewer.get(root).text

        # DMS visibility and the review mandate can be revoked while the
        # form was open, including after this POST's initial source check.
        from app import routes_funding
        from app.db import SessionLocal

        latest_confirm = f"{source_path}/{latest.evidence_id}/frist-entwuerfe/{latest.id}/festhalten"
        actor_id, corp_id, latest_area_id = users[3].id, vg.id, records[2].area_id
        for revocation in ("dms", "review"):
            checked = []
            original = routes_funding.deadline_source

            def check_then_revoke(session, owner, case, evidence):
                result = original(session, owner, case, evidence)
                checked.append(result.id)
                if len(checked) == 1:
                    with SessionLocal() as revoker:
                        query = (delete(DmsAccess).where(
                            DmsAccess.area_id == latest_area_id, DmsAccess.user_id == actor_id
                        ) if revocation == "dms" else delete(OrgRoleGrant).where(
                            OrgRoleGrant.org_id == corp_id, OrgRoleGrant.user_id == actor_id,
                            OrgRoleGrant.role == "funding_review"
                        ))
                        assert revoker.execute(query).rowcount == 1
                        revoker.commit()
                return result

            with monkeypatch.context() as patch:
                patch.setattr(routes_funding, "deadline_source", check_then_revoke)
                denied_confirmation = reviewer.post(latest_confirm, data=confirm)
            assert checked == [latest.evidence_id]
            assert denied_confirmation.status_code in ((404,) if revocation == "dms" else (403, 404))
            assert latest.citation not in denied_confirmation.text
            assert db.get(FundingDeadlineConfirmation, latest.id) is None
            if revocation == "dms":
                db.add(DmsAccess(area_id=latest_area_id, user_id=actor_id, level=dms.READ))
            else:
                db.add(OrgRoleGrant(org_id=corp_id, user_id=actor_id, role="funding_review", include_children=False))
            db.commit()

        params = {"before": old.id, "after": new.id}
        # The chosen order is explicit, even when the amended date is earlier.
        detail_page = capture.get(root)
        assert endpoint in detail_page.text and button in detail_page.text
        comparison = capture.get(endpoint, params=params)
        assert comparison.status_code == 200 and comparison.headers["cache-control"] == "no-store"
        assert comparison.headers["referrer-policy"] == "no-referrer"
        assert all(t in comparison.text for t in ("06.03.2028", "04.03.2028", old.citation, new.citation,
                                                   files[0].name, files[1].name, "keine wirksame Frist"))
        assert latest.citation not in comparison.text and unchecked.citation not in comparison.text
        assert comparison.text.index(old.citation) < comparison.text.index(new.citation)
        next_comparison = capture.get(endpoint, params={"before": new.id, "after": latest.id})
        assert next_comparison.status_code == 200 and latest.citation in next_comparison.text
        order_warning = "Die bisherige Abschrift stammt aus dem später ausgestellten Dokument."
        assert "Ausstellungsdatum des Belegs" in comparison.text
        assert "Eingangsdatum" in comparison.text
        assert all(f'datetime="2028-02-{day}"' in comparison.text for day in (20, 21, 26))
        assert "Nicht erfasst" in comparison.text
        assert order_warning not in comparison.text and order_warning not in next_comparison.text
        dates_warning = "Datumsangaben prüfen: Der erfasste Eingang liegt vor der Ausstellung."
        assert detail_page.text.count(dates_warning) == 1
        assert dates_warning not in comparison.text
        assert next_comparison.text.count(dates_warning) == 1
        assert 'datetime="2028-02-19"' in next_comparison.text
        # Two amendments can be compared in either order. The selected left
        # document is flagged only by source issuance date, not the due date
        # or the date it entered the administration.
        reversed_pair = {"before": latest.id, "after": new.id}
        reverse = capture.get(endpoint, params=reversed_pair)
        assert reverse.status_code == 200 and order_warning in reverse.text
        assert reverse.text.index(latest.citation) < reverse.text.index(new.citation)
        reverse_review = reviewer.get(endpoint, params=reversed_pair)
        assert "Diesen Vergleich bestätigen" in reverse_review.text
        assert db.get(FundingDeadlineComparison, (latest.id, new.id)) is None
        for wrong in (unchecked.id, unrelated.id, uuid4().hex):
            assert capture.get(endpoint, params={**params, "after": wrong}).status_code == 404
        assert capture.get(endpoint, params={**params, "before": [old.id, old.id]}).status_code == 404
        assert capture.get(endpoint, params={"before": old.id}).status_code == 404
        for pair in ((old.id, same_file.id), (new.id, old.id), (new.id, new.id)):
            response = capture.get(endpoint, params={"before": pair[0], "after": pair[1]})
            assert response.status_code == 422 and 'role="alert"' in response.text
            assert old.citation not in response.text and new.citation not in response.text
        denied = neighbor.get(endpoint, params=params)
        assert denied.status_code == 404
        assert "Ausstellungsdatum des Belegs" not in denied.text and "26.02.2028" not in denied.text
        assert dates_warning not in denied.text
        assert capture.get(f"{root}/verfahren/{foreign.id}/fristvergleich", params=params).status_code == 404

        # Confirmation requires a separate reviewer, CSRF, the exact version and both live sources.
        history = f'id="comparison-history-{procedure.id}"'
        assert history not in detail_page.text
        label = "Diesen Vergleich bestätigen"
        assert label not in comparison.text
        review_page = reviewer.get(endpoint, params=params)
        assert review_page.status_code == 200 and label in review_page.text
        form = {**params, "version": str(project.version), "csrf": csrf_of(review_page.text)}
        assert reviewer.post(endpoint, data={**form, "csrf": "wrong"}).status_code == 400
        assert reviewer.post(endpoint, data={**form, "version": "0"}).status_code == 409
        assert capture.post(endpoint, data={**form, "csrf": csrf_of(capture.get("/").text)}).status_code == 403
        assert reviewer.post(endpoint, data={**form, "after": unchecked.id}).status_code == 404
        assert reviewer.post(endpoint, data={**form, "after": same_file.id}).status_code == 422
        assert db.get(FundingDeadlineComparison, (old.id, new.id)) is None
        withdraw = {**form, "comparison_action": "withdraw", "withdrawal_reason": "wrong_pair"}
        assert reviewer.post(endpoint, data=withdraw).status_code == 409
        for _ in range(2):
            saved = reviewer.post(endpoint, data=form, follow_redirects=False)
            assert saved.status_code == 303
            assert "Vergleich bestätigt." in reviewer.get(saved.headers["location"]).text
        row = db.get(FundingDeadlineComparison, (old.id, new.id))
        assert row.confirmed_by_id == users[3].id and row.confirmed_at
        assert "Vergleich bestätigt." in capture.get(endpoint, params=params).text
        assert "Vergleich bestätigt." not in next_comparison.text
        third = {"before": new.id, "after": latest.id}
        assert reviewer.post(endpoint, data={**form, **third}, follow_redirects=False).status_code == 303
        assert db.get(FundingDeadlineComparison, (new.id, latest.id)).confirmed_by_id == users[3].id
        # Correct the already checked amendment from the exact same evidence.
        # This is not a new selected comparison and must not change its history.
        new_stamp = db.get(FundingDeadlineReview, new.id).reviewed_at
        comparison_stamp = row.confirmed_at
        correction_url = f"{source_path}/{new.evidence_id}/frist-entwuerfe/{new.id}/korrektur"
        correction_form = {**capture_form, "due_on": "2028-03-05", "citation": "Berichtigte Stelle 8"}
        assert correction_url in capture.get(root).text
        assert correction_url not in reviewer.get(root).text
        assert capture.post(correction_url, data={**correction_form, "csrf": "wrong"}).status_code == 400
        assert capture.post(correction_url, data={**correction_form, "version": "0"}).status_code == 409
        invalid_correction = capture.post(correction_url, data={**correction_form, "due_on": "14 Tage"})
        assert invalid_correction.status_code == 422 and 'role="alert"' in invalid_correction.text
        assert capture.post(correction_url.replace(new.id, old.id), data=correction_form).status_code == 404
        unchecked_correction = f"{source_path}/{unchecked.evidence_id}/frist-entwuerfe/{unchecked.id}/korrektur"
        assert capture.post(unchecked_correction, data=correction_form).status_code == 404
        assert reviewer.post(correction_url, data={**correction_form, **review_form}).status_code == 403
        assert capture.post(correction_url, data={**correction_form, "due_on": "2028-03-04",
                                                 "citation": new.citation}).status_code == 409
        plain_draft = correction_url.rsplit("/", 2)[0]
        independent_form = {**correction_form, "due_on": "2028-03-14", "citation": "Separater Entwurf"}
        assert capture.post(plain_draft, data=independent_form).status_code == 303
        assert capture.post(correction_url, data=independent_form).status_code == 409
        assert db.get(FundingDeadlineCorrection, new.id) is None
        for _ in range(2):
            assert capture.post(correction_url, data=correction_form).status_code == 303
        db.expire_all()
        saved_correction = db.get(FundingDeadlineCorrection, new.id)
        corrected = db.get(FundingDeadlineDraft, saved_correction.successor_id)
        assert corrected.evidence_id == new.evidence_id and corrected.created_by_id == users[0].id
        assert corrected.due_on == date(2028, 3, 5) and corrected.citation == correction_form["citation"]
        assert db.get(FundingDeadlineReview, corrected.id) is None
        rejected = capture.post(correction_url, data={**correction_form, "due_on": "2028-03-06"})
        assert rejected.status_code == 409 and 'role="alert"' in rejected.text
        assert "bereits eine Korrektur" in rejected.text
        assert correction_url not in capture.get(root).text
        assert corrected.citation not in reader.get(root).text
        assert corrected.citation not in neighbor.get(root).text
        stale_pair = {"before": same_file.id, "after": new.id}
        stale_page = reviewer.get(endpoint, params=stale_pair)
        assert stale_page.status_code == 200 and label not in stale_page.text
        assert "Zu dieser Abschrift gibt es eine Korrektur" in stale_page.text
        assert reviewer.post(endpoint, data={**form, **stale_pair}).status_code == 409
        assert db.get(FundingDeadlineComparison, (same_file.id, new.id)) is None
        stale_detail = reviewer.get(root).text
        assert f'<option value="{new.id}">' not in stale_detail
        assert f'<option value="{corrected.id}">' not in stale_detail
        assert f'{endpoint}?before={old.id}&amp;after={new.id}' in stale_detail
        assert "Vergleich enthält eine korrigierte Abschrift" in stale_detail
        assert "Zur Korrektur" in reviewer.get(root).text
        assert reviewer.post(f"{plain_draft}/{corrected.id}/pruefung", data=review_form).status_code == 303
        assert db.get(FundingDeadlineReview, corrected.id).reviewed_by_id == users[3].id
        assert f'<option value="{corrected.id}">' in reviewer.get(root).text
        corrected_pair = {"before": same_file.id, "after": corrected.id}
        assert label in reviewer.get(endpoint, params=corrected_pair).text
        assert reviewer.post(endpoint, data={**form, **corrected_pair}, follow_redirects=False).status_code == 303
        assert db.get(FundingDeadlineReview, new.id).reviewed_at == new_stamp
        assert db.get(FundingDeadlineComparison, (old.id, new.id)).confirmed_at == comparison_stamp
        assert db.get(FundingDeadlineComparison, (old.id, corrected.id)) is None
        assert new.due_on == date(2028, 3, 4)
        first_link = f'{endpoint}?before={old.id}&amp;after={new.id}'
        second_link = f'{endpoint}?before={new.id}&amp;after={latest.id}'
        all_visible = capture.get(root).text
        assert history in all_visible and first_link in all_visible and second_link in all_visible
        assert all_visible.index(second_link) < all_visible.index(first_link)
        assert history not in reader.get(root).text
        assert history not in neighbor.get(root).text
        author_grant = db.scalar(select(OrgRoleGrant).where(OrgRoleGrant.user_id == users[0].id,
                                                           OrgRoleGrant.role == "funding_capture"))
        author_grant.role = "funding_review"
        db.commit()
        assert capture.post(endpoint, data={**form, "csrf": csrf_of(capture.get("/").text)}).status_code == 403
        author_grant.role = "funding_capture"
        db.commit()

        # A visible side, or two drafts from one file, must not reveal the other side.
        assert button not in reader.get(root).text
        denied = reader.get(endpoint, params=params)
        assert denied.status_code == 404 and old.citation not in denied.text and new.citation not in denied.text
        grant = DmsAccess(area_id=records[1].area_id, user_id=users[1].id, level=dms.READ)
        db.add(grant)
        db.commit()
        readable = reader.get(endpoint, params=params)
        assert readable.status_code == 200 and "Vergleich bestätigt." in readable.text
        partly_visible = reader.get(root).text
        assert history in partly_visible and first_link in partly_visible
        assert second_link not in partly_visible and latest.citation not in partly_visible
        assert reader.post(endpoint, data={**form, "csrf": csrf_of(reader.get("/").text)}).status_code == 403
        db.delete(grant)
        db.commit()
        assert reader.get(endpoint, params=params).status_code == 404
        assert "Rücknahme vorbereiten" in reviewer.get(endpoint, params=params).text
        assert "Rücknahme vorbereiten" not in capture.get(endpoint, params=params).text
        assert capture.post(endpoint, data={**withdraw, "csrf": csrf_of(capture.get("/").text)}).status_code == 403
        assert reviewer.post(endpoint, data={**withdraw, "csrf": "wrong"}).status_code == 400
        assert reviewer.post(endpoint, data={**withdraw, "version": "0"}).status_code == 409
        assert reviewer.post(endpoint, data={**withdraw, "withdrawal_reason": ""}).status_code == 422
        assert reviewer.post(endpoint, data={**withdraw, "withdrawal_reason": ["wrong_pair", "wrong_order"]}).status_code == 422
        assert db.get(FundingDeadlineComparisonWithdrawal, (old.id, new.id)) is None
        original_stamp = row.confirmed_at
        for reason in ("wrong_pair", "wrong_order"):
            response = reviewer.post(endpoint, data={**withdraw, "withdrawal_reason": reason}, follow_redirects=False)
            assert response.status_code == 303
            view = reviewer.get(response.headers["location"]).text
            assert "Bestätigung zurückgenommen." in view and "Falsche Abschriften verglichen" in view
            assert "Vergleich bestätigt." not in view and "Rücknahme vorbereiten" not in view
        event = db.get(FundingDeadlineComparisonWithdrawal, (old.id, new.id))
        assert event.withdrawn_by_id == users[3].id and event.withdrawn_at and event.reason == "wrong_pair"
        assert db.get(FundingDeadlineComparison, (old.id, new.id)).confirmed_at == original_stamp
        assert reviewer.post(endpoint, data=form).status_code == 409
        assert "Bestätigung zurückgenommen" in capture.get(root).text
        assert "Bestätigung zurückgenommen" not in reader.get(root).text
        assert "Vergleich bestätigt." in capture.get(endpoint, params=third).text
        assert reviewer.post(new_confirm, data=confirm).status_code == 409
        assert "Früher festgehalten, Abschrift korrigiert" in reviewer.get(root).text
        assert db.get(FundingDeadlineConfirmation, new.id) is not None
        stale_file = files[1]
        new_key = "a" * 24 + ".pdf"
        (dms.files_dir(stale_file.record_id) / new_key).write_bytes(payload)
        stale_file.file = new_key
        db.commit()
        assert reviewer.post(new_confirm, data=confirm).status_code == 404
        assert "Früher festgehalten, Abschrift korrigiert" not in reviewer.get(root).text
        assert capture.get(endpoint, params=params).status_code == 404
        assert capture.get(root).text.find(new.citation) == -1
        assert corrected.citation not in capture.get(root).text
        assert capture.post(correction_url, data=correction_form).status_code == 404
        assert "Vergleich bestätigt." not in capture.get(root).text
        assert history not in capture.get(root).text
        assert reviewer.post(endpoint, data=form).status_code == 404
        assert reviewer.post(endpoint, data=withdraw).status_code == 404
        assert "Bestätigung zurückgenommen" not in capture.get(root).text
        assert db.get(FundingDeadlineComparison, (old.id, new.id)).confirmed_by_id == users[3].id
        old_grant = db.scalar(select(DmsAccess).where(
            DmsAccess.area_id == records[0].area_id, DmsAccess.user_id == users[3].id
        ))
        db.delete(old_grant)
        db.commit()
        assert reviewer.post(confirm_url, data=date_withdraw).status_code == 404
        assert display not in reviewer.get(root).text
        assert "Falsches Datum festgehalten" not in reviewer.get(root).text
        assert project.version == 1 and procedure.status == "unclassified"
        assert not db.scalars(select(FundingEvent).where(FundingEvent.project_id == project.id,
                                                         FundingEvent.action != "created")).all()
    finally:
        db.execute(delete(DmsFile).where(DmsFile.record_id.in_([r.id for r in records])))
        db.execute(delete(DmsRecord).where(DmsRecord.area_id.in_([a.id for a in areas])))
        db.execute(delete(DmsAccess).where(DmsAccess.area_id.in_([a.id for a in areas])))
        for area in areas:
            db.delete(area)
        db.commit()


def test_obligation_uses_authorized_current_source_and_is_idempotent(
        db, funding_fixture, funding_dms_module, monkeypatch, tmp_path):
    from app import routes_funding

    vg, og, _, unit, subunit, users = funding_fixture
    settings(module_funding="1")
    monkeypatch.setattr(dms, "files_dir", lambda record_id: tmp_path / str(record_id))
    author, reader, neighbor = map(connect, users[:3])
    root = post_project(author, vg.id, unit.id, "Auflagenprobe").headers["location"]
    foreign = post_project(neighbor, og.id, subunit.id, "Fremdprobe").headers["location"]
    project_id = root.split("/")[-1]
    procedure = FundingProcedure(project_id=project_id, program="Muster", authority="Musterstelle")
    other_procedure = FundingProcedure(project_id=foreign.split("/")[-1], program="Anderes", authority="Musterstelle")
    area = DmsArea(name="Geschützte Auflagenprobe")
    db.add_all([procedure, other_procedure, area])
    db.flush()
    record = DmsRecord(area_id=area.id, title="Synthetische Bescheidakte")
    db.add_all([record, DmsAccess(area_id=area.id, user_id=users[0].id, level=dms.READ)])
    db.flush()
    payload = b"%PDF-1.4\n%%EOF"
    file = DmsFile(record_id=record.id, name="Auflagen-Beleg.pdf", file="1" * 24 + ".pdf",
                   sha256=sha256(payload).hexdigest(), mime="application/pdf")
    db.add(file)
    db.flush()
    source = FundingEvidenceDraft(procedure_id=procedure.id, record_id=record.id, file_id=file.id,
                                  source_digest=file.sha256, source_key=file.file, kind="notice")
    db.add(source)
    db.flush()
    deadline = FundingDeadlineDraft(evidence_id=source.id, due_on=date(2028, 4, 1),
                                    citation="Seite 4, Ziffer 3", created_by_id=users[0].id)
    db.add(deadline)
    db.flush()
    db.add(FundingDeadlineReview(deadline_id=deadline.id, reviewed_by_id=users[3].id))
    db.flush()
    db.add(FundingDeadlineConfirmation(deadline_id=deadline.id, confirmed_by_id=users[3].id))
    amendment_file = DmsFile(record_id=record.id, name="Nachtrag-Beleg.pdf", file="2" * 24 + ".pdf",
                             sha256=sha256(payload).hexdigest(), mime="application/pdf")
    db.add(amendment_file)
    db.flush()
    amendment = FundingEvidenceDraft(procedure_id=procedure.id, record_id=record.id, file_id=amendment_file.id,
                                     source_digest=amendment_file.sha256, source_key=amendment_file.file,
                                     kind="amendment")
    db.add(amendment)
    db.flush()
    amended_date = FundingDeadlineDraft(evidence_id=amendment.id, due_on=date(2028, 5, 1),
                                        citation="Nachtrag Seite 2", created_by_id=users[0].id)
    db.add(amended_date)
    db.flush()
    db.add(FundingDeadlineReview(deadline_id=amended_date.id, reviewed_by_id=users[3].id))
    db.flush()
    db.add(FundingDeadlineComparison(before_id=deadline.id, after_id=amended_date.id,
                                     confirmed_by_id=users[3].id))
    alternative_file = DmsFile(record_id=record.id, name="Weiterer-Nachtrag.pdf", file="3" * 24 + ".pdf",
                               sha256=sha256(payload).hexdigest(), mime="application/pdf")
    db.add(alternative_file)
    db.flush()
    alternative = FundingEvidenceDraft(procedure_id=procedure.id, record_id=record.id, file_id=alternative_file.id,
                                       source_digest=alternative_file.sha256, source_key=alternative_file.file,
                                       kind="amendment")
    db.add(alternative)
    db.flush()
    alternative_date = FundingDeadlineDraft(evidence_id=alternative.id, due_on=date(2028, 6, 1),
                                            citation="Weiterer Nachtrag Seite 3", created_by_id=users[0].id)
    db.add(alternative_date)
    db.flush()
    db.add(FundingDeadlineReview(deadline_id=alternative_date.id, reviewed_by_id=users[3].id))
    db.flush()
    db.add(FundingDeadlineComparison(before_id=deadline.id, after_id=alternative_date.id,
                                     confirmed_by_id=users[3].id))
    location = dms.files_dir(record.id)
    location.mkdir()
    (location / file.file).write_bytes(payload)
    (location / amendment_file.file).write_bytes(payload)
    (location / alternative_file.file).write_bytes(payload)
    db.commit()

    url = f"{root}/verfahren/{procedure.id}/belege/{source.id}/frist-entwuerfe/{deadline.id}/auflagen"
    history = select(FundingEvent.id).where(FundingEvent.project_id == project_id)
    previous = list(db.scalars(history))
    author_id = users[0].id
    confirmation_id = deadline.id
    area_id = area.id
    try:
        def new_form():
            html = author.get(root).text
            token = re.search(r'name="submission" value="([^"]+)"', html)
            assert token is not None
            return {"submission": token.group(1), "csrf": csrf_of(html), "version": "1",
                    "kind": "evidence", "title": "Eigenständiger Nachweis XYZ"}

        form = new_form()
        assert author.post(url, data=dict(form, due_on="2028-04-04")).status_code == 422
        assert author.post(url, data=dict(form, submission="invalid")).status_code == 409
        assert author.post(url.replace(procedure.id, other_procedure.id), data=form).status_code == 404
        assert author.post(url.replace(source.id, uuid4().hex), data=form).status_code == 404
        assert author.post(url.replace(deadline.id, uuid4().hex), data=form).status_code == 404
        assert reader.post(url, data=dict(form, csrf=csrf_of(reader.get(root).text))).status_code == 403
        assert neighbor.post(url, data=dict(form, csrf=csrf_of(neighbor.get(foreign).text))).status_code == 404
        first = author.post(url, data=form, follow_redirects=False)
        again = author.post(url, data=form, follow_redirects=False)
        assert first.status_code == again.status_code == 303
        assert first.headers["location"] == again.headers["location"]
        assert author.post(url, data=dict(form, title="Verändert")).status_code == 409
        another = dict(new_form(), title="Zweiter Nachweis XYZ")
        second = author.post(url, data=another, follow_redirects=False)
        assert second.status_code == 303 and second.headers["location"] != first.headers["location"]
        assert "Offen zu klären" in author.get(root).text
        assert "Eigenständiger Nachweis XYZ" not in reader.get(root).text
        assert "Auflage aus dieser Fundstelle" not in reader.get(root).text
        db.add(DmsAccess(area_id=area_id, user_id=users[1].id, level=dms.READ))
        db.commit()
        assert "Eigenständiger Nachweis XYZ" in reader.get(root).text
        assert "Auflage aus dieser Fundstelle" not in reader.get(root).text

        obligation_id = first.headers["location"].split("#obligation-")[1]
        comparison_url = f"{root}/verfahren/{procedure.id}/fristvergleich"
        params = {"before": deadline.id, "after": amended_date.id, "auflage": obligation_id}
        assert "Änderungsbescheid vergleichen: Nachtrag Seite 2" in author.get(root).text
        preview = author.get(comparison_url, params=params)
        assert preview.status_code == 200 and preview.headers["cache-control"] == "no-store"
        assert all(t in preview.text for t in ("Quellenvergleich zur Auflage", "Eigenständiger Nachweis XYZ",
                                               "Seite 4, Ziffer 3", "Nachtrag Seite 2", "ändert weder die Auflage"))
        assert author.get(comparison_url, params=dict(params, auflage=uuid4().hex)).status_code == 404
        assert author.get(comparison_url, params=dict(params, auflage=[obligation_id] * 2)).status_code == 404
        assert neighbor.get(comparison_url, params=params).status_code == 404
        review = connect(users[3])
        db.add_all([OrgRoleGrant(org_id=vg.id, user_id=users[3].id,
                                 role="funding_review", include_children=False),
                    DmsAccess(area_id=area_id, user_id=users[3].id, level=dms.READ)])
        db.commit()
        revision_url = comparison_url + "/auflagenquelle"
        name = "Quellenwechsel zur Auflage festhalten"
        assert name not in preview.text
        review_page = review.get(comparison_url, params=params)
        assert review_page.status_code == 200 and name in review_page.text
        revision_form = dict(params, version="1", csrf=csrf_of(review_page.text))
        assert review.post(revision_url, data=dict(revision_form, due_on="2028-07-07")).status_code == 422
        assert review.post(revision_url, data=dict(revision_form, version="0")).status_code == 409
        assert author.post(revision_url, data=dict(revision_form, csrf=csrf_of(preview.text))).status_code == 403
        assert neighbor.post(revision_url, data=dict(revision_form, csrf=csrf_of(neighbor.get(foreign).text))).status_code == 404
        (location / amendment_file.file).unlink()
        denied_write = review.post(revision_url, data=revision_form)
        assert denied_write.status_code == 404 and "Eigenständiger Nachweis XYZ" not in denied_write.text
        assert db.get(FundingObligationSourceRevision, (obligation_id, 1)) is None
        (location / amendment_file.file).write_bytes(payload)
        first_source = review.post(revision_url, data=revision_form, follow_redirects=False)
        repeat = review.post(revision_url, data=revision_form, follow_redirects=False)
        assert first_source.status_code == repeat.status_code == 303
        assert first_source.headers["location"] == repeat.headers["location"]
        assert "Quellenwechsel zur Auflage festgehalten" in reader.get(comparison_url, params=params).text
        # The shared timeline is intentionally capped, but newer comparisons
        # must never displace the exact link of a recorded obligation source.
        for idx in range(11):
            newer = FundingDeadlineDraft(evidence_id=alternative.id, due_on=date(2028, 6, idx + 2),
                                         citation=f"Aktuelle Vergleichsabschrift {idx}",
                                         created_by_id=users[0].id)
            db.add(newer)
            db.flush()
            db.add(FundingDeadlineReview(deadline_id=newer.id, reviewed_by_id=users[3].id))
            db.flush()
            db.add(FundingDeadlineComparison(before_id=deadline.id, after_id=newer.id,
                                             confirmed_by_id=users[3].id))
        db.commit()
        recorded_item = author.get(root).text.split(f'id="obligation-{obligation_id}"', 1)[1].split("</li>", 1)[0]
        assert "Festgehaltenen Quellenwechsel ansehen: Nachtrag Seite 2" in recorded_item
        assert "Aktuelle Vergleichsabschrift" not in recorded_item
        assert author.get(comparison_url, params=params).status_code == 200
        assert review.post(revision_url, data=dict(revision_form, after=alternative_date.id)).status_code == 409
        assert review.get(comparison_url, params=dict(params, after=alternative_date.id)).status_code == 404
        assert "Änderungsbescheid vergleichen: Weiterer Nachtrag Seite 3" not in author.get(root).text.split(
            f'id="obligation-{obligation_id}"', 1)[1].split("</li>", 1)[0]
        row = db.get(FundingObligationSourceRevision, (obligation_id, 1))
        assert (row.before_id, row.after_id, row.confirmed_by_id) == (deadline.id, amended_date.id, users[3].id)
        assert db.get(FundingDeadlineConfirmation, amended_date.id) is None
        # A second amendment can follow only the last recorded source, not a branch from the anchor.
        db.add(FundingDeadlineComparison(before_id=amended_date.id, after_id=alternative_date.id,
                                         confirmed_by_id=users[3].id))
        db.commit()
        continuation = dict(params, before=amended_date.id, after=alternative_date.id)
        next_link = author.get(root).text.split(f'id="obligation-{obligation_id}"', 1)[1].split("</li>", 1)[0]
        assert "Änderungsbescheid vergleichen: Weiterer Nachtrag Seite 3" in next_link
        second_page = review.get(comparison_url, params=continuation)
        assert second_page.status_code == 200 and name in second_page.text
        continued_form = dict(continuation, version="1", csrf=csrf_of(second_page.text))
        # A second valid successor competes from the same head. Both actual
        # HTTP requests pass initial project lookup before either can write.
        competing_id = newer.id
        db.add(FundingDeadlineComparison(before_id=amended_date.id, after_id=competing_id,
                                         confirmed_by_id=users[3].id))
        db.commit()
        other_review = connect(users[3])
        race = Barrier(2, timeout=8)
        entry = local()
        real_project = routes_funding.project_for
        arrived = []

        def sync_requests(session, scope, project_uuid):
            result = real_project(session, scope, project_uuid)
            if not getattr(entry, "entered", False):
                entry.entered = True
                arrived.append(str(project_uuid))
                race.wait()
            return result

        other_page = other_review.get(comparison_url, params=dict(continuation, after=competing_id))
        assert other_page.status_code == 200 and name in other_page.text
        other_data = dict(continued_form, after=competing_id, csrf=csrf_of(other_page.text))
        with monkeypatch.context() as scoped:
            scoped.setattr(routes_funding, "project_for", sync_requests)
            with ThreadPoolExecutor(max_workers=2) as pool:
                tasks = [pool.submit(c.post, revision_url, data=data, follow_redirects=False)
                         for c, data in ((review, continued_form), (other_review, other_data))]
                results = [task.result(timeout=15) for task in tasks]
        codes = [response.status_code for response in results]
        assert len(arrived) == 2 and arrived[0] == arrived[1]
        assert sorted(codes) == [303, 409], codes
        db.expire_all()
        loser_id = competing_id if codes[0] == 303 else alternative_date.id
        assert review.get(comparison_url, params=dict(continuation, after=loser_id)).status_code == 404
        if codes[1] == 303:
            alternative_date = newer
            continuation = dict(continuation, after=competing_id)
            continued_form = dict(continued_form, after=competing_id)
        assert review.post(revision_url, data=continued_form, follow_redirects=False).status_code == 303
        assert [item.number for item in db.scalars(select(FundingObligationSourceRevision).where(
            FundingObligationSourceRevision.obligation_id == obligation_id
        ).order_by(FundingObligationSourceRevision.number))] == [1, 2]
        second_revision = db.get(FundingObligationSourceRevision, (obligation_id, 2))
        assert (second_revision.before_id, second_revision.after_id) == (amended_date.id, alternative_date.id)
        assert db.get(FundingDeadlineConfirmation, alternative_date.id) is None
        shown = author.get(root).text.split(f'id="obligation-{obligation_id}"', 1)[1].split("</li>", 1)[0]
        assert "Festgehaltenen Quellenwechsel ansehen: Nachtrag Seite 2" in shown and "Stand 1" in shown
        assert f"Festgehaltenen Quellenwechsel ansehen: {alternative_date.citation}" in shown and "Stand 2" in shown
        assert author.get(comparison_url, params=params).status_code == 200
        assert author.get(comparison_url, params=continuation).status_code == 200
        (location / amendment_file.file).unlink()
        assert author.get(comparison_url, params=continuation).status_code == 404
        denied = author.get(comparison_url, params=params)
        assert denied.status_code == 404 and "Eigenständiger Nachweis XYZ" not in denied.text
        assert "Festgehaltenen Quellenwechsel ansehen" not in author.get(root).text
        (location / amendment_file.file).write_bytes(payload)
        action_name = "Quellenwechsel zur Auflage zurücknehmen"
        review_second = review.get(comparison_url, params=continuation)
        assert action_name in review_second.text
        assert action_name not in author.get(comparison_url, params=continuation).text
        assert action_name not in review.get(comparison_url, params=params).text
        withdraw = dict(continued_form, csrf=csrf_of(review_second.text), action="withdraw",
                        withdrawal_reason="wrong_evidence")
        assert review.post(revision_url, data=dict(withdraw, withdrawal_reason="missing")).status_code == 422
        assert author.post(revision_url, data=dict(withdraw,
            csrf=csrf_of(author.get(comparison_url, params=continuation).text))).status_code == 403
        assert review.post(revision_url, data=dict(withdraw, before=deadline.id, after=amended_date.id)).status_code == 409
        (location / amendment_file.file).unlink()
        denied_withdraw = review.post(revision_url, data=withdraw, follow_redirects=False)
        assert denied_withdraw.status_code == 404 and "Eigenständiger Nachweis XYZ" not in denied_withdraw.text
        assert db.get(FundingObligationSourceWithdrawal, (obligation_id, 2)) is None
        (location / amendment_file.file).write_bytes(payload)
        # Both sessions load the same reviewed stand while it is still active.
        # Distinct reasons compete; two audit records or an overwritten reason
        # would both be wrong even if the second client saw a redirect.
        second_session = other_review.get(comparison_url, params=continuation)
        assert action_name in second_session.text
        other_withdraw = dict(withdraw, csrf=csrf_of(second_session.text), withdrawal_reason="needs_review")
        withdrawal_commands = ((review, withdraw), (other_review, other_withdraw))
        race = Barrier(2, timeout=8)
        entry = local()
        arrived.clear()
        with monkeypatch.context() as scoped:
            scoped.setattr(routes_funding, "project_for", sync_requests)
            with ThreadPoolExecutor(max_workers=2) as pool:
                tasks = [pool.submit(c.post, revision_url, data=data, follow_redirects=False)
                         for c, data in withdrawal_commands]
                results = [task.result(timeout=15) for task in tasks]
        codes = [response.status_code for response in results]
        assert len(arrived) == 2 and arrived[0] == arrived[1]
        assert sorted(codes) == [303, 409], codes
        winner, loser = codes.index(303), codes.index(409)
        winning_reason = withdrawal_commands[winner][1]["withdrawal_reason"]
        losing_client, losing_form = withdrawal_commands[loser]
        same_withdraw = losing_client.post(revision_url, data=dict(losing_form, withdrawal_reason=winning_reason),
                                           follow_redirects=False)
        assert same_withdraw.status_code == 303
        assert same_withdraw.headers["location"] == results[winner].headers["location"]
        assert losing_client.post(revision_url, data=losing_form).status_code == 409
        assert review.post(revision_url, data=continued_form).status_code == 409
        db.expire_all()
        withdrawal_event = db.scalars(select(FundingObligationSourceWithdrawal).where(
            FundingObligationSourceWithdrawal.obligation_id == obligation_id,
        )).one()
        assert withdrawal_event.number == 2 and withdrawal_event.reason == winning_reason
        assert withdrawal_event.withdrawn_by_id == users[3].id
        assert db.get(FundingObligationSourceWithdrawal, (obligation_id, 1)) is None
        assert db.get(FundingDeadlineComparisonWithdrawal, (amended_date.id, alternative_date.id)) is None
        standalone = {key: value for key, value in continuation.items() if key != "auflage"}
        assert reader.get(comparison_url, params=standalone).status_code == 200
        assert "Quellenwechsel zur Auflage zurückgenommen" in reader.get(comparison_url, params=continuation).text
        assert "Zurückgenommen. Quellenstand neu klären." in reader.get(root).text
        # A genuinely different third DMS file, not just another transcription
        # of the preceding amendment, would otherwise be eligible.
        later_file = DmsFile(record_id=record.id, name="Dritter-Nachtrag.pdf", file="4" * 24 + ".pdf",
                             sha256=sha256(payload).hexdigest(), mime="application/pdf")
        db.add(later_file)
        db.flush()
        (location / later_file.file).write_bytes(payload)
        later_evidence = FundingEvidenceDraft(procedure_id=procedure.id, record_id=record.id, file_id=later_file.id,
             source_digest=later_file.sha256, source_key=later_file.file, kind="amendment")
        db.add(later_evidence)
        db.flush()
        later = FundingDeadlineDraft(evidence_id=later_evidence.id, due_on=date(2028, 8, 1),
                                     citation="Nachtrag drei", created_by_id=users[0].id)
        db.add(later)
        db.flush()
        db.add(FundingDeadlineReview(deadline_id=later.id, reviewed_by_id=users[3].id))
        db.flush()
        db.add(FundingDeadlineComparison(before_id=alternative_date.id, after_id=later.id,
                                         confirmed_by_id=users[3].id))
        db.commit()
        successor = dict(continuation, before=alternative_date.id, after=later.id)
        assert review.get(comparison_url, params={k: v for k, v in successor.items() if k != "auflage"}).status_code == 200
        assert review.get(comparison_url, params=successor).status_code == 404
        assert review.post(revision_url, data=dict(continued_form, before=alternative_date.id,
                                                   after=later.id)).status_code == 409
        assert db.get(FundingObligationSourceRevision, (obligation_id, 3)) is None
        (location / amendment_file.file).unlink()
        assert review.get(comparison_url, params=continuation).status_code == 404
        assert "Zurückgenommen. Quellenstand neu klären." not in review.get(root).text
        (location / amendment_file.file).write_bytes(payload)
        db.add(FundingDeadlineComparisonWithdrawal(before_id=deadline.id, after_id=amended_date.id,
                                                   withdrawn_by_id=users[3].id, reason="review_again"))
        db.commit()
        assert author.get(comparison_url, params=params).status_code == 404
        assert "Festgehaltenen Quellenwechsel ansehen" not in author.get(root).text
        assert review.post(revision_url, data=revision_form).status_code == 404
        assert review.post(revision_url, data=continued_form).status_code == 404
        assert author.get(comparison_url, params=continuation).status_code == 404
        assert db.get(FundingObligationSourceRevision, (obligation_id, 2)).after_id == alternative_date.id
        assert db.get(FundingObligationSourceRevision, (obligation_id, 1)).after_id == amended_date.id

        revoke_form = new_form()
        previous_read = routes_funding.current_obligation_source
        calls = 0

        def revoke_after_read(session, user, selected_procedure, draft_id, deadline_id):
            nonlocal calls
            previous_read(session, user, selected_procedure, draft_id, deadline_id)
            calls += 1
            if calls == 1:
                session.execute(delete(DmsAccess).where(
                    DmsAccess.area_id == area_id, DmsAccess.user_id == author_id))
                session.commit()

        with monkeypatch.context() as scoped:
            scoped.setattr(routes_funding, "current_obligation_source", revoke_after_read)
            revoked = author.post(url, data=dict(revoke_form, title="Nicht gespeichert"))
        assert revoked.status_code == 404
        assert "Auflagen-Beleg.pdf" not in revoked.text
        assert "Eigenständiger Nachweis XYZ" not in author.get(root).text

        db.expire_all()
        db.add(DmsAccess(area_id=area_id, user_id=author_id, level=dms.READ))
        db.add(FundingDeadlineConfirmationWithdrawal(deadline_id=confirmation_id, withdrawn_by_id=users[3].id,
                                                      reason="wrong_evidence"))
        db.commit()
        assert author.post(url, data=revoke_form).status_code == 404
        final = author.get(root).text
        assert "Eigenständiger Nachweis XYZ" not in final and "Auflage aus dieser Fundstelle" not in final
        assert list(db.scalars(history)) == previous
        assert db.get(FundingProject, project_id).version == 1
        rows = list(db.scalars(select(FundingObligation).where(FundingObligation.deadline_id == confirmation_id)))
        assert sorted(row.title for row in rows) == ["Eigenständiger Nachweis XYZ", "Zweiter Nachweis XYZ"]
        assert db.get(FundingDeadlineDraft, confirmation_id).due_on == date(2028, 4, 1)
    finally:
        db.execute(delete(DmsAccess).where(DmsAccess.area_id == area_id))
        db.delete(alternative_file)
        db.delete(amendment_file)
        db.delete(file)
        db.flush()
        db.delete(record)
        db.flush()
        db.delete(area)
        db.commit()


def test_obligations_table_is_additive_on_existing_database(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, inspect
    from app import db as database

    scratch = create_engine(f"sqlite:///{tmp_path / 'old.sqlite3'}")
    try:
        table = FundingObligation.__table__
        revision = FundingObligationSourceRevision.__table__
        withdrawal = FundingObligationSourceWithdrawal.__table__
        database.Base.metadata.create_all(scratch, tables=[
            existing for existing in database.Base.metadata.sorted_tables if existing not in (table, revision, withdrawal)
        ])
        with scratch.begin() as conn:
            conn.exec_driver_sql(
                "INSERT INTO funding_deadline_confirmations (deadline_id, confirmed_at)"
                " VALUES ('legacy-date', '2026-04-04')"
            )
        assert not inspect(scratch).has_table(table.name)
        assert not inspect(scratch).has_table(revision.name)
        assert not inspect(scratch).has_table(withdrawal.name)
        from sqlalchemy.orm import sessionmaker
        monkeypatch.setattr(database, "engine", scratch)
        monkeypatch.setattr(database, "SessionLocal", sessionmaker(scratch))
        database.init_db()
        database.init_db()
        assert {fk["referred_table"] for fk in inspect(scratch).get_foreign_keys(table.name)} == {
            "funding_deadline_confirmations", "users"
        }
        assert any(key["referred_table"] == revision.name
                   and key["constrained_columns"] == ["obligation_id", "number"]
                   for key in inspect(scratch).get_foreign_keys(withdrawal.name))
        keys = inspect(scratch).get_foreign_keys(revision.name)
        assert any(key["referred_table"] == "funding_deadline_comparisons"
                   and key["constrained_columns"] == ["before_id", "after_id"] for key in keys)
        with scratch.connect() as conn:
            assert conn.exec_driver_sql("SELECT count(*) FROM funding_obligation_source_revisions").scalar_one() == 0
            assert conn.exec_driver_sql("SELECT deadline_id, confirmed_at FROM funding_deadline_confirmations").one() == (
                "legacy-date", "2026-04-04"
            )
            assert conn.exec_driver_sql("SELECT count(*) FROM funding_obligations").scalar_one() == 0
    finally:
        scratch.dispose()
