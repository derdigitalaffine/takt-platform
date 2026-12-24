"""Portable process files must not silently route cases by foreign local IDs."""
import json
import pytest
from sqlalchemy import select
from app import applications as apps, formio, workflow as wf
from app.db import Form, FormResponse, Group, Organization, Process, SessionLocal, User
from app.org_models import OrgMembership
from conftest import csrf_of, login, settings

ADMIN = ("admin@example.org", "admin-passwort-123")


def raw(action):
    return {"name": "Importprüfung", "definition": {"end_inform": False, "steps": [
        {"id": "automatic", "type": "auto", "name": "Zuweisung", "actions": [action]}
    ]}}


def action_of(process):
    return wf.definition_of(process)["steps"][0]["actions"][0]


@pytest.mark.parametrize("target_key", ["user_id", "group_id", "org_id"])
def test_foreign_assignment_ids_removed_and_draft_requires_explicit_repair(db, target_key):
    actor = db.scalar(select(User).where(User.email == ADMIN[0]))
    exported = raw({"type": "assign", target_key: actor.id})
    process = wf.import_process(db, exported, actor)
    db.flush()
    a = action_of(process)
    assert a == {"type": "assign", "user_id": None, "group_id": None, "org_id": None, "imported_assignment": True}
    assert wf.reference_errors(wf.definition_of(process), db)[0]["field"] == "actions.0.org_id"
    with pytest.raises(wf.ProcessReferenceError):
        wf.publish(db, process, actor, "")
    assert process.current is None and process.draft_changed
    assert wf.clean_definition(wf.definition_of(process)) == wf.definition_of(process)
    assert action_of(wf.import_process(db, wf.export_data(process), actor)) == a


@pytest.mark.parametrize("package", [False, True])
def test_local_id_collision_blocks_publish_and_correct_rebind_preserves_acl(db, package):
    actor = db.scalar(select(User).where(User.email == ADMIN[0]))
    wrong = Organization(name="Fremde Zielstelle", kind="abteilung", active=True)
    right = Organization(name="Zuständige Zielstelle", kind="abteilung", active=True)
    intended = User(email=f"wf-intended-{package}@example.invalid", name="Zuständig", password_hash="synthetic")
    unrelated = User(email=f"wf-unrelated-{package}@example.invalid", name="Unzuständig", password_hash="synthetic")
    db.add_all([wrong, right, intended, unrelated]); db.flush()
    db.add_all([OrgMembership(user_id=intended.id, org_id=right.id), OrgMembership(user_id=unrelated.id, org_id=wrong.id)])
    data = raw({"type": "assign", "org_id": wrong.id})
    if package:
        form, _ = formio.import_form(db, {"title": "Importantrag", "schema": [], "settings": {
            "kind": "application", "internal": True, "notify": False, "confirm_mail": False
        }, "process": data}, None, actor, with_process=True)
        process = form.process
        assert not form.active and form.public_token is None
    else:
        process = wf.import_process(db, data, actor)
        db.flush()
        form = Form(owner_id=actor.id, process_id=process.id, title="Importantrag", kind="application",
                    active=False, internal=True, notify=False, confirm_mail=False)
        db.add(form)
    db.flush()
    assert action_of(process)["org_id"] is None
    with pytest.raises(wf.ProcessReferenceError):
        wf.publish(db, process, actor, "")
    definition = wf.definition_of(process)
    action = definition["steps"][0]["actions"][0]
    action["org_id"] = right.id
    process.draft_json = json.dumps(definition)
    version = wf.publish(db, process, actor, "")
    db.flush()
    case = FormResponse(form_id=form.id, ref_no=f"WF-REBOUND-{package}", status="received",
                        responsible_org_id=right.id, process_version_id=version.id)
    db.add(case); db.flush()
    assert apps.access(db, intended, case) == 2 and apps.access(db, unrelated, case) == 0
    wf._run_actions(db, case, wf.version_definition(version)["steps"][0], "Test")
    assert case.responsible_org_id == right.id
    assert apps.access(db, intended, case) == 2 and apps.access(db, unrelated, case) == 0
    # Exporting a resolved import again must remove the local ID again.
    assert action_of(wf.import_process(db, wf.export_data(process), actor))["org_id"] is None


