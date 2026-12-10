"""Actual portal requests exercise default-off and exact funding boundaries."""
from uuid import uuid4

import pytest
from sqlalchemy import delete, select

from app.db import Organization, Setting, User
from app.funding_models import FundingEvent, FundingProcedure, FundingProject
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


def test_existing_org_role_admin_issues_and_revokes_exact_mandates(db, funding_fixture):
    vg, _, _, unit, _, users = funding_fixture
    settings(module_funding="1")
    recipient = users[3]
    admin = login(*ADMIN)
    manager = connect(recipient)

    def grant(c, node, target, action="role", **extra):
        state = db.get(OrgState, 1)
        db.refresh(state)
        return c.post("/admin/organization", data=dict(csrf=csrf_of(c.get("/").text), version=state.version,
                      action=action, org_id=node.id, role="funding_read", target=target,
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
