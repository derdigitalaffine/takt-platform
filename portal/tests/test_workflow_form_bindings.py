"""Published form condition bindings do not depend on today's form schema."""
import json

import pytest
from sqlalchemy import select

from app import workflow as wf
from app.db import Form, FormResponse, Process, ProcessVersion, User


def question(qid, title="Ortsgemeinde"):
    return {"id": qid, "title": title, "type": "radio", "options": ["Otterberg", "Otterbach"]}


@pytest.fixture
def workflow_case(db):
    actor = db.scalar(select(User).where(User.email == "admin@example.org"))
    raw = {"end_inform": False, "steps": [
        {"id": "review", "type": "task", "name": "Eingang prüfen"},
        {"id": "local", "type": "task", "name": "Örtlich bearbeiten",
         "condition": {"source": "q", "key": "Ortsgemeinde", "op": "eq", "value": "Otterberg"}},
    ]}
    process = Process(owner_id=actor.id, name="Örtliche Zuständigkeit", draft_json=json.dumps(raw))
    db.add(process)
    db.flush()

    def add_form(name, *questions):
        form = Form(owner_id=actor.id, process_id=process.id, title=name, kind="application",
                    schema_json=json.dumps(list(questions)))
        db.add(form)
        db.flush()
        return form

    return actor, process, add_form


def test_started_case_keeps_its_condition_through_rename_and_duplicate_titles(db, workflow_case):
    actor, process, add_form = workflow_case
    first = add_form("Antrag A", question("a-town"), question("a-other", "Andere Angabe"))
    second = add_form("Antrag B", question("b-town"))
    version = wf.publish(db, process, actor, "")
    definition = wf.version_definition(version)
    assert definition["form_condition_bindings"][str(first.id)]["Ortsgemeinde"] == {
        "id": "a-town", "title": "Ortsgemeinde", "type": "radio", "options": ["Otterberg", "Otterbach"]}
    assert definition["form_condition_bindings"][str(second.id)]["Ortsgemeinde"]["id"] == "b-town"

    case = FormResponse(form_id=first.id, ref_no="WF-BIND-1", status="received",
                        answers_json=json.dumps({"a-town": "Otterberg", "a-other": "Otterbach"}))
    db.add(case)
    db.flush()
    assert wf.start(db, case)
    assert wf.open_task(case).step_id == "review"
    condition = wf.steps_of(case)[1]["condition"]
    assert wf.evaluate(condition, case)

    first.schema_json = json.dumps([
        question("a-other"), question("a-dummy"), question("a-town", "Wohnort / Ortsgemeinde")])
    new_version = wf.publish(db, process, actor, "")
    db.flush()
    assert case.process_version_id == version.id != new_version.id
    assert wf.version_definition(version)["form_condition_bindings"][str(first.id)]["Ortsgemeinde"]["title"] == "Ortsgemeinde"
    assert wf.version_definition(new_version)["form_condition_bindings"][str(first.id)]["Ortsgemeinde"]["id"] == "a-town"
    assert wf.evaluate(condition, case)
    # A removed field is still present in the submitted answers of the older case.
    first.schema_json = json.dumps([question("a-other")])
    assert wf.complete(db, wf.open_task(case), actor, "done", "", [], {}) == ""
    assert wf.open_task(case).step_id == "local"

    # Republishing must not adopt a sibling field with the former title.
    with pytest.raises(wf.FormConditionBindingError, match="nicht vorhanden"):
        wf.publish(db, process, actor, "")
    assert process.current is new_version


@pytest.mark.parametrize(("fields", "problem"), [
    ([question("first"), question("second", " ortsgemeinde ")], "mehrdeutig"),
    ([question("other", "Andere Angabe")], "nicht vorhanden"),
])
def test_first_publish_refuses_ambiguous_or_missing_field(db, workflow_case, fields, problem):
    actor, process, add_form = workflow_case
    add_form("Eindeutiger Antrag", question("somewhere"))
    bad = add_form("Problematischer Antrag", *fields)
    with pytest.raises(wf.FormConditionBindingError, match=f"Problematischer Antrag.*#{bad.id}.*{problem}"):
        wf.publish(db, process, actor, "")
    assert process.current is None


