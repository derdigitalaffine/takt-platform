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