def test_rebind_missing_or_inactive_target_then_clear_stays_blocked(db):
    actor = db.scalar(select(User).where(User.email == ADMIN[0]))
    inactive = Organization(name="Inaktiv", kind="abteilung", active=False)
    inactive_user = User(email="wf-inactive@example.invalid", name="Inaktiv", active=False, password_hash="synthetic")
    db.add_all([inactive, inactive_user]); db.flush()
    process = wf.import_process(db, raw({"type": "assign", "org_id": 123}), actor)
    db.flush()
    for key, value in [("org_id", inactive.id), ("org_id", 999999999),
                       ("user_id", inactive_user.id), ("group_id", 999999999)]:
        definition = wf.definition_of(process)
        action = definition["steps"][0]["actions"][0]
        action.update(user_id=None, group_id=None, org_id=None)
        action[key] = value
        process.draft_json = json.dumps(definition)
        assert wf.reference_errors(wf.definition_of(process), db)[0]["field"] == f"actions.0.{key}"
        with pytest.raises(wf.ProcessReferenceError):
            wf.publish(db, process, actor, "")
    definition = wf.definition_of(process)
    definition["steps"][0]["actions"][0].update(user_id=None, group_id=None, org_id=None)
    process.draft_json = json.dumps(definition)
    assert action_of(process)["imported_assignment"]
    with pytest.raises(wf.ProcessReferenceError):
        wf.publish(db, process, actor, "")
    # Explicit removal is supported, not silently converted to an empty assign.
    definition["steps"][0]["actions"].clear()
    process.draft_json = json.dumps(definition)
    assert not wf.reference_errors(wf.definition_of(process), db)
    wf.publish(db, process, actor, "")


def test_intentional_clear_action_unchanged(db):
    actor = db.scalar(select(User).where(User.email == ADMIN[0]))
    process = wf.import_process(db, raw({"type": "assign"}), actor)
    db.flush()
    assert action_of(process) == {"type": "assign", "user_id": None, "group_id": None, "org_id": None}
    version = wf.publish(db, process, actor, "")
    assert wf.version_definition(version)["steps"][0]["actions"][0] == action_of(process)


def test_import_assignment_editor_save_publish_requires_local_selection():
    settings(module_forms="1", module_applications="1")
    client = login(*ADMIN)
    with SessionLocal() as db:
        actor = db.scalar(select(User).where(User.email == ADMIN[0]))
        org = Organization(name="Importtest Ziel", kind="abteilung", active=True)
        db.add(org); db.flush()
        process = wf.import_process(db, raw({"type": "assign", "org_id": org.id}), actor)
        db.commit()
        pid, oid = process.id, org.id
    path = f"/processes/{pid}"
    page = client.get(path).text
    csrf = csrf_of(page)
    assert "Veröffentlichung blockiert" in page and 'data-fix-field="actions.0.org_id"' in page
    assert client.post(path + "/publish", data={"csrf": csrf}).headers["location"] == path + "#pe-reference-errors"
    with SessionLocal() as db:
        definition = wf.definition_of(db.get(Process, pid))
    save = client.post(path + "/save", data={"csrf": csrf, "definition": json.dumps(definition)})
    assert len(save.json()["reference_errors"]) == 1
    definition["steps"][0]["actions"][0]["org_id"] = oid
    save = client.post(path + "/save", data={"csrf": csrf, "definition": json.dumps(definition)})
    assert save.json()["reference_errors"] == []
    assert client.post(path + "/publish", data={"csrf": csrf}).headers["location"] == path
    with SessionLocal() as db:
        version = db.get(Process, pid).current
        assert wf.version_definition(version)["steps"][0]["actions"][0]["org_id"] == oid
