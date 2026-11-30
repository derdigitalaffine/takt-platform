"""Canonical DMS storage for Kita evidence, with live specialist ACL."""
import json
import logging
from sqlalchemy import select, text, update
from .db import DmsArea, DmsRecord, DmsFile, utcnow
from .kita_be_models import KitaModuleBinding
from .kita_be_models import KitaDmsLink, KitaDocument, KitaRecord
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
        if aid in result and visible(db, user):
            result[aid] = 1  # No automatic folder ACL; special records use record-level access.
        else:
            result.pop(aid, None)
    return result


def settings_for(db):
    row = db.get(KitaModuleBinding, 1)
    return {"dms_area_id": row.area_id, "dms_ref_no":row.ref_no} if row else {}


def default_area(db, cfg=None):
    """Use a selected Aktenplan node; otherwise the ordinary unsorted inbox."""
    from . import dms
    cfg = settings_for(db) if cfg is None else cfg
    raw = str(cfg.get("dms_area_id") or "")
    area = db.get(DmsArea, int(raw)) if raw.isdigit() else None
    if area is not None and area.id not in protected_areas(db, dms.areas(db)):
        return area
    return dms.unsorted(db)


def migrate_legacy_area(db):
    """Move only automatically filed old Kita entries, never overwrite a later manual filing."""
    legacy = area_id(db)
    if legacy is None:
        return 0
    rows = list(db.scalars(select(DmsRecord).where(DmsRecord.kind=="kita_be", DmsRecord.area_id==legacy)))
    if not rows:
        return 0
    target = default_area(db)
    for record in rows:
        record.area_id = target.id
        record.area_manual = False
        record.updated_at = utcnow()
    db.flush()
    return len(rows)


def may_sort(db, user, record, target):
    from . import dms
    from .kita_be_tasks import visible
    if not visible(db,user) or not user.can("kita_be_edit") or record.kind!="kita_be" or record.archived_at:
        return False
    if target.id in protected_areas(db,dms.areas(db)):
        return False
    # Sorting does not grant ordinary area access. Use existing write ACL or
    # the specifically configured specialist filing destination / unsorted inbox.
    return (dms.levels(db,user).get(target.id,0)>=dms.WRITE or
            target.system_key==dms.UNSORTED or
            target.id==settings_for(db).get("dms_area_id"))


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
    cfg = settings_for(db)
    dms.unsorted(db)  # Ensure the standard inbox is also available for later manual sorting.
    area = default_area(db,cfg)
    reference = str(kita.get("aktenzeichen") or cfg.get("dms_ref_no") or area.code or "")[:60]
    actor_name = user.name if user else "Kita-Fachmodul (Bestandsübernahme)"
    actor_id = user.id if user else None
    record = DmsRecord(area_id=area.id, kind="kita_be", title=(name + " · " + title)[:300], ref_no=reference, form_title="Kita-Betriebserlaubnisse", status="Abgelegt", owner_id=actor_id, created_by=actor_name, area_manual=False,
                       note="Nachweis aus dem Fachmodul Kita-Betriebserlaubnisse; Änderungen und neue Fassungen werden im Fachmodul geführt.",
                       text=(" ".join([name, title, doc.name, reference])).lower()[:200000])
    db.add(record)
    db.flush()
    file = dms._store(record, doc.name, doc.content, "dokument", actor_name, mime=("application/vnd.openxmlformats-officedocument.wordprocessingml.document" if doc.media_type=="application/docx" else doc.media_type), written_paths=paths)
    file.uploaded_by_id = actor_id
    db.flush()
    link = KitaDmsLink(asset_id=doc.id, file_id=file.id, kita_id=kid, collection=collection, item_key=key)
    db.add(link)
    # Once the DMS write and the metadata commit succeed, there is only one byte store.
    doc.content = b""
    dms.log(db, user, "abgelegt", "Kita-Fachnachweis in geschütztem Fachbereich abgelegt.")
    db.flush()
    return link


def migrate_pending(db, user=None):
    """Retry-safe, per-document migration of the old byte store.

    Each entry commits independently, including its DMS link. A failed
    write rolls back its metadata, deletes only newly written files and
    leaves the original bytes intact. An empty/unrecoverable original
    must never be reported as successfully migrated.
    """
    from . import dms
    from .kita_be_tasks import enabled
    if not dms.enabled(db) or not enabled(db):
        return 0, 0
    data = {c:{} for c in be.COLLECTIONS}
    for row in db.scalars(select(KitaRecord)):
        if row.collection in data:
            data[row.collection][row.key] = json.loads(row.payload)
    from .kita_be_org import apply_master_data
    apply_master_data(db, data)
    references = refs(data)
    ids = list(db.scalars(select(KitaDocument.id).where(
        ~KitaDocument.id.in_(select(KitaDmsLink.asset_id))).order_by(KitaDocument.id)))
    db.rollback()  # No pending writes: caller uses a dedicated session or has committed.
    moved = failed = 0
    for key in ids:
        paths = []
        try:
            # Serialize with the existing upload/migration transaction and
            # recheck the link after locking, including concurrent startup.
            db.execute(update(KitaDocument).where(KitaDocument.id==key).values(name=KitaDocument.name))
            doc = db.get(KitaDocument,key)
            if doc is None or db.get(KitaDmsLink,key):
                db.rollback()
                continue
            ref=references.get(key, ("","",""))
            store(db,user,doc,data,ref,paths)
            from .kita_be_journal import record
            record(db,user,"dms_migration",ref[1],ref[2],ref[0],doc.name)
            db.commit()
            moved += 1
        except Exception:
            db.rollback()
            cleanup(paths)
            failed += 1
            logging.getLogger(__name__).exception("Kita-DMS: Bestandsnachweis konnte nicht übernommen werden.")
    return moved, failed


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
