import json
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app import form_draft_files as staging, forms, worker
from app.db import Form, FormFillDraft, FormFillDraftFile, FormResponse, SessionLocal, utcnow
from app.security import new_link_token
from conftest import client, csrf_of, login, settings
from test_form_guest_drafts import code, open_link, value

ADMIN = ("admin@example.org", "admin-passwort-123")
FILE = b"%PDF-1.4\nSynthetic fixture, not a real document"


def make_form(internal):
    settings(module_forms="1")
    items = forms.clean_schema([
        {"id": "purpose", "type": "short", "title": "Zweck", "required": True},
        {"id": "proof", "type": "file", "title": "Nachweis", "required": True, "file_types": ["pdf"]},
    ])
    with SessionLocal() as db:
        row = Form(owner_id=1, title="Testformular mit Nachweis", public_token=new_link_token(),
                   internal=internal, draft_days=7, multiple=True, schema_json=json.dumps(items))
        db.add(row)
        db.commit()
        return row.id, "/f/" + row.public_token


def request_values(page, action=None, **extra):
    data = {"csrf": csrf_of(page.text), "draft_schema": value(page, "draft_schema"),
            "draft_revision": value(page, "draft_revision"), **extra}
    if action is not None:
        data["draft_action"] = action
    return data


def attach(c, path, *, name="nachweis.pdf", payload=FILE):
    page = c.get(path)
    return c.post(path + "/entwurf", data=request_values(page, "save", q_purpose="Entwurf"),
                  files={"q_proof": (name, payload, "application/pdf")})


@pytest.mark.parametrize("internal", [False, True])
def test_file_follows_draft_to_second_device_then_into_response(internal):
    fid, path = make_form(internal)
    first, second = (login(*ADMIN), login(*ADMIN)) if internal else (client(), client())
    r = attach(first, path)
    assert r.status_code == 303
    with SessionLocal() as db:
        draft = db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == fid))
        file = db.scalar(select(FormFillDraftFile).where(FormFillDraftFile.draft_id == draft.id))
        assert file.size == len(FILE) and FILE not in file.content_enc and "nachweis.pdf" not in file.metadata_enc
        assert db.scalar(select(func.count(FormResponse.id)).where(FormResponse.form_id == fid)) == 0
    assert not forms.files_dir(fid).exists()
    if not internal:
        assert "nachweis.pdf" not in second.get(path).text
        token = code(first.get(r.headers["location"]))
        assert open_link(second, path, token).status_code == 303
    resumed = second.get(path)
    assert "nachweis.pdf" in resumed.text
    data = request_values(resumed, q_purpose="Eingereicht")
    final = second.post(path, data=data)
    assert final.status_code == 200
    assert second.post(path, data=data).status_code == 409
    with SessionLocal() as db:
        assert db.scalar(select(func.count(FormResponse.id)).where(FormResponse.form_id == fid)) == 1
        response = db.scalar(select(FormResponse).where(FormResponse.form_id == fid))
        info = response.answers["proof"][0]
        assert info["name"] == "nachweis.pdf"
        assert (forms.files_dir(fid, response.id) / info["file"]).read_bytes() == FILE
        assert not db.get(FormFillDraftFile, file.id)


def test_draft_file_replacement_quota_and_expiry(monkeypatch):
    fid, path = make_form(True)
    c = login(*ADMIN)
    assert attach(c, path, name="datei.txt").status_code == 422
    assert attach(c, path, name="erste.pdf").status_code == 303
    monkeypatch.setattr(staging, "LIMIT", len(FILE) - 1)
    assert attach(c, path, name="zu-gross.pdf").status_code == 413
    assert "erste.pdf" in c.get(path).text
    monkeypatch.setattr(staging, "LIMIT", 100_000)
    assert attach(c, path, name="zweite.pdf").status_code == 303
    page = c.get(path)
    assert "zweite.pdf" in page.text and "erste.pdf" not in page.text
    with SessionLocal() as db:
        draft = db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == fid))
        file = db.scalar(select(FormFillDraftFile).where(FormFillDraftFile.draft_id == draft.id))
        file_id = file.id
    deleted = c.post(path + "/entwurf", data=request_values(page, "save", q_purpose="Ohne Datei",
                                                          remove_draft_file=str(file_id)))
    assert deleted.status_code == 303 and "zweite.pdf" not in c.get(path).text
    assert attach(c, path).status_code == 303
    with SessionLocal() as db:
        draft = db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == fid))
        expiring_id = db.scalar(select(FormFillDraftFile.id).where(FormFillDraftFile.draft_id == draft.id))
        draft.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert "nachweis.pdf" not in c.get(path).text
    worker.purge_form_drafts()
    with SessionLocal() as db:
        assert not db.get(FormFillDraftFile, expiring_id)


def test_failed_final_write_leaves_staged_file_without_orphan(monkeypatch):
    fid, path = make_form(True)
    c = login(*ADMIN)
    assert attach(c, path).status_code == 303
    page = c.get(path)

    def fail(*args):
        raise RuntimeError("controlled failure after the normal file write")

    with monkeypatch.context() as patch:
        patch.setattr(forms, "notify_new_response", fail)
        with pytest.raises(RuntimeError, match="controlled failure"):
            c.post(path, data=request_values(page, q_purpose="Nicht eingereicht"))
    assert not any(forms.files_dir(fid).glob("*/*"))
    with SessionLocal() as db:
        assert not db.scalar(select(FormResponse).where(FormResponse.form_id == fid))
    assert "nachweis.pdf" in c.get(path).text
    assert c.post(path, data=request_values(page, q_purpose="Eingereicht")).status_code == 200


@pytest.mark.parametrize("internal", [False, True])
def test_autosave_acknowledges_only_current_explicit_draft_and_never_mutates_files(internal):
    fid, path = make_form(internal)
    c = login(*ADMIN) if internal else client()
    initial = c.get(path)
    attempt = c.post(path + "/entwurf", data=request_values(initial, "save", draft_autosave="1",
                                                             q_purpose="Ohne ausdrückliches Speichern"))
    assert attempt.status_code == 409
    assert attach(c, path).status_code == 303
    restored = c.get(path)
    assert "Letzter bestätigter Speicherstand:" in restored.text
    data = request_values(restored, "save", draft_autosave="1", q_purpose="Automatisch gesichert")
    with SessionLocal() as db:
        draft = db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == fid))
        before = draft.saved_at
        attachment = db.scalar(select(FormFillDraftFile.id).where(FormFillDraftFile.draft_id == draft.id))
    data["remove_draft_file"] = str(attachment)
    ack = c.post(path + "/entwurf", data=data, files={"q_proof": ("soll-nicht-erscheinen.pdf", FILE, "application/pdf")})
    assert ack.status_code == 200 and ack.headers["cache-control"] == "private, no-store"
    assert ack.json()["revision"] != data["draft_revision"] and ack.json()["saved_at"]
    stale = c.post(path + "/entwurf", data={**data, "q_purpose": "Stale"})
    assert stale.status_code == 409
    reopened = c.get(path)
    assert "Automatisch gesichert" in reopened.text
    assert "nachweis.pdf" in reopened.text and "soll-nicht-erscheinen.pdf" not in reopened.text
    with SessionLocal() as db:
        draft = db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == fid))
        assert draft.saved_at > before and db.get(FormFillDraftFile, attachment)
        assert not db.scalar(select(FormResponse).where(FormResponse.form_id == fid))
