"""Deleting a step cannot silently rewrite the routes of a published process."""
import json

from sqlalchemy import select

from app import workflow as wf
from app.db import Form, FormResponse, Process, SessionLocal, User
from conftest import csrf_of, login, settings

ADMIN = ("admin@example.org", "admin-passwort-123")


def definition():
    return {"end_inform": False, "steps": [
        {"id": "review", "type": "approval", "name": "Fachfreigabe",
         "goto": "target", "on_reject": "target"},
        {"id": "target", "type": "task", "name": "Rückfrage"},
        {"id": "decision", "type": "task", "name": "Bescheid prüfen",
         "condition": {"source": "step", "key": "target", "op": "eq", "value": "erledigt"}},
    ]}


def test_draft_keeps_missing_targets_and_only_accepts_explicit_repair():
    raw = definition()
    raw["steps"].pop(1)
    normalized = wf.clean_definition(raw)
    assert normalized["steps"][0]["goto"] == normalized["steps"][0]["on_reject"] == "target"
    assert normalized["steps"][1]["condition"]["key"] == "target"
    assert [(e["step_id"], e["field"]) for e in wf.reference_errors(normalized)] == [
        ("review", "goto"), ("review", "on_reject"), ("decision", "condition.key")]
    for invalid in ("decision", ""):
        normalized["steps"][1]["condition"]["key"] = invalid
        assert wf.reference_errors(wf.clean_definition(normalized))[-1]["field"] == "condition.key"
    normalized["steps"][0].update(goto="", on_reject="end")
    normalized["steps"][1]["condition"]["key"] = "review"
    assert wf.reference_errors(wf.clean_definition(normalized)) == []


def test_publish_blocks_broken_draft_without_changing_running_application():
    settings(module_forms="1", module_applications="1")
    client = login(*ADMIN)
    with SessionLocal() as db:
        actor = db.scalar(select(User).where(User.email == ADMIN[0]))
        process = Process(owner_id=actor.id, name="Versuchsprozess", draft_json=json.dumps(definition()))
        db.add(process)
        db.flush()
        form = Form(owner_id=actor.id, process_id=process.id, title="Versuchsantrag", kind="application")
        db.add(form)
        db.flush()
        version = wf.publish(db, process, actor, "")
        db.flush()
        case = FormResponse(form_id=form.id, ref_no="WF-REFERENCE-REVIEW", status="received")
        db.add(case)
        db.flush()
        assert wf.start(db, case)
        db.commit()
        pid, vid, cid = process.id, version.id, case.id

    path = f"/processes/{pid}"
    csrf = csrf_of(client.get(path).text)
    broken = definition()
    broken["steps"].pop(1)
    save = client.post(path + "/save", data={"csrf": csrf, "definition": json.dumps(broken)})
    assert save.status_code == 200 and len(save.json()["reference_errors"]) == 3
    page = client.get(path).text
    assert "Veröffentlichung blockiert" in page and 'data-fix-step="review"' in page
    assert client.post(path + "/publish", data={"csrf": csrf, "note": "Test"}).headers["location"] == path + "#pe-reference-errors"
    with SessionLocal() as db:
        process, case = db.get(Process, pid), db.get(FormResponse, cid)
        assert [v.id for v in process.versions] == [vid]
        assert case.process_version_id == vid
        assert wf.steps_of(case)[0]["on_reject"] == "target"

    broken["steps"][0].update(goto="", on_reject="end")
    broken["steps"][1]["condition"]["key"] = "review"
    assert client.post(path + "/save", data={"csrf": csrf, "definition": json.dumps(broken)}).json()["reference_errors"] == []
    assert client.post(path + "/publish", data={"csrf": csrf}).headers["location"] == path
    with SessionLocal() as db:
        assert db.get(Process, pid).current.id != vid
        assert db.get(FormResponse, cid).process_version_id == vid
