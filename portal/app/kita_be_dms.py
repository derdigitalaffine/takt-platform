"""Canonical DMS storage for Kita evidence, with live specialist ACL."""
from sqlalchemy import select, text
from .db import DmsArea, DmsRecord, DmsFile, utcnow
from .kita_be_models import KitaDmsLink, KitaDocument
from . import kita_be as be

AREA = "kita_be"


def area_id(db):
    return db.scalar(select(DmsArea.id).where(DmsArea.system_key == AREA).order_by(DmsArea.id).limit(1))


def ensure_area(db):
    db.execute(text("UPDATE dms_areas SET position=position WHERE id=-1"))
    existing = area_id(db)
    if existing is not None:
        return db.get(DmsArea, existing)
    a = DmsArea(name="Kita-Betriebserlaubnisse", description="Geschützte Fachnachweise. Dokumente werden im Kita-Modul abgelegt und versioniert; hier nur Recherche und Vorschau.", system_key=AREA, position=5000)
    db.add(a)
    db.flush()
    return a


def protected_areas(db, areas):
    roots = {a.id for a in areas if a.system_key == AREA}
    ids = set(roots)
    while True:
        extra = {a.id for a in areas if a.parent_id in ids} - ids
        if not extra:
            return ids
        ids.update(extra)


def constrain_levels(db, user, result, areas):
    from .kita_be_tasks import visible
    for aid in protected_areas(db, areas):
        if visible(db, user):
            result[aid] = 1  # Fachmodul owns updates; generic DMS edits are intentionally read-only.
        else:
            result.pop(aid, None)
    return result


def refs(data):
    found = {}
    for c in ("testate", "auflagen", "schulungen"):
        for key, d in data[c].items():
            for value in [d, *(d.get("historie") or [])]:
                if isinstance(value, dict) and value.get("assetId"):
                    found.setdefault(value["assetId"], (d.get("kita", ""), c, key))
    return found


def store(db, user, doc, data, ref, paths):
    from . import dms
    if not dms.enabled(db):
        raise ValueError("Für Dokumente muss die TAKT-Ablage aktiviert sein.")
    if db.get(KitaDmsLink, doc.id):
        return db.get(KitaDmsLink, doc.id)
    if not doc.content:
        raise ValueError("Der bisherige Dokumentinhalt fehlt.")
    kid, collection, key = ref
    kita = data["kitas"].get(kid, {})
    name = kita.get("name", "Nicht zugeordnete Einrichtung")
    row = data.get(collection, {}).get(key, {})
    title = be.TESTATE.get(row.get("typ"), "") if collection == "testate" else "Schulungsnachweis" if collection == "schulungen" else "Auflagennachweis" if collection == "auflagen" else "Bestandsnachweis"
    if not title:
        title = be.TESTATE.get(key.rsplit("__", 1)[-1], "Testat")
    area = ensure_area(db)
    record = DmsRecord(area_id=area.id, kind="kita_be", title=(name + " · " + title)[:300], ref_no=str(kita.get("aktenzeichen") or "")[:60], form_title="Kita-Betriebserlaubnisse", status="Abgelegt", owner_id=user.id, created_by=user.name, area_manual=True,
                       note="Nachweis aus dem Fachmodul Kita-Betriebserlaubnisse; Änderungen und neue Fassungen werden im Fachmodul geführt.",
                       text=(" ".join([name, title, doc.name])).lower()[:200000])
    db.add(record)
    db.flush()
    file = dms._store(record, doc.name, doc.content, "dokument", user.name, mime=doc.media_type, written_paths=paths)
    file.uploaded_by_id = user.id
    db.flush()
    link = KitaDmsLink(asset_id=doc.id, file_id=file.id, kita_id=kid, collection=collection, item_key=key)
    db.add(link)
    # Once the DMS write and the metadata commit succeed, there is only one byte store.
    doc.content = b""
    dms.log(db, user, "abgelegt", "Kita-Fachnachweis in geschütztem Fachbereich abgelegt.")
    db.flush()
    return link


def cleanup(paths):
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def destination(db, asset_id):
    link = db.get(KitaDmsLink, asset_id)
    file = db.get(DmsFile, link.file_id) if link else None
    if not file or file.record.kind != "kita_be":
        return None
    return file


def record_link(db, record):
    if record.kind != "kita_be":
        return None
    return db.scalar(select(KitaDmsLink).join(DmsFile, DmsFile.id == KitaDmsLink.file_id).where(DmsFile.record_id == record.id))
