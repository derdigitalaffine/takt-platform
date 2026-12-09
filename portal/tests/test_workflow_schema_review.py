"""Form editors must explicitly confirm edits to fields used by workflows."""
import json
import re

from sqlalchemy import select

from app import forms as fm, workflow as wf
from app.db import Form, FormResponse, Process, ProcessVersion, SessionLocal, User
from conftest import csrf_of, login, settings

ADMIN = ("admin@example.org", "admin-passwort-123")


def q(qid, title, subtype="text"):
    return {"id": qid, "type": "short", "title": title, "subtype": subtype}


def prepare(*, owner=None, prior_case=True):
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.email == ADMIN[0]))
        process = Process(owner_id=admin.id, name="Vertraulicher Prüfablauf",
                          draft_json=json.dumps({"end_message": "Antwort: {frage-id:auskunft}", "steps": [
                              {"id": "review", "type": "task", "name": "Prüfen",
                               "condition": {"source": "q", "ref": "id", "key": "ort",
                                             "op": "eq", "value": "Otterberg"}}]}))
        db.add(process)
        db.flush()
        form = Form(owner_id=owner or admin.id, kind="application", process_id=process.id,
                    title="Musterantrag", schema_json=json.dumps(fm.clean_schema([
                        q("ort", "Ortsgemeinde"), q("auskunft", "Auskunft"), q("sonst", "Sonstiges"),
                    ]), ensure_ascii=False))
        db.add(form)
        db.flush()
        old = wf.publish(db, process, admin, "")
        db.flush()
        if prior_case:
            db.add(FormResponse(form_id=form.id, ref_no=f"SCHEMA-REV-{form.id}",
                                process_version_id=old.id, status="received"))
            wf.publish(db, process, admin, "")
        db.commit()
        return form.id, process.id


def post(client, did, schema, *, token="", title="Musterantrag", csrf=None):
    if csrf is None:
        csrf = csrf_of(client.get(f"/forms/{did}").text)
    return client.post(f"/forms/{did}/schema", data={
        "csrf": csrf, "title": title, "items_json": json.dumps(schema), "workflow_ack": token,
    })


def ack(html):
    return re.search(r'name="workflow_ack" value="([a-f0-9]{64})"', html).group(1)


def test_schema_warning_preserves_proposed_changes_until_exact_confirmation():
    settings(module_forms="1", module_applications="1")
    client = login(*ADMIN)
    did, pid = prepare()
    # Pure renames and deletion of an unused field need no confirmation.
    assert post(client, did, [q("ort", "Wohnort"), q("auskunft", "Auskunft")]).status_code == 303
    proposed = [q("auskunft", "Auskunft", "number")]
    response = post(client, did, proposed, title="Neue Formularfassung")
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    assert "Noch nicht gespeichert" in response.text
    assert "Wohnort</strong> wird gelöscht" in response.text
    assert "Auskunft</strong> wechselt den Typ" in response.text
    assert f'/processes/{pid}' in response.text
    assert all(label in response.text for label in ("Version 1", "Version 2", "Prozessentwurf")), response.text.split("builder-workflow-warning", 1)[1].split("</section>", 1)[0]
    assert 'name="title" value="Neue Formularfassung"' in response.text
    with SessionLocal() as db:
        assert db.get(Form, did).title == "Musterantrag"
        assert [x["id"] for x in fm.schema(db.get(Form, did))] == ["ort", "auskunft"]

    token = ack(response.text)
    altered = post(client, did, proposed, token=token, title="Andere Formularfassung")
    assert altered.status_code == 200 and ack(altered.text) != token
    assert post(client, did, proposed, token=token, title="Neue Formularfassung").status_code == 303
    with SessionLocal() as db:
        form = db.get(Form, did)
        assert form.title == "Neue Formularfassung"
        assert fm.schema(form)[0]["subtype"] == "number"
        assert len(db.get(Process, pid).versions) == 2  # no implicit republish


def test_access_and_confirmation_are_independent():
    settings(module_forms="1", module_applications="1")
    from app.security import hash_password
    email = "schema-form-editor@example.org"
    password = "schema-form-editor-passwort"
    with SessionLocal() as db:
        person = User(email=email, name="Formularredaktion", password_hash=hash_password(password),
                      permissions="forms", must_change_password=False)
        db.add(person)
        db.commit()
        uid = person.id
    did, pid = prepare(owner=uid, prior_case=False)
    admin = login(*ADMIN)
    editor = login(email, password)
    proposed = [q("auskunft", "Auskunft")]
    admin_token = ack(post(admin, did, proposed).text)
    reply = post(editor, did, proposed, token=admin_token)
    assert reply.status_code == 200 and ack(reply.text) != admin_token
    assert "Ortsgemeinde</strong> wird gelöscht" in reply.text
    warning = reply.text.split('aria-labelledby="builder-workflow-warning"', 1)[1].split("</section>", 1)[0]
    assert "Vertraulicher Prüfablauf" not in warning
    assert f'href="/processes/{pid}"' not in warning
    assert post(editor, did, proposed, token=ack(reply.text), csrf="no").status_code == 400
    assert post(editor, did, proposed, token=ack(reply.text)).status_code == 303


def test_only_current_or_active_versions_of_this_form_are_listed(db):
    from app.workflow_schema_review import schema_impact

    did, pid = prepare(prior_case=False)
    form = db.get(Form, did)
    process = db.get(Process, pid)
    legacy = ProcessVersion(process_id=pid, version=0, definition_json=json.dumps({
        "steps": [{"condition": {"source": "q", "key": "Sonstiges"}}],
    }))
    db.add(legacy)
    db.flush()
    other = Form(title="Anderer Antrag", kind="application", process_id=pid)
    db.add(other)
    db.flush()
    db.add_all([
        FormResponse(form_id=other.id, process_version_id=legacy.id, ref_no="SCHEMA-OTHER", status="received"),
        FormResponse(form_id=did, process_version_id=legacy.id, ref_no="SCHEMA-CLOSED", status="done"),
    ])
    db.flush()
    unaffected = [q("ort", "Ortsgemeinde"), q("auskunft", "Auskunft")]
    assert schema_impact(db, form, unaffected) == []
    db.add(FormResponse(form_id=did, process_version_id=legacy.id, ref_no="SCHEMA-OPEN", status="received"))
    db.flush()
    change, = schema_impact(db, form, unaffected)
    assert change["title"] == "Sonstiges"
    assert [p["label"] for p in change["processes"]] == ["Version 0"]
