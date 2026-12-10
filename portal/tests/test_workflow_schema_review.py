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


def test_schema_warning_uses_late_linked_case_bindings_after_rename_and_unlink():
    settings(module_forms="1", module_applications="1")
    client = login(*ADMIN)
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.email == ADMIN[0]))
        process = Process(owner_id=admin.id, name="Später verknüpfter Ablauf",
                          draft_json=json.dumps({
                              "start": "review", "end_message": "Beleg: {frage:Belegnummer}",
                              "steps": [{"id": "review", "type": "task", "name": "Prüfen",
                                         "condition": {"source": "q", "key": "Ort",
                                                       "op": "eq", "value": "Otterberg"}}],
                          }))
        db.add(process)
        db.flush()
        version = wf.publish(db, process, admin, "")
        form = Form(owner_id=admin.id, kind="application", process_id=process.id,
                    title="Musterantrag", schema_json=json.dumps(fm.clean_schema([
                        q("bound", "Ort"), q("receipt", "Belegnummer"), q("sibling", "Andere Angabe"),
                    ]), ensure_ascii=False))
        db.add(form)
        db.flush()

        for suffix in ("A", "B"):
            case = FormResponse(form_id=form.id, ref_no=f"LATE-SCHEMA-{suffix}", status="received",
                                answers_json='{"bound":"Otterberg","receipt":"NICHT-IM-WARNHINWEIS"}')
            db.add(case)
            db.flush()
            assert wf.start(db, case)
            assert case.process_version_id == version.id
            assert json.loads(case.process_form_bindings_json)["conditions"]["Ort"]["id"] == "bound"
        form.process_id = None  # The cases remain on the old version.
        did, pid = form.id, process.id
        db.commit()

    assert post(client, did, [q("bound", "Wohnort"), q("receipt", "Aktenzeichen"), q("sibling", "Ort")]).status_code == 303
    # Another field has inherited the old title, but it does not affect the frozen cases.
    assert post(client, did, [q("bound", "Wohnort"), q("receipt", "Aktenzeichen")]).status_code == 303
    proposed = [q("receipt", "Aktenzeichen", "number")]
    response = post(client, did, proposed)
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    warning = response.text.split('aria-labelledby="builder-workflow-warning"', 1)[1].split("</section>", 1)[0]
    assert "Wohnort</strong> wird gelöscht" in warning
    assert "Aktenzeichen</strong> wechselt den Typ" in warning
    assert warning.count(f'href="/processes/{pid}"') == 2  # once per affected field, not per case
    assert "Version 1" in warning
    assert "LATE-SCHEMA-" not in response.text and "NICHT-IM-WARNHINWEIS" not in response.text
    with SessionLocal() as db:
        assert [x["id"] for x in fm.schema(db.get(Form, did))] == ["bound", "receipt"]

    assert post(client, did, proposed, token=ack(response.text)).status_code == 303
    with SessionLocal() as db:
        rows = list(db.scalars(select(FormResponse).where(FormResponse.form_id == did)))
        assert all(wf.evaluate(wf.steps_of(case)[0]["condition"], case) for case in rows)
        assert all(wf.fill("{frage:Belegnummer}", case) == "NICHT-IM-WARNHINWEIS" for case in rows)