def test_existing_unbound_version_and_form_linked_later_remain_readable(db, workflow_case):
    actor, process, add_form = workflow_case
    add_form("Ursprüngliches Formular", question("first"))
    original = ProcessVersion(version=1, definition_json=json.dumps(wf.definition_of(process)))
    process.versions.append(original)
    updated = wf.publish(db, process, actor, "")
    late = add_form("Später verknüpft", question("late"))
    db.flush()
    for version in (original, updated):
        resp = FormResponse(form_id=late.id, form=late, process_version=version,
                            answers_json='{"late":"Otterberg"}')
        assert wf.evaluate(wf.steps_of(resp)[1]["condition"], resp)


def test_placeholder_uses_original_field_and_format_after_live_changes(db, workflow_case):
    actor, process, add_form = workflow_case
    original = {"id": "total", "title": "Betrag", "type": "calculation", "unit": "€"}
    form = add_form("Antrag", question("town"), original)
    draft = json.loads(process.draft_json)
    draft["end_message"] = "Ort: {frage:Ortsgemeinde}. Betrag: {frage-id:total}."
    process.draft_json = json.dumps(draft)
    version = wf.publish(db, process, actor, "")
    case = FormResponse(form_id=form.id, ref_no="WF-BIND-2", status="received",
                        answers_json='{"town":"Otterberg","total":12.5,"replacement":"Anderer Ort"}')
    db.add(case)
    db.flush()
    assert wf.start(db, case)
    expected = "Ort: Otterberg. Betrag: 12,5 €."
    assert wf.fill(draft["end_message"], case) == expected
    form.schema_json = json.dumps([question("replacement"),
                                   question("town", "Wohnort"), {**original, "type": "short", "unit": "km"}])
    assert wf.fill(draft["end_message"], case) == expected
    form.schema_json = json.dumps([question("replacement"), question("town", "Wohnort")])
    assert wf.complete(db, wf.open_task(case), actor, "done", "", [], {}) == ""
    assert wf.complete(db, wf.open_task(case), actor, "done", "", [], {}) == ""
    assert any(event.text == expected and event.public for event in case.events)
    with pytest.raises(wf.FormConditionBindingError, match="total.*nicht vorhanden"):
        wf.publish(db, process, actor, "")
    assert process.current is version


def test_placeholder_rejects_duplicate_titles_but_accepts_explicit_field_id(db, workflow_case):
    actor, process, add_form = workflow_case
    form = add_form("Antrag", question("town"), question("other"), question("route", "Verkehr"))
    process.draft_json = '{"end_message":"{frage:Ortsgemeinde}","steps":[]}'
    with pytest.raises(wf.FormConditionBindingError, match="mehrdeutig"):
        wf.publish(db, process, actor, "")
    process.draft_json = '{"end_message":"{frage-id:other}","steps":[]}'
    version = wf.publish(db, process, actor, "")
    fields = wf.shared_question_fields(db, process)
    assert {"id": "other", "label": "Ortsgemeinde"} in fields
    assert wf.version_definition(version)["form_placeholder_bindings"][str(form.id)]["frage-id:other"]["id"] == "other"
    add_form("Zweiter Antrag", question("route", "Weg"))
    assert wf.shared_question_fields(db, process) == [{"id": "route", "label": "Verkehr / Weg"}]
    with pytest.raises(wf.FormConditionBindingError, match="anderes|nicht vorhanden"):
        wf.publish(db, process, actor, "")


