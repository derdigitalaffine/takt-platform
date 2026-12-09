"""A small encrypted staging area; expiry/consumption cascades in the same DB transaction."""
import base64
import hashlib
from io import BytesIO
import json
from pathlib import PurePosixPath

from cryptography.fernet import Fernet, InvalidToken
from fastapi import HTTPException
from sqlalchemy import delete, func, select
from starlette.datastructures import Headers, UploadFile

from . import form_fill_drafts as drafts, forms
from .config import settings
from .db import FormFillDraftFile

LIMIT_MB = 10
LIMIT = LIMIT_MB * 1024 * 1024
TOTAL_LIMIT = 128 * 1024 * 1024


def _cipher():
    key = hashlib.sha256(("form-draft-file:" + settings.secret_key).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _rows(db, draft):
    if draft is None:
        return []
    return db.scalars(select(FormFillDraftFile).where(FormFillDraftFile.draft_id == draft.id)
                      .order_by(FormFillDraftFile.id)).all()


def _metadata(row):
    try:
        return json.loads(_cipher().decrypt(row.metadata_enc.encode("ascii")))
    except (InvalidToken, ValueError):
        raise HTTPException(409, "Eine Entwurfsdatei kann nicht mehr gelesen werden.")


def _file_ids(items):
    return {item["id"]: item for item in forms.questions(items) if item["type"] == "file"}


def display(db, draft, items):
    if not draft or draft.schema_hash != drafts.schema_hash(items):
        return {}
    files = _file_ids(items)
    shown = {}
    for row in _rows(db, draft):
        if row.question_id in files:
            try:
                meta = _metadata(row)
            except HTTPException:
                meta = {"name": "Datei nicht mehr lesbar"}
            shown.setdefault(row.question_id, []).append({"id": row.id, "name": meta["name"]})
    return shown


def _removed(data):
    return {value for value in data.getlist("remove_draft_file") if isinstance(value, str)}


def _fresh(data, name):
    return [f for f in data.getlist(name) if isinstance(f, UploadFile) and f.filename]


def prepare_save(db, draft, items, data):
    """Plan a save without mutation. Files are inspected before changing the draft revision."""
    questions = _file_ids(items)
    current = _rows(db, draft)
    replace = {qid: _fresh(data, "q_" + qid) for qid in questions}
    removed = _removed(data)
    valid = draft and draft.schema_hash == drafts.schema_hash(items)
    kept = [row for row in current if valid and row.question_id in questions
            and not replace[row.question_id] and str(row.id) not in removed]
    used = sum(row.size for row in kept)
    appended = []
    for qid, batch in replace.items():
        error = forms.upload_error(questions[qid], batch)
        if error:
            raise HTTPException(422, error)
        for f in batch:
            if (f.size or 0) > LIMIT - used:
                raise HTTPException(413, f"Entwürfe können insgesamt bis zu {LIMIT_MB} MB Anhänge speichern.")
            raw = f.file.read(LIMIT - used + 1)
            if len(raw) > LIMIT - used:
                raise HTTPException(413, f"Entwürfe können insgesamt bis zu {LIMIT_MB} MB Anhänge speichern.")
            used += len(raw)
            name = PurePosixPath(f.filename.replace("\\", "/")).name[:200] or "Datei"
            data_type = f.content_type or "application/octet-stream"
            # Store a bounded, header-safe type even when the upload metadata is malformed.
            if not data_type.isascii() or any(ord(char) < 32 or ord(char) > 126 for char in data_type):
                data_type = "application/octet-stream"
            metadata = _cipher().encrypt(json.dumps({"name": name, "type": data_type[:100]}).encode()).decode("ascii")
            appended.append({"question_id": qid, "metadata_enc": metadata,
                             "content_enc": _cipher().encrypt(raw), "size": len(raw)})
    if appended:
        removed_size = sum(max(row.size, 1024) for row in current) - sum(max(row.size, 1024) for row in kept)
        total_used = db.scalar(select(func.coalesce(func.sum(func.max(FormFillDraftFile.size, 1024)), 0)))
        if total_used - removed_size + sum(max(x["size"], 1024) for x in appended) > TOTAL_LIMIT:
            raise HTTPException(507, "Der Speicher für Entwurfsdateien ist voll. Bitte später erneut versuchen.")
    return [row.id for row in kept], appended


def persist(db, draft, plan):
    keep, appended = plan
    db.execute(delete(FormFillDraftFile).where(FormFillDraftFile.draft_id == draft.id,
                                              FormFillDraftFile.id.not_in(keep)))
    db.add_all([FormFillDraftFile(draft_id=draft.id, **entry) for entry in appended])


def for_submission(db, draft, items, data, fresh):
    if not draft or draft.schema_hash != drafts.schema_hash(items):
        return {}
    used = _file_ids(items)
    removed = _removed(data)
    restored = {}
    for row in _rows(db, draft):
        name = "q_" + row.question_id
        if row.question_id not in used or str(row.id) in removed or any(f.filename for f in fresh.get(name, [])):
            continue
        meta = _metadata(row)
        try:
            raw = _cipher().decrypt(row.content_enc)
        except InvalidToken:
            raise HTTPException(409, "Eine Entwurfsdatei kann nicht mehr gelesen werden.")
        restored.setdefault(name, []).append(UploadFile(BytesIO(raw), size=row.size, filename=meta["name"],
                                                     headers=Headers({"content-type": meta["type"]})))
    return restored
