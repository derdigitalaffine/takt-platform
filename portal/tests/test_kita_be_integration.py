"""Synthetic regression coverage; real facility data never enters the public repository."""
from datetime import date
from types import SimpleNamespace
import json
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from fastapi import HTTPException
from app import kita_be as be, kita_be_tasks as kt, kita_be_dms as kd, tasks as ts, dms, profiles, dms_lifecycle
from app.db import Base, User, Setting, Absence, to_local
from app.kita_be_models import KitaRecord, KitaDocument, KitaDmsLink, KitaTaskLink
from app.task_models import TaskReminder


@pytest.fixture
def local_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([Setting(key="module_kita_be", value="1"), Setting(key="module_tasks", value="1"), Setting(key="module_dms", value="1")])
        db.flush()
        yield db
        db.rollback()
    engine.dispose()


def person(db, key, permission):
    u = User(name=key, email=key + "@example.org", password_hash="not-a-login", permissions=permission, active=True)
    db.add(u)
    db.flush()
    return u


def source():
    data = {c: {} for c in be.COLLECTIONS}
    data["kitas"]["example"] = {"name": "Kita Muster", "ort": "12345 Musterstadt", "antragZiel": "2027-02-01"}
    data["testate"]["example__bauaufsicht"] = {"kita": "example", "typ": "bauaufsicht", "status": "Liegt vor", "gueltigBis": "2027-05-31"}
    return data


def test_native_assignment_permission_reminder_and_revocation(local_db):
    db = local_db
    editor = person(db, "editor", "kita_be_edit")
    reader = person(db, "reader", "kita_be_read")
    other = person(db, "other", "tasks_manage")
    proxy = person(db, "proxy", "kita_be_read")
    data = source()
    db.add(KitaRecord(collection="kitas", key="example", payload=json.dumps(data["kitas"]["example"])))
    db.flush()
    assert {u.id for u in kt.people(db)} == {editor.id, reader.id, proxy.id}
    with pytest.raises(ts.Invalid):
        kt.create(db, editor, data, "testate", "example__bauaufsicht", date(2026, 11, 30), {"assignee_id": other.id, "due_date": "2027-05-31"})
    task, created = kt.create(db, editor, data, "testate", "example__bauaufsicht", date(2026, 11, 30), {"assignee_id": reader.id, "due_date": "2027-05-31"})
    assert created and task.assignee_id == reader.id
    assert kt.create(db, editor, data, "testate", "example__bauaufsicht", date(2026, 11, 30), {"assignee_id": reader.id})[0].id == task.id
    link = db.get(KitaTaskLink, task.id)
    reminder = db.get(TaskReminder, link.reminder_id)
    from datetime import timedelta
    assert to_local(task.due_at + timedelta(minutes=reminder.offset_minutes)).date() == date(2026, 12, 1)
    assert ts.get(db, reader, task.id) == task
    with pytest.raises(HTTPException):
        ts.get(db, other, task.id)
    assert not ts.may_work(proxy, task)
    from app.absence import today
    db.add(Absence(user_id=reader.id, substitute_id=proxy.id, creator_id=reader.id, starts_on=today(), ends_on=today(), status="confirmed"))
    db.flush()
    assert ts.may_work(proxy, task)
    ts.transition(db, proxy, task, "in_progress")
    with pytest.raises(ts.Invalid):
        ts.update(db, editor, task, {**ts.form_values(task), "assignee_id": str(other.id)})
    reader.permissions = ""
    db.flush()
    with pytest.raises(HTTPException):
        ts.get(db, reader, task.id)
    assert not ts.may_work(proxy, task)
    db.get(Setting, "module_kita_be").value = "0"
    db.flush()
    with pytest.raises(HTTPException):
        ts.get(db, editor, task.id)


def test_dms_canonical_storage_acl_and_protection(local_db, monkeypatch, tmp_path):
    db = local_db
    editor = person(db, "editor", "kita_be_edit")
    reader = person(db, "reader", "kita_be_read")
    other = person(db, "other", "dms_admin")
    monkeypatch.setattr(dms, "files_dir", lambda rid: tmp_path / str(rid))
    doc = KitaDocument(id="a"*32, name="Test.pdf", media_type="application/pdf", content=b"%PDF-1.4\nsynthetic")
    db.add(doc)
    db.flush()
    paths = []
    link = kd.store(db, editor, doc, source(), ("example", "testate", "example__bauaufsicht"), paths)
    db.flush()
    file = kd.destination(db, doc.id)
    assert doc.content == b"" and file.id == link.file_id and paths[0].read_bytes().startswith(b"%PDF-")
    assert kd.store(db, editor, doc, source(), ("example", "testate", "example__bauaufsicht"), paths).file_id == file.id
    assert len(paths) == 1
    assert dms.record_level(db, reader, file.record) == dms.READ
    assert dms.record_level(db, editor, file.record) == dms.READ
    assert dms.record_level(db, other, file.record) == 0
    assert any("Kita-Fachnachweis" in r for r in dms_lifecycle.file_protection(db, file))
    from app.ai_dms import eligible
    assert not eligible(file.record)
    db.get(Setting, "module_kita_be").value = "0"
    db.flush()
    assert dms.record_level(db, reader, file.record) == 0


def test_original_templates_signature_and_month_boundary():
    data = source()
    data["kontakte"]["x"] = {"name": "Frau Beispiel", "email": "amt@example.org", "stelle": "Bauaufsicht"}
    sig = "Im Auftrag\nMuster"
    user = SimpleNamespace(email_signature_enc=profiles.store_email_signature(sig))
    assert profiles.email_signature(user) == sig
    assert sig not in user.email_signature_enc
    assert "email_signature" not in profiles.FIELDS
    mail = be.mail_text(data, "example", "bauaufsicht", signature=profiles.email_signature(user))
    assert mail["to"] == "amt@example.org"
    assert mail["body"].startswith("Sehr geehrte Frau Beispiel,")
    assert "zwei Termine Anfang Januar 2027" in mail["body"]
    assert "18.01.2027" in mail["body"]
    assert mail["body"].endswith(sig)
    assert be.reminder_date(date(2027, 5, 31), "testat", {}) == date(2026, 12, 1)
    assert be.reminder_date(date(2027, 5, 31), "days30", {}) == date(2027, 5, 1)