def test_legacy_followup_placeholder_does_not_switch_to_a_new_form_question(db, workflow_case):
    from app.db import ApplicationRequest

    actor, process, add_form = workflow_case
    form = add_form("Antrag", question("town"))
    process.draft_json = '{"end_message":"{frage:Belegnummer}","steps":[]}'
    version = wf.publish(db, process, actor, "")
    render = "{frage:Belegnummer}"
    case = FormResponse(form=form, form_id=form.id, status="received", process_version=version,
                        answers_json='{"new-field":"Falscher Beleg"}')
    db.add(case)
    db.flush()
    assert wf.fill(render, case) == ""
    case.requests.append(ApplicationRequest(title="Nachforderung", state="answered",
                          schema_json='[{"id":"receipt","type":"short","title":"Belegnummer"}]',
                          answers_json='{"receipt":"Beleg 17"}'))
    db.flush()
    form.schema_json = json.dumps([question("town"), question("new-field", "Belegnummer")])
    assert wf.fill(render, case) == "Beleg 17"
    second = wf.publish(db, process, actor, "")
    assert wf.version_definition(second)["form_placeholder_bindings"][str(form.id)]["frage:Belegnummer"] is None


def test_explicit_condition_keeps_field_id_and_ignores_duplicate_titles(db, workflow_case):
    actor, process, add_form = workflow_case
    form = add_form("Antrag", question("a-town"), question("b-town"))
    draft = json.loads(process.draft_json)
    condition = dict(source="q", key="b-town", ref="id", label="Ortsgemeinde", op="eq", value="Otterberg")
    draft["steps"][1]["condition"] = condition
    # Conditions and placeholders on the same ID share its frozen metadata.
    draft["end_message"] = "{frage-id:b-town}"
    process.draft_json = json.dumps(draft)
    version = wf.publish(db, process, actor, "")
    definition = wf.version_definition(version)
    assert definition["steps"][1]["condition"] == condition
    assert "form_condition_bindings" not in definition
    assert list(definition["form_placeholder_bindings"][str(form.id)]) == ["frage-id:b-town"]
    case = FormResponse(form_id=form.id, ref_no="WF-BIND-3", status="received",
                        answers_json='{"a-town":"Otterbach","b-town":"Otterberg"}')
    db.add(case)
    db.flush()
    assert wf.start(db, case)
    form.schema_json = json.dumps([question("a-town"), question("b-town", "Neue Bezeichnung")])
    assert wf.complete(db, wf.open_task(case), actor, "done", "", [], {}) == ""
    assert wf.open_task(case).step_id == "local"

    form.schema_json = json.dumps([question("a-town")])
    with pytest.raises(wf.FormConditionBindingError, match="b-town.*nicht vorhanden"):
        wf.publish(db, process, actor, "")
    assert process.current is version


def test_incomplete_condition_stays_in_draft_but_blocks_publish(db, workflow_case):
    actor, process, add_form = workflow_case
    add_form("Antrag", question("town"))
    draft = json.loads(process.draft_json)
    draft["steps"][1]["condition"] = {"source": "q", "ref": "id", "key": "", "op": "empty"}
    process.draft_json = json.dumps(draft)
    assert wf.definition_of(process)["steps"][1]["condition"]["key"] == ""
    with pytest.raises(wf.FormConditionBindingError, match="Formularfeld ausgewählt"):
        wf.publish(db, process, actor, "")
    assert process.current is None


def test_late_form_is_not_matched_by_title_for_explicit_empty_condition(db, workflow_case):
    actor, process, add_form = workflow_case
    add_form("Ursprünglicher Antrag", question("town"))
    draft = json.loads(process.draft_json)
    condition = {"source": "q", "ref": "id", "key": "town", "label": "Ortsgemeinde", "op": "empty"}
    draft["steps"][1]["condition"] = condition
    process.draft_json = json.dumps(draft)
    version = wf.publish(db, process, actor, "")
    late = add_form("Zweiter Antrag", question("different"))
    db.flush()
    resp = FormResponse(form_id=late.id, form=late, process_version=version, answers_json="{}")
    condition = wf.steps_of(resp)[1]["condition"]
    assert not wf.evaluate(condition, resp)
    late.schema_json = json.dumps([question("town", "Ort")])
    assert wf.evaluate(condition, resp)


