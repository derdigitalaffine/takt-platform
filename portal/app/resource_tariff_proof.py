"""Eligibility evidence for source-priced bookings.

The tariff and amount stay in the normal tariff/booking model. A receipt
binds uploaded evidence to the exact selected tariff; a staff determination
binds approval to those same files. Merely uploading something is not approval.
"""
import json
import re
import secrets
from pathlib import Path
from hashlib import sha256

from . import resources as rs
from .config import settings
from .resource_input_errors import ResourceInputError
from .db import utcnow

MAX_FILES = 3
MAX_BYTES = 10 * 1024 * 1024


def _digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":")).encode()).hexdigest()


def tariff_of(b):
    return next((t for t in b.resource.tariffs if t.id == b.tariff_id), None)


def required(b):
    tariff = tariff_of(b)
    return bool(b.pricing_basis in ("rules", "native_rules", "individual") and tariff and tariff.needs_proof)


async def validate_uploads(files, *, mandatory):
    if not mandatory:
        if files:
            raise ResourceInputError("Für den gewählten Tarif ist kein Nachweis vorgesehen.")
        return
    if not 1 <= len(files) <= MAX_FILES:
        raise ResourceInputError("Bitte einen bis drei Nachweise für diesen Tarif hochladen.")
    for f in files:
        size = 0
        while chunk := await f.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_BYTES:
                raise ResourceInputError("Jeder Nachweis darf höchstens 10 MB groß sein.")
        await f.seek(0)
        if not size:
            raise ResourceInputError("Ein leerer Nachweis kann nicht berücksichtigt werden.")


def paper_from_form(data,*,mandatory):
    mode=str(data.get("proof_mode") or "")
    ref=" ".join(str(data.get("proof_reference") or "").split())
    description=" ".join(str(data.get("proof_description") or "").split())
    confirmed=data.get("proof_paper_confirm")=="1"
    if mode not in ("","file","paper"):
        raise ValueError("Bitte eine gültige Nachweisart wählen.")
    if mode=="paper":
        if not mandatory or not confirmed or not 1<=len(ref)<=200 or not 1<=len(description)<=500:
            raise ValueError("Bitte den tatsächlich vorliegenden Aktennachweis und seine Fundstelle vollständig bestätigen.")
        return {"reference":ref,"description":description}
    if ref or description or confirmed:
        raise ValueError("Aktennachweisfelder nur bei der ausdrücklich gewählten Nachweisart ausfüllen.")
    return None


def save_paper(b,actor,paper):
    if not b.internal or not required(b) or not actor.active or not paper:
        raise ValueError("Ein interner Aktennachweis kann nur durch die zuständige Verwaltung erfasst werden.")
    answers=rs.answers_of(b)
    if answers.get("proof") or answers.get("proof_paper"):
        raise ValueError("Nachweise wurden bereits erfasst.")
    evidence={"reference":paper["reference"],"description":paper["description"],"actor_id":actor.id,
              "at":utcnow().isoformat()}
    b.answers_json=json.dumps(answers|{"proof_paper":evidence},ensure_ascii=False)
    remember(b)


def receipt(b):
    if not required(b):
        return {}
    tariff = tariff_of(b)
    answers=rs.answers_of(b)
    entries = answers.get("proof")
    paper=answers.get("proof_paper")
    if paper is not None:
        if (not b.internal or entries or type(paper) is not dict or set(paper)!={"reference","description","actor_id","at"}
            or type(paper["actor_id"]) is not int or paper["actor_id"]<=0 or type(paper["at"]) is not str
            or type(paper["reference"]) is not str or not 1<=len(paper["reference"])<=200
            or type(paper["description"]) is not str or not 1<=len(paper["description"])<=500):
            raise ValueError("Der interne Aktennachweis ist ungültig.")
        evidence={"v":2,"booking_id":b.id,"tariff_id":tariff.id,"tariff_name":tariff.name,
                  "tariff_description":tariff.description,"files":[],"paper":paper}
        return evidence|{"digest":_digest(evidence)}
    if type(entries) is not list or not 1 <= len(entries) <= MAX_FILES:
        raise ValueError("Nachweise fehlen.")
    files = []
    seen = set()
    root = settings.data_dir / "resources" / "bookings" / str(b.id)
    for entry in entries:
        name = entry.get("file") if type(entry) is dict else None
        if not isinstance(name, str) or name in seen or not re.fullmatch(r"[a-f0-9]{16}(\.[a-z0-9]{1,10})?", name):
            raise ValueError("Ungültige Nachweisdatei.")
        seen.add(name)
        path = root / name
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= MAX_BYTES:
            raise ValueError("Nachweisdatei fehlt oder ist ungültig.")
        data = path.read_bytes()
        if len(data) != entry.get("size") or len(data) > MAX_BYTES:
            raise ValueError("Nachweisdatei stimmt nicht mit dem Eingang überein.")
        files.append({"file": name, "size": len(data), "sha256": sha256(data).hexdigest(),
                      "name": entry.get("name", "")})
    evidence = {"v": 1, "booking_id": b.id, "tariff_id": tariff.id,
                "tariff_name": tariff.name, "tariff_description": tariff.description,
                "files": files}
    return evidence | {"digest": _digest(evidence)}


