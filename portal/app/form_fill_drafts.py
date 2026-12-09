"""Opt-in, expiring drafts with account or capability ownership."""

from datetime import timedelta
import hashlib
import json
import re

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.sqlite import insert

from . import forms
from .db import Form, FormFillDraft, utcnow
from .security import decrypt, encrypt, new_link_token

RETENTION = (7, 30, 90)
TYPES = frozenset({"short", "long", "radio", "checkbox", "dropdown", "date", "datetime", "time",
                   "scale", "color", "address"})


def eligible(form):
    return bool(not form.anonymous and form.draft_days in RETENTION
                and form.public_token and forms.is_open(form))


def schema_hash(items):
    return hashlib.sha256(json.dumps(items, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def current(db, form_id, user_id):
    return db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == form_id,
                                                FormFillDraft.user_id == user_id,
                                                FormFillDraft.expires_at > utcnow()))


def own_open(db, user):
    if not user.can("internal_forms"):
        return []
    rows = db.execute(select(FormFillDraft, Form).join(Form, Form.id == FormFillDraft.form_id)
                      .where(FormFillDraft.user_id == user.id, FormFillDraft.expires_at > utcnow())
                      .order_by(FormFillDraft.expires_at.desc(), Form.id))
    return [(draft, form) for draft, form in rows if form.internal and eligible(form)]


def _token_hash(raw):
    if not isinstance(raw, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32}", raw):
        return None
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


def guest(db, form_id, token):
    hashed = _token_hash(token)
    if hashed is None:
        return None
    return db.scalar(select(FormFillDraft).where(FormFillDraft.form_id == form_id,
                                                FormFillDraft.guest_hash == hashed,
                                                FormFillDraft.expires_at > utcnow()))


def guest_cookie(form):
    return f"takt_draft_{form.id}"


def values(draft):
    return json.loads(decrypt(draft.payload_enc))


def conflict():
    return HTTPException(409, "Der Entwurf ist abgelaufen oder wurde geändert. Öffnen Sie das Formular erneut, "
                        "um den aktuellen Stand zu laden.")


def _draft_where(form_id, user_id, revision):
    return (FormFillDraft.form_id == form_id, FormFillDraft.user_id == user_id,
            FormFillDraft.revision == revision, FormFillDraft.expires_at > utcnow())


def lock_form(db, form, token, *, internal):
    # Serialize with changes in publishing, rights settings and retention.
    result = db.execute(update(Form).where(Form.id == form.id, Form.public_token == token)
                        .values(updated_at=Form.updated_at).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise conflict()
    db.refresh(form)
    if not eligible(form) or form.internal != internal:
        raise conflict()


def check_member(db, user):
    # The request authenticated before the write lock. Refresh account access
    # without touching the session (session validation may commit).
    db.refresh(user)
    if not user.active or not user.can("internal_forms"):
        raise HTTPException(403, "Sie haben keinen Zugriff mehr auf interne Formulare.")


def _changes(form, items, page, entries):
    raw = json.dumps(entries, ensure_ascii=False)
    if len(raw.encode()) > 128_000:
        raise HTTPException(413, "Der Entwurf ist zu groß. Kürzen Sie einige Textfelder.")
    now = utcnow()
    return {"revision": new_link_token(), "schema_hash": schema_hash(items),
            "payload_enc": encrypt(raw), "page": page, "saved_at": now,
            "expires_at": now + timedelta(days=form.draft_days)}


def save(db, form, user, revision, items, page, entries):
    changes = _changes(form, items, page, entries)
    if revision:
        write = update(FormFillDraft).where(*_draft_where(form.id, user.id, revision)).values(**changes)
    else:
        db.execute(delete(FormFillDraft).where(FormFillDraft.form_id == form.id,
                      FormFillDraft.user_id == user.id, FormFillDraft.expires_at <= utcnow()))
        write = insert(FormFillDraft).values(form_id=form.id, user_id=user.id, **changes).on_conflict_do_nothing()
    if db.execute(write).rowcount != 1:
        raise conflict()


def _same_revision(draft, revision):
    return (FormFillDraft.id == draft.id, FormFillDraft.revision == revision,
            FormFillDraft.expires_at > utcnow())


def save_guest(db, form, token, existing, revision, items, page, entries):
    changes = _changes(form, items, page, entries)
    if existing is None:
        token = new_link_token()
        db.add(FormFillDraft(form_id=form.id, guest_hash=_token_hash(token), **changes))
    elif db.execute(update(FormFillDraft).where(*_same_revision(existing, revision)).values(**changes)).rowcount != 1:
        raise conflict()
    return token


def rotate_guest(db, draft, revision):
    token = new_link_token()
    if db.execute(update(FormFillDraft).where(*_same_revision(draft, revision))
                  .values(guest_hash=_token_hash(token), revision=new_link_token())).rowcount != 1:
        raise conflict()
    return token


def consume(db, draft, revision):
    if db.execute(delete(FormFillDraft).where(*_same_revision(draft, revision))).rowcount != 1:
        raise conflict()


def remove(db, form, user, revision):
    if db.execute(delete(FormFillDraft).where(*_draft_where(form.id, user.id, revision))).rowcount != 1:
        raise conflict()


def invalidate(db, form_id):
    db.execute(delete(FormFillDraft).where(FormFillDraft.form_id == form_id))


def purge(db):
    db.execute(delete(FormFillDraft).where(FormFillDraft.expires_at <= utcnow()))