def test_late_form_binds_answers_at_start_without_republishing(db, workflow_case):
    actor, process, add_form = workflow_case
    add_form("Erstes Formular", question("first"))
    draft = json.loads(process.draft_json)
    draft["end_message"] = "Ort: {frage:Ortsgemeinde}."
    process.draft_json = json.dumps(draft)
    version = wf.publish(db, process, actor, "")
    frozen = version.definition_json
    late = add_form("Später verknüpft", question("late"), question("sibling", "Andere Angabe"))
    case = FormResponse(form_id=late.id, ref_no="WF-LATE-1", status="received",
                        answers_json='{"late":"Otterberg","sibling":"Otterbach"}')
    db.add(case)
    db.flush()
    assert wf.start(db, case)
    case_id = case.id
    late.schema_json = json.dumps([question("sibling"), question("late", "Wohnort")])
    db.flush()
    db.expire_all()
    case = db.get(FormResponse, case_id)
    assert case.process_version_id == version.id
    assert version.definition_json == frozen
    assert wf.fill(draft["end_message"], case) == "Ort: Otterberg."
    assert wf.complete(db, wf.open_task(case), actor, "done", "", [], {}) == ""
    assert wf.open_task(case).step_id == "local"


def test_invalid_late_form_stays_received_and_does_not_run_automations(db, workflow_case):
    actor, process, add_form = workflow_case
    version = wf.publish(db, process, actor, "")
    late = add_form("Mehrdeutige Zuordnung", question("first"), question("second"))
    case = FormResponse(form_id=late.id, ref_no="WF-LATE-2", status="received",
                        answers_json='{"first":"Otterberg","second":"Otterbach"}')
    db.add(case)
    db.flush()
    assert not wf.start(db, case)
    assert case.status == "received" and case.process_version_id is None and not case.tasks
    assert any("mehrdeutig" in event.text and not event.public for event in case.events)

    late.schema_json = json.dumps([question("first")])
    assert wf.start(db, case)
    assert case.process_version_id == version.id
    assert wf.open_task(case).step_id == "review"


def test_late_form_uses_exact_ids_even_after_removing_the_field(db, workflow_case):
    actor, process, add_form = workflow_case
    draft = json.loads(process.draft_json)
    draft["steps"][1]["condition"].update(ref="id", key="town", label="Ortsgemeinde")
    draft["end_message"] = "{frage-id:town} / {frage:Belegnummer}"
    process.draft_json = json.dumps(draft)
    version = wf.publish(db, process, actor, "")
    late = add_form("Später verknüpft", question("wrong"))
    case = FormResponse(form_id=late.id, ref_no="WF-LATE-3", status="received",
                        answers_json='{"town":"Otterberg","wrong":"Otterbach","receipt":"Kein Beleg"}')
    db.add(case)
    db.flush()
    with pytest.raises(wf.FormConditionBindingError, match="town.*nicht vorhanden"):
        wf.start(db, case, raise_binding_error=True)
    assert case.process_version_id is None and not case.tasks

    late.schema_json = json.dumps([question("town"), question("wrong")])
    assert wf.start(db, case)
    late.schema_json = json.dumps([question("wrong"), question("receipt", "Belegnummer")])
    db.flush()
    assert case.process_version_id == version.id
    assert wf.fill(draft["end_message"], case) == "Otterberg / "
    assert wf.complete(db, wf.open_task(case), actor, "done", "", [], {}) == ""
    assert wf.open_task(case).step_id == "local"