def remember(b):
    value = receipt(b)
    b.tariff_proof_json = json.dumps({"receipt": value, "review": {}} if value else {},
                                     ensure_ascii=False, sort_keys=True)


def current_receipt(b):
    try:
        stored = json.loads(b.tariff_proof_json or "{}")
        if not required(b):
            return {} if stored == {} else None
        value = receipt(b)
        if stored.get("receipt") == value:
            return value
    except (ValueError, KeyError, TypeError, AttributeError, OSError):
        pass
    return None


def review(b, actor, values):
    current = current_receipt(b)
    if not current:
        raise ValueError("Der Nachweis fehlt oder stimmt nicht mit dem Eingang überein.")
    if not values or values.get("checked") != "1" or values.get("digest") != current["digest"]:
        raise ValueError("Bitte die aktuellen Nachweise ausdrücklich prüfen.")
    reason = str(values.get("reason") or "").strip()
    if not 1 <= len(reason) <= 500:
        raise ValueError("Bitte kurz begründen, warum die Tarifgruppe zutrifft.")
    result = {"actor_id": actor.id, "actor_name": actor.name, "at": utcnow().isoformat(),
              "reason": reason, "receipt_digest": current["digest"]}
    return {"receipt": current, "review": result}


async def read_uploads(files, *, mandatory):
    await validate_uploads(files, mandatory=mandatory)
    return [{"name": Path(f.filename).name[:200], "type": (f.content_type or "")[:100],
             "data": await f.read(MAX_BYTES + 1)} for f in files]


def discard(bid, entries):
    root = settings.data_dir / "resources" / "bookings" / str(bid)
    for entry in entries:
        name = entry.get("file")
        if isinstance(name, str) and re.fullmatch(r"[a-f0-9]{16}(\.[a-z0-9]{1,10})?", name):
            (root / name).unlink(missing_ok=True)


def save_uploads(b, files):
    if not required(b):
        if files:
            raise ValueError("Für diesen Tarif ist kein Nachweis vorgesehen.")
        return
    if not 1 <= len(files) <= MAX_FILES:
        raise ValueError("Bitte einen bis drei Nachweise für diesen Tarif hochladen.")
    root = settings.data_dir / "resources" / "bookings" / str(b.id)
    entries = []
    try:
        root.mkdir(parents=True, exist_ok=True)
        for file in files:
            body = file["data"]
            if not 0 < len(body) <= MAX_BYTES:
                raise ValueError("Ungültige Nachweisgröße.")
            ext = Path(file["name"]).suffix.lower()
            name = secrets.token_hex(8) + (ext if re.fullmatch(r"\.[a-z0-9]{1,10}", ext) else "")
            path = root / name
            with path.open("xb") as out:
                entries.append({"file": name, "name": file["name"], "size": len(body), "type": file["type"]})
                out.write(body)
        b.answers_json = json.dumps(rs.answers_of(b) | {"proof": entries}, ensure_ascii=False)
        remember(b)
    except (ValueError, OSError):
        discard(b.id, entries)
        raise


def matches_uploads(b, files):
    value = current_receipt(b)
    if value is None:
        return False
    return [(f["name"], f["size"], f["sha256"]) for f in value.get("files", [])] == [
        (f["name"], len(f["data"]), sha256(f["data"]).hexdigest()) for f in files
    ]


def is_proof_file(b, name):
    entries = rs.answers_of(b).get("proof", [])
    if isinstance(entries,list) and any(type(f) is dict and f.get("file") == name for f in entries):
        return True
    try:
        return any(f["file"] == name for f in json.loads(b.tariff_proof_json)["receipt"]["files"])
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def download_matches_receipt(b, name, path):
    try:
        stored = json.loads(b.tariff_proof_json)["receipt"]
        entry = next(f for f in stored["files"] if f["file"] == name)
        if path.is_symlink() or not path.is_file() or path.stat().st_size != entry["size"] or entry["size"] > MAX_BYTES:
            return False
        return sha256(path.read_bytes()).hexdigest() == entry["sha256"]
    except (ValueError, KeyError, TypeError, AttributeError, OSError, StopIteration):
        return False