def legacy_case(*, condition=True, placeholder=True):
    """An already-started case without field snapshots, predating stable bindings."""
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.email == ADMIN[0]))
        step = {"id": "review", "type": "task", "name": "Prüfen"}
        if condition:
            step["condition"] = {"source": "q", "key": " ort ", "op": "eq", "value": "Otterberg"}
        definition = {"start": "review", "steps": [step],
                      "end_message": "Anschrift: {frage:Ort}" if placeholder else ""}
        process = Process(owner_id=admin.id, name="Historischer Prüfablauf",
                          draft_json=json.dumps(definition))
        db.add(process)
        db.flush()
        form = Form(owner_id=admin.id, kind="application",
                    title="Musterantrag", schema_json=json.dumps(fm.clean_schema([
                        q("first", "Ort"), q("second", "Andere Angabe"),
                    ])))
        db.add(form)
        version = ProcessVersion(process_id=process.id, version=1, definition_json=json.dumps(definition))
        db.add(version)
        db.flush()
        case = FormResponse(form_id=form.id, ref_no=f"LEGACY-PRIVATE-{form.id}",
                            process_version_id=version.id, status="received",
                            answers_json='{"first":"Otterberg","second":"Daten der Testperson"}')
        db.add(case)
        db.commit()
        return form.id, case.id, process.id


def test_reused_unbound_title_warns_before_save_and_changes_no_history():
    settings(module_forms="1", module_applications="1")
    client = login(*ADMIN)
    did, cid, pid = legacy_case()
    proposed = [q("first", "Wohnort"), q("second", "Ort")]
    response = post(client, did, proposed)
    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
    warning = response.text.split('aria-labelledby="builder-workflow-warning"', 1)[1].split("</section>", 1)[0]
    assert "Alte Titelreferenz „Ort“" in warning
    assert "laufenden Verfahren" in warning
    assert warning.count(f'href="/processes/{pid}"') == 1
    assert "LEGACY-PRIVATE-" not in response.text and "Daten der Testperson" not in response.text
    with SessionLocal() as db:
        case = db.get(FormResponse, cid)
        before_bindings = case.process_form_bindings_json
        assert fm.schema(case.form)[0]["title"] == "Ort"
        assert wf.evaluate(wf.steps_of(case)[0]["condition"], case)
        assert wf.fill("{frage:Ort}", case) == "Otterberg"

    assert post(client, did, proposed, token=ack(response.text)).status_code == 303
    with SessionLocal() as db:
        case = db.get(FormResponse, cid)
        assert case.process_form_bindings_json == before_bindings
        assert not wf.evaluate(wf.steps_of(case)[0]["condition"], case)
        assert wf.fill("{frage:Ort}", case) == "Daten der Testperson"


def test_title_only_text_lookup_warns_for_first_match_moving_but_not_for_other_edits(db):
    from app.workflow_schema_review import schema_impact

    did, cid, _ = legacy_case(condition=False)
    form = db.get(Form, did)
    assert schema_impact(db, form, [q("first", " oRT "), q("second", "Anders")]) == []
    assert schema_impact(db, form, [q("first", "Ort"), q("second", "Ort")]) == []
    impact, = schema_impact(db, form, [q("second", "Ort"), q("first", "Ort")])
    assert impact["title"] == "Alte Titelreferenz „Ort“"
    impact, = schema_impact(db, form, [q("first", "Wohnort"), q("second", "Andere Angabe")])
    assert impact["title"] == "Alte Titelreferenz „Ort“"
    db.get(FormResponse, cid).status = "done"
    db.flush()
    assert schema_impact(db, form, [q("first", "Wohnort"), q("second", "Ort")]) == []


def test_partial_version_metadata_does_not_hide_unbound_text_lookup(db):
    from app.workflow_schema_review import schema_impact

    did, cid, _ = legacy_case()
    case = db.get(FormResponse, cid)
    version = case.process_version
    definition = wf.version_definition(version)
    definition["form_condition_bindings"] = {
        str(did): {"ort": {"id": "first"}, " ort ": {"id": "first"}},
    }
    version.definition_json = json.dumps(definition)
    db.flush()
    proposed = [q("first", "Wohnort"), q("second", "Ort")]
    impact, = schema_impact(db, case.form, proposed)
    assert impact["title"] == "Alte Titelreferenz „Ort“"

    case.process_form_bindings_json = json.dumps({
        "placeholders": {"frage:Ort": q("first", "Ort")},
    })
    db.flush()
    assert schema_impact(db, case.form, proposed) == []