def test_manual_process_start_shows_invalid_binding_without_advancing(db, workflow_case):
    from conftest import csrf_of, login, settings

    settings(module_forms="1", module_applications="1")
    actor, process, add_form = workflow_case
    wf.publish(db, process, actor, "")
    late = add_form("Antrag mit unklarer Zuordnung", question("a"), question("b"))
    case = FormResponse(form_id=late.id, ref_no="WF-LATE-UI", status="received")
    db.add(case)
    db.commit()

    client = login("admin@example.org", "admin-passwort-123")
    url = f"/forms/{late.id}/applications/{case.id}"
    csrf = csrf_of(client.get(url).text)
    response = client.post(url + "/process", data={"csrf": csrf})
    assert response.status_code == 303
    page = client.get(response.headers["location"])
    assert "Prozess nicht gestartet" in page.text and "mehrdeutig" in page.text
    db.refresh(case)
    assert case.status == "received" and case.process_version_id is None and not case.tasks


def test_application_settings_reject_incompatible_link_and_keep_other_settings(db, workflow_case):
    from conftest import csrf_of, login, settings

    settings(module_forms="1", module_applications="1")
    actor, candidate, add_form = workflow_case
    published = wf.publish(db, candidate, actor, "")
    previous = Process(owner_id=actor.id, name="Bisheriger Prozess")
    db.add(previous)
    db.flush()
    old_version = wf.publish(db, previous, actor, "")
    form = add_form("Antrag mit mehreren Ortsfeldern", question("a"), question("b"))
    form.process_id = previous.id
    case = FormResponse(form_id=form.id, ref_no="WF-LINK-1", status="received", process_version=old_version)
    db.add(case)
    db.commit()

    client = login("admin@example.org", "admin-passwort-123")
    url = f"/forms/{form.id}/application"

    def link(pid, info):
        reply = client.post(url, data={
            "csrf": csrf_of(client.get(url).text), "is_application": "1",
            "process_id": pid, "app_info": info,
        })
        assert reply.status_code == 303
        db.expire_all()
        return client.get(reply.headers["location"]).text

    error = link(str(candidate.id), "Neue Hinweise bleiben gespeichert.")
    assert "Prozesszuordnung nicht geändert" in error and "mehrdeutig" in error
    assert form.process_id == previous.id and form.app_info == "Neue Hinweise bleiben gespeichert."
    assert case.process_version_id == old_version.id
    assert not wf.version_definition(published).get("form_condition_bindings")

    form.schema_json = json.dumps([question("a"), question("b", "Andere Angabe")])
    db.commit()
    assert "Prozesszuordnung nicht geändert" not in link(str(candidate.id), "Korrigierte Hinweise")
    assert form.process_id == candidate.id and form.app_info == "Korrigierte Hinweise"
    assert case.process_version_id == old_version.id

    assert "Prozesszuordnung nicht geändert" in link("9999999999999999999", "Weitere Hinweise")
    assert form.process_id == candidate.id
    link("", "Ohne Prozess")
    assert form.process_id is None and case.process_version_id == old_version.id


def test_form_editor_without_process_rights_does_not_see_binding_details(db, workflow_case):
    from app.security import hash_password
    from conftest import csrf_of, login, settings

    settings(module_forms="1", module_applications="1")
    actor, candidate, add_form = workflow_case
    draft = json.loads(candidate.draft_json)
    draft["steps"][1]["condition"]["key"] = "Interne Feldreferenz"
    candidate.draft_json = json.dumps(draft)
    wf.publish(db, candidate, actor, "")
    editor = User(name="Formularredaktion", email="link-form-editor@example.org",
                  password_hash=hash_password("test-link-editor-123"),
                  permissions="forms", must_change_password=False)
    db.add(editor)
    db.flush()
    form = add_form("Freigegebenes Formular", question("a"))
    form.owner_id = editor.id
    form.process_id = None
    db.commit()

    client = login(editor.email, "test-link-editor-123")
    url = f"/forms/{form.id}/application"
    response = client.post(url, data={
        "csrf": csrf_of(client.get(url).text), "is_application": "1",
        "process_id": str(candidate.id), "app_prefix": "NEU",
    })
    assert response.status_code == 303
    page = client.get(response.headers["location"]).text
    assert "Prozesszuordnung nicht geändert" in page
    assert "Interne Feldreferenz" not in page
    db.expire_all()
    assert form.process_id is None and form.app_prefix == "NEU"


