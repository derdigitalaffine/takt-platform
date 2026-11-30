"""One source of truth for facility master data and hierarchy.

Legacy specialist IDs stay unchanged; tasks, DMS links and evidence retain
their references. Never infer identity from a matching name.
"""
import json
import re
from sqlalchemy import select, update
from fastapi import HTTPException
from .db import Organization, Setting
from .org_models import OrgState, OrgAudit
from .kita_be_models import KitaRecord, KitaOrgLink
from . import organization as os, orgs

ROOT_SETTING = "kita_be_import_org_root"
ROOT_NAME = "Importiert von – Kita-Betriebserlaubnisse"
MASTER_FIELDS = {"name", "strasse", "ort", "standortVon"}


def lock_tree(db):
    result = db.execute(update(OrgState).where(OrgState.id == 1).values(version=OrgState.version + 1))
    if result.rowcount != 1:
        raise RuntimeError("Organisationsstruktur noch nicht initialisiert.")


def import_unlinked(db, actor=None):
    """Idempotent on startup and immediately after a legacy ZIP import."""
    db.flush()
    pending = select(KitaRecord).where(KitaRecord.collection == "kitas", ~KitaRecord.key.in_(select(KitaOrgLink.kita_key))).order_by(KitaRecord.key)
    if db.scalar(pending.limit(1)) is None:
        return 0
    lock_tree(db)
    rows = list(db.scalars(pending))
    if not rows:
        return 0
    marker = db.get(Setting, ROOT_SETTING)
    root = db.get(Organization, int(marker.value)) if marker and marker.value.isdigit() else None
    if root is None:
        root = Organization(name=ROOT_NAME, kind="einrichtung", position=100000, active=True,
                            note="Importierte Kita-Fachakten. Die Kita-Knoten können im Organisationsbaum frei in die bestehende Hierarchie eingeordnet werden.")
        db.add(root)
        db.flush()
        if marker:
            marker.value = str(root.id)
        else:
            db.add(Setting(key=ROOT_SETTING, value=str(root.id)))
    imported = {}
    legacy_parents = {}
    for row in rows:
        raw = json.loads(row.payload)
        place = str(raw.get("ort") or "").strip()
        match = re.fullmatch(r"(\d{5})\s+(.+)", place)
        node = Organization(name=str(raw.get("name") or "Unbenannte Kita")[:200], kind="kita", parent_id=root.id,
                            street=str(raw.get("strasse") or "")[:255],
                            zip=match.group(1) if match else "", city=(match.group(2) if match else place)[:200], active=True)
        db.add(node)
        db.flush()
        imported[row.key] = node
        legacy_parents[row.key] = raw.get("standortVon")
        db.add(KitaOrgLink(kita_key=row.key, org_id=node.id))
        db.add(OrgAudit(actor_id=actor.id if actor else None, org_id=node.id, action="kita_import",
                        detail=json.dumps({"source": "kita_be", "key": row.key}, ensure_ascii=False)))
    # Preserve valid original site relations inside this import batch. Never move an
    # already-integrated node or attach a new site outside the import branch implicitly.
    for key, node in imported.items():
        parent = imported.get(legacy_parents[key]) if isinstance(legacy_parents[key],str) else None
        if parent is not None and parent.id != node.id and not orgs.would_cycle(node,parent):
            node.parent = parent
    db.flush()
    return len(rows)


def apply_master_data(db, data, user=None):
    """Project current names, addresses and hierarchy without changing the historical payload."""
    nodes = {n.id: n for n in db.scalars(select(Organization))}
    links = {link.kita_key: link.org_id for link in db.scalars(select(KitaOrgLink))}
    by_org = {oid: kid for kid, oid in links.items()}
    scope = os.context(db,user) if user is not None else None
    for kid, raw in data["kitas"].items():
        node = nodes.get(links.get(kid))
        if not node:
            raw.update(org_id=None, org_path="", org_active=False, org_view=False, org_edit=False)
            continue
        path = orgs.path(node)
        # Fachberechtigung permits facility identity, not unrelated org-tree names.
        visible_path = [p.name for p in path[:-1] if user is None or os.allows(db, user, p.id, "view", scope)]
        raw.update(name=node.name, strasse=node.street or "", ort=" ".join(x for x in (node.zip, node.city) if x),
                   standortVon=next((by_org[p.id] for p in reversed(path[:-1]) if p.id in by_org), ""),
                   org_id=node.id, org_path=" / ".join(visible_path), org_active=bool(os.active_path(db,node.id,nodes)),
                   org_view=bool(user and os.allows(db,user,node.id,"view",scope)),
                   org_edit=bool(user and os.allows(db,user,node.id,"settings",scope)))
    return data


def choices(db, user):
    ctx = os.context(db, user)
    used = set(db.scalars(select(KitaOrgLink.org_id)))
    return [{"id": n.id, "name": n.name, "path": " / ".join(p.name for p in orgs.path(n)[:-1] if os.allows(db,user,p.id,"view",ctx)),
             "address": " ".join(x for x in (n.zip,n.city) if x)}
            for n, _ in orgs.tree(db) if n.kind == "kita" and n.id not in used
            and os.active_path(db,n.id,ctx["nodes"]) and os.allows(db,user,n.id,"view",ctx)]


def select_node(db, user, raw_id):
    try:
        oid = int(raw_id)
    except (ValueError,TypeError):
        raise HTTPException(422,"Bitte eine Kita aus der Organisation auswählen.") from None
    lock_tree(db)
    node = db.get(Organization, oid)
    if not node or node.kind != "kita" or not os.active_path(db, oid) or not os.allows(db,user,oid,"view"):
        raise HTTPException(422,"Nur aktive, für Sie sichtbare Kita-Organisationseinheiten können aufgenommen werden.")
    if db.scalar(select(KitaOrgLink.kita_key).where(KitaOrgLink.org_id == oid)):
        raise HTTPException(409,"Für diese Kita besteht bereits eine Fachakte.")
    return node


def link_for(db, org_id):
    return db.scalar(select(KitaOrgLink).where(KitaOrgLink.org_id == org_id))
