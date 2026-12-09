import hashlib
import json
import re
from datetime import timedelta
from html import unescape
from urllib.parse import urlsplit

from sqlalchemy import func, select

from app import forms
from app.db import Form, FormFillDraft, FormResponse, Notification, SessionLocal, utcnow
from app.security import new_link_token
from conftest import client, csrf_of, settings


def setup_form(*, anonymous=False):
    settings(module_forms="1")
    fields = forms.clean_schema([
        {"id": "request", "type": "short", "title": "Anliegen", "required": True},
        {"type": "pagebreak", "title": "Details"},
        {"id": "notes", "type": "long", "title": "Notiz"},
    ])
    with SessionLocal() as db:
        row = Form(owner_id=1, title="Öffentlicher Musterantrag", internal=False, multiple=True,
                   anonymous=anonymous, draft_days=7, public_token=new_link_token(), schema_json=json.dumps(fields))
        db.add(row)
        db.commit()
        return row.id, "/f/" + row.public_token


def value(page, name):
    return unescape(re.search(fr'name="{name}" value="([^"]*)"', page.text)[1])


def start(c, path, text):
    page = c.get(path)
    return c.post(path + "/entwurf", data={
        "csrf": csrf_of(page.text), "draft_action": "save", "draft_schema": value(page, "draft_schema"),
        "draft_page": "1", "q_notes": text,
    })


def code(page):
    return urlsplit(unescape(re.search(r'id="draft-link" readonly value="([^"]+)"', page.text)[1])).fragment


def open_link(c, path, raw):
    landing = c.get(path + "/entwurf")
    assert landing.status_code == 200 and raw not in landing.text
    return c.post(path + "/entwurf", data={
        "csrf": csrf_of(landing.text), "draft_action": "resume", "resume_code": raw,
    })


def test_guest_link_device_switch_rotate_and_submit_once():
    fid, path = setup_form()
    first, second = client(), client()
    with SessionLocal() as db:
        messages = db.scalar(select(func.count(Notification.id)))
    saved = start(first, path, "Text aus dem ersten Browser")
    assert saved.status_code == 303 and "HttpOnly" in saved.headers["set-cookie"]
    shared = first.get(saved.headers["location"])
    old = code(shared)
    assert shared.headers["cache-control"] == "private, no-store"
    assert shared.headers["referrer-policy"] == "no-referrer"
    assert shared.headers["x-robots-tag"] == "noindex, nofollow"
    with SessionLocal() as db:
        draft = db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == fid))
        assert not draft.user_id and draft.guest_hash == hashlib.sha256(old.encode()).hexdigest()
        assert old not in draft.payload_enc and "Text aus" not in draft.payload_enc
        assert db.scalar(select(func.count(FormResponse.id)).where(FormResponse.form_id == fid)) == 0
        assert db.scalar(select(func.count(Notification.id))) == messages
    assert "Text aus dem ersten Browser" not in second.get(path).text
    assert open_link(second, path, old).status_code == 303
    restored = second.get(path)
    assert "Text aus dem ersten Browser" in restored.text and 'data-start="1"' in restored.text

    rev = value(restored, "draft_revision")
    rotate = first.post(path + "/entwurf", data={"csrf": csrf_of(shared.text), "draft_action": "rotate",
                                                "draft_revision": rev})
    assert rotate.status_code == 303
    new = code(first.get(rotate.headers["location"]))
    assert new != old and open_link(second, path, old).status_code == 404
    assert "Text aus dem ersten Browser" not in second.get(path).text
    assert open_link(second, path, new).status_code == 303

    ready = second.get(path)
    data = {"csrf": csrf_of(ready.text), "draft_revision": value(ready, "draft_revision"),
            "draft_schema": value(ready, "draft_schema"), "q_notes": "Gespeichert"}
    assert second.post(path, data=data).status_code == 422
    assert "Text aus dem ersten Browser" in second.get(path).text
    assert second.post(path, data={**data, "q_request": "Bürgeranliegen"}).status_code == 200
    assert second.post(path, data={**data, "q_request": "Bürgeranliegen"}).status_code == 409
    assert open_link(client(), path, new).status_code == 404
    with SessionLocal() as db:
        assert db.scalar(select(func.count(FormResponse.id)).where(FormResponse.form_id == fid)) == 1
        assert not db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == fid))


def test_guest_link_expires_and_cannot_switch_form():
    fid, path = setup_form()
    _, different = setup_form()
    browser = client()
    post = start(browser, path, "Ablauf")
    raw = code(browser.get(post.headers["location"]))
    assert open_link(client(), different, raw).status_code == 404
    with SessionLocal() as db:
        draft = db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == fid))
        draft.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert open_link(client(), path, raw).status_code == 404
    assert "Fortsetzungslink anzeigen" not in browser.get(path).text
    _, anonymous = setup_form(anonymous=True)
    public = browser.get(anonymous)
    assert 'name="draft_schema"' not in public.text
    assert browser.post(anonymous + "/entwurf", data={"csrf": csrf_of(public.text),
                        "draft_action": "save", "q_notes": "Kein Entwurf"}).status_code == 404


def test_guest_can_revoke_by_deleting_draft():
    fid, path = setup_form()
    browser = client()
    saved = start(browser, path, "Nicht mehr benötigt")
    old = code(browser.get(saved.headers["location"]))
    page = browser.get(path)
    delete = browser.post(path + "/entwurf", data={"csrf": csrf_of(page.text), "draft_action": "delete",
                                                   "draft_revision": value(page, "draft_revision")})
    assert delete.status_code == 303 and open_link(client(), path, old).status_code == 404
    with SessionLocal() as db:
        assert not db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == fid))


def test_migration_preserves_existing_account_draft_rows(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, text
    from app import db as database

    legacy = create_engine(f"sqlite:///{tmp_path / 'drafts.db'}")
    try:
        database.Base.metadata.create_all(legacy)
        with legacy.begin() as conn:
            conn.execute(text("DROP TABLE form_fill_draft_files"))
            conn.execute(text("DROP TABLE form_fill_drafts"))
            conn.execute(text("""CREATE TABLE form_fill_drafts
                (form_id INTEGER NOT NULL, user_id INTEGER NOT NULL, revision VARCHAR(64) NOT NULL,
                 schema_hash VARCHAR(64) NOT NULL, payload_enc TEXT NOT NULL, page INTEGER NOT NULL,
                 expires_at DATETIME NOT NULL, PRIMARY KEY (form_id, user_id))"""))
            conn.execute(text("CREATE INDEX ix_form_fill_drafts_expires_at ON form_fill_drafts(expires_at)"))
            conn.execute(text("INSERT INTO form_fill_drafts VALUES (1, 21, 'rev', 'schema', 'encrypted', 4, '2030-01-01')"))
        monkeypatch.setattr(database, "engine", legacy)
        database._migrate_form_fill_draft_owners()
        database._migrate_form_fill_draft_owners()
        database.Base.metadata.create_all(legacy)
        with legacy.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA foreign_key_list(form_fill_draft_files)").one()[2] == "form_fill_drafts"
            assert conn.execute(text("""
                SELECT form_id, user_id, guest_hash, revision, payload_enc, page FROM form_fill_drafts
            """)).one() == (1, 21, None, "rev", "encrypted", 4)
    finally:
        legacy.dispose()