def test_relink_checks_published_field_identity_not_a_reused_title(db, workflow_case):
    actor, process, add_form = workflow_case
    form = add_form("Erneut verknüpft", question("bound"))
    version = wf.publish(db, process, actor, "")
    frozen = version.definition_json
    form.process_id = None
    form.schema_json = json.dumps([question("bound", "Wohnort"), question("new")])
    wf.check_form_process_link(form, process)
    assert form.process_id is None and version.definition_json == frozen
    form.schema_json = json.dumps([question("new")])
    with pytest.raises(wf.FormConditionBindingError, match="nicht vorhanden"):
        wf.check_form_process_link(form, process)


def test_legacy_warning_distinguishes_unbound_frozen_and_closed_cases(db, workflow_case):
    from app.db import utcnow
    from conftest import login, settings

    settings(module_forms="1", module_applications="1")
    actor, process, add_form = workflow_case
    form = add_form("Antrag", question("town"))
    raw = json.loads(process.draft_json)
    raw["end_message"] = "{frage:Ortsgemeinde} / {frage:Belegnummer} / {frage-id:town}"
    process.draft_json = json.dumps(raw)
    legacy = ProcessVersion(version=1, definition_json=json.dumps(wf.definition_of(process)))
    process.versions.append(legacy)
    modern = wf.publish(db, process, actor, "")
    process.draft_json = json.dumps({**raw, "end_message": ""})
    latest = wf.publish(db, process, actor, "")
    later_form = add_form("Noch später verknüpft", question("later"))
    rows = [FormResponse(form=form, process_version=version, ref_no=f"WF-WARN-{i}", status="received",
                         track_token=f"synthetic-token-for-test-{i}", answers_json='{"town":"Otterberg"}')
            for i, version in enumerate((legacy, modern, legacy))]
    rows[2].closed_at = utcnow()
    late_case = FormResponse(form=later_form, ref_no="WF-WARN-LATE", status="received")
    db.add_all([*rows, late_case])
    db.flush()
    assert wf.start(db, late_case) and late_case.process_version_id == latest.id
    assert wf.legacy_title_references(rows[0]) == (["Ortsgemeinde"], ["Belegnummer", "Ortsgemeinde"])
    assert wf.legacy_title_references(rows[1]) == ([], [])  # Includes an explicitly reserved follow-up.
    assert wf.legacy_title_references(rows[2]) == ([], [])
    assert wf.legacy_title_references(late_case) == ([], [])
    form.schema_json = json.dumps([question("replacement"), question("town", "Wohnort")])
    db.commit()

    client = login("admin@example.org", "admin-passwort-123")
    for row in [*rows, late_case]:
        page = client.get(f"/forms/{row.form_id}/applications/{row.id}")
        assert page.status_code == 200
        assert ('id="legacy-field-links"' in page.text) is (row.id == rows[0].id)
        if row.id == rows[0].id:
            assert "Bedingungen nach Fragetitel: Ortsgemeinde" in page.text
            assert "Textplatzhalter nach Fragetitel: Belegnummer, Ortsgemeinde" in page.text
    from fastapi.testclient import TestClient
    from app.main import app
    guest = TestClient(app)
    status = guest.get(f"/a/{rows[0].track_token}")
    assert status.status_code == 200 and "Feldbezüge dieses Altvorgangs" not in status.text
    db.refresh(rows[0])
    assert rows[0].process_version_id == legacy.id
    assert not rows[0].tasks and rows[0].status == "received"
