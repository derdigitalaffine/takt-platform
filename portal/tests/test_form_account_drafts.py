import json
import re
from datetime import timedelta

from sqlalchemy import func, select

from app import form_fill_drafts as drafts, forms, worker
from app.db import Form, FormFillDraft, FormResponse, Notification, SessionLocal, User, utcnow
from app.security import hash_password, new_link_token
from conftest import client, csrf_of, login, settings

ADMIN = ("admin@example.org", "admin-passwort-123")


def create_form():
    settings(module_forms="1")
    with SessionLocal() as db:
        fields = forms.clean_schema([
            {"id": "purpose", "type": "short", "title": "Zweck", "required": True},
            {"type": "pagebreak", "title": "Details"},
            {"id": "details", "type": "long", "title": "Beschreibung"},
            {"id": "upload", "type": "file", "title": "Nachweis"},
        ])
        f = Form(title="Interner Musterantrag", public_token=new_link_token(), internal=True,
                 multiple=True, draft_days=7, schema_json=json.dumps(fields), owner_id=1)
        db.add(f)
        db.commit()
        return f.id, "/f/" + f.public_token


def revision(page):
    return re.search(r'name="draft_revision" value="([^"]*)"', page.text)[1]


def schema(page):
    return re.search(r'name="draft_schema" value="([^"]+)"', page.text)[1]


def save(c, path, page, **answers):
    return c.post(path + "/entwurf", data={"csrf": csrf_of(page.text), "draft_revision": revision(page),
                                          "draft_action": "save", "draft_page": "1", "draft_schema": schema(page), **answers})


def test_account_draft_device_switch_permissions_and_atomic_submit():
    fid, path = create_form()
    first, second = login(*ADMIN), login(*ADMIN)
    with SessionLocal() as db:
        address = f"another-{fid}@example.org"
        db.add(User(name="Andere Testperson", email=address, password_hash=hash_password("test-passwort-123"),
                    permissions="internal_forms"))
        before = db.scalar(select(func.count(Notification.id)))
        db.commit()
    other = login(address, "test-passwort-123")

    page = first.get(path)
    assert page.status_code == 200 and revision(page) == ""
    assert "Im Konto speichern" in page.text
    assert save(first, path, page, q_details="Nur in diesem Konto sichtbar", q_unknown="Nicht übernehmen",
                q_upload="Kein Anhang im Entwurf").status_code == 303
    with SessionLocal() as db:
        d = db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == fid))
        assert d and "Nur in diesem Konto" not in d.payload_enc
        assert drafts.values(d)["details"] == "Nur in diesem Konto sichtbar"
        assert not any(key in drafts.values(d) for key in ["unknown", "upload"])
        assert db.scalar(select(func.count(FormResponse.id)).where(FormResponse.form_id == fid)) == 0
        assert db.scalar(select(func.count(Notification.id))) == before

    resumed = second.get(path)
    assert 'data-start="1"' in resumed.text and "Nur in diesem Konto sichtbar" in resumed.text
    assert resumed.headers["cache-control"] == "private, no-store"
    assert resumed.headers["x-robots-tag"] == "noindex, nofollow"
    inbox = second.get("/forms/inbox")
    assert "Meine Entwürfe" in inbox.text and path in inbox.text
    assert "Nur in diesem Konto" not in other.get(path).text
    assert "Interner Musterantrag" not in other.get("/forms/inbox").text
    assert client().get(path).status_code == 403
    assert other.post(path + "/entwurf", data={"csrf": csrf_of(other.get(path).text),
                      "draft_revision": revision(resumed), "draft_action": "delete"}).status_code == 409
    assert second.post(path + "/entwurf", data={"draft_action": "delete",
                      "draft_revision": revision(resumed)}).status_code in (400, 403)

    # A stale tab cannot overwrite a freshly saved revision.
    assert save(first, path, page, q_details="Alter Stand").status_code == 409
    form_data = {"csrf": csrf_of(resumed.text), "draft_revision": revision(resumed), "draft_schema": schema(resumed), "q_details": "Gespeichert"}
    invalid = second.post(path, data=form_data)
    assert invalid.status_code == 422 and revision(invalid) == revision(resumed)
    assert "Nur in diesem Konto sichtbar" in second.get(path).text
    final = second.post(path, data={**form_data, "q_purpose": "Dienstliche Fortbildung"})
    assert final.status_code == 200
    assert second.post(path, data={**form_data, "q_purpose": "Dienstliche Fortbildung"}).status_code == 409
    with SessionLocal() as db:
        assert db.scalar(select(func.count(FormResponse.id)).where(FormResponse.form_id == fid)) == 1
        assert not db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == fid))


def test_account_draft_expiry_and_disabling():
    fid, path = create_form()
    c = login(*ADMIN)
    assert save(c, path, c.get(path), q_details="Altbestand").status_code == 303
    old = c.get(path)
    with SessionLocal() as db:
        d = db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == fid))
        d.expires_at = utcnow() - timedelta(seconds=1)
        db.commit()
    assert "Altbestand" not in c.get(path).text
    assert save(c, path, old, q_details="Darf nicht wieder erscheinen").status_code == 409
    worker.purge_form_drafts()
    with SessionLocal() as db:
        assert not db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == fid))
    assert save(c, path, c.get(path), q_details="Zweite Fassung").status_code == 303
    config_path = f"/forms/{fid}/settings"
    config = c.get(config_path)
    assert 'name="draft_days"' in config.text
    assert c.post(config_path, data={"csrf": csrf_of(config.text), "internal": "1", "active": "1",
                                     "draft_days": "0"}).status_code == 303
    assert "Zweite Fassung" not in c.get(path).text
    assert "Im Konto speichern" not in c.get(path).text
    with SessionLocal() as db:
        assert not db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == fid))


def test_draft_does_not_restore_fields_after_schema_changes():
    fid, path = create_form()
    c = login(*ADMIN)
    assert save(c, path, c.get(path), q_details="Falscher Sachkontext").status_code == 303
    previous = c.get(path)
    with SessionLocal() as db:
        f = db.get(Form, fid)
        items = json.loads(f.schema_json)
        next(q for q in items if q.get("id") == "details")["title"] = "Geänderter Zweck"
        f.schema_json = json.dumps(items)
        db.commit()
    assert save(c, path, previous, q_details="Alter Kontext").status_code == 409
    page = c.get(path)
    assert "wurde geändert" in page.text and "Falscher Sachkontext" not in page.text
    assert c.post(path + "/entwurf", data={"csrf": csrf_of(page.text), "draft_action": "delete",
                 "draft_revision": revision(page)}).status_code == 303
    assert revision(c.get(path)) == ""
