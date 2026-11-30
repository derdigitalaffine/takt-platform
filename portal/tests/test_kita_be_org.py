"""Kita specialist identity is stable across organization moves and renames."""
import json
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from app.db import Base, Organization, User
from app.org_models import OrgState
from app.kita_be_models import KitaRecord, KitaOrgLink
from app import kita_be_org as ko, kita_be as be, orgs
from fastapi import HTTPException
import pytest


def test_import_move_rename_and_idempotence():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(OrgState(id=1,version=1))
        db.add(KitaRecord(collection="kitas",key="old",payload=json.dumps({"name":"Kita Alt","ort":"12345 Ort","strasse":"Weg 1"})))
        assert ko.import_unlinked(db) == 1
        link = db.get(KitaOrgLink,"old")
        node = db.get(Organization,link.org_id)
        assert node.kind == "kita" and node.parent.name == ko.ROOT_NAME
        assert node.zip == "12345" and node.city == "Ort"
        assert ko.import_unlinked(db) == 0
        new_parent = Organization(name="Fachbereich",kind="abteilung")
        db.add(new_parent)
        db.flush()
        node.parent = new_parent
        node.name = "Kita Neu"
        db.flush()
        assert ko.import_unlinked(db) == 0
        data = {c:{} for c in be.COLLECTIONS}
        data["kitas"]["old"] = json.loads(db.get(KitaRecord,("kitas","old")).payload)
        ko.apply_master_data(db,data)
        assert data["kitas"]["old"]["name"] == "Kita Neu"
        assert data["kitas"]["old"]["org_path"] == "Fachbereich"
        assert db.get(KitaOrgLink,"old").org_id == node.id
        assert orgs.usage(db,node)["Kita-Fachakten"] == 1
    engine.dispose()


def test_selection_rejects_non_kita_and_duplicate():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(OrgState(id=1,version=1))
        admin = User(name="Admin",email="org@example.org",password_hash="x",is_admin=True,active=True)
        other = Organization(name="Other",kind="abteilung")
        kita = Organization(name="Kita",kind="kita")
        db.add_all([admin,other,kita])
        db.flush()
        assert ko.select_node(db,admin,kita.id).id == kita.id
        with pytest.raises(HTTPException):
            ko.select_node(db,admin,other.id)
        db.add(KitaRecord(collection="kitas",key="x",payload='{"name":"Kita"}'))
        db.flush()
        db.add(KitaOrgLink(kita_key="x",org_id=kita.id))
        db.flush()
        with pytest.raises(HTTPException):
            ko.select_node(db,admin,kita.id)
    engine.dispose()
