"""Record ACL regression: ordinary DMS records and Kita evidence must never share rights."""
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from app.db import Base, User, Group, GroupMember, Setting, DmsArea, DmsAccess, DmsRecord
from app.kita_be_models import KitaModuleBinding
from app import dms, kita_be_dms as kd, organization as org


def test_dynamic_group_acl_and_filing_does_not_expand_other_rights():
    engine=create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        group=Group(name="Kita")
        member=User(name="Member",email="member@example.org",password_hash="x",permissions="",active=True)
        other=User(name="Other",email="other@example.org",password_hash="x",permissions="",active=True)
        db.add_all([group,member,other,Setting(key="module_kita_be",value="1")])
        db.flush()
        db.add(GroupMember(group_id=group.id,user_id=member.id))
        db.add(KitaModuleBinding(id=1,group_id=group.id))
        unsorted=dms.unsorted(db)
        area=DmsArea(name="Ordinary",code="42")
        db.add(area);db.flush()
        db.add(DmsAccess(area_id=area.id,user_id=other.id,level=dms.WRITE))
        db.add(DmsAccess(area_id=unsorted.id,user_id=other.id,level=dms.WRITE))
        evidence=DmsRecord(area_id=unsorted.id,kind="kita_be",title="Kita proof")
        ordinary=DmsRecord(area_id=unsorted.id,kind="manuell",title="Ordinary proof")
        db.add_all([evidence,ordinary]);db.flush()
        assert member.can("kita_be_edit") and member.can("kita_be_read") and not member.can("orgs")
        assert org.protected_group(db,group.id)
        assert not dms.levels(db,member)
        assert dms.folder_levels(db,member)[unsorted.id]==dms.READ
        assert dms.search(db,member,{})[0]==[evidence]
        assert dms.search(db,other,{})[0]==[ordinary]
        assert dms.record_level(db,other,evidence)==0
        assert not kd.may_sort(db,member,evidence,area)
        binding=db.get(KitaModuleBinding,1)
        binding.area_id=area.id
        db.flush()
        assert kd.default_area(db).id==area.id
        assert kd.may_sort(db,member,evidence,area)
        assert dms.move_record(db,evidence,area,member)
        assert dms.search(db,member,{"kind":"kita_be"})[0]==[evidence]
        assert dms.search(db,other,{"kind":"kita_be"})[0]==[]
        db.delete(db.get(GroupMember,(group.id,member.id)))
        db.flush()
        assert not member.can("kita_be_read")
        assert dms.record_level(db,member,evidence)==0
        assert not dms.search(db,member,{})[0]
    engine.dispose()


def test_legacy_migration_preserves_existing_manual_locations():
    engine=create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        legacy=kd.ensure_area(db)
        normal=DmsArea(name="Sorted")
        db.add(normal);db.flush()
        a=DmsRecord(area_id=legacy.id,kind="kita_be",title="Legacy")
        b=DmsRecord(area_id=normal.id,kind="kita_be",title="Sorted",area_manual=True)
        db.add_all([a,b]);db.flush()
        assert kd.migrate_legacy_area(db)==1
        assert a.area_id==dms.unsorted(db).id and b.area_id==normal.id
        assert kd.migrate_legacy_area(db)==0
    engine.dispose()


def test_pending_documents_automatic_recovery_is_idempotent(tmp_path, monkeypatch):
    from app.kita_be_models import KitaDocument, KitaDmsLink, KitaRecord
    import json
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(dms,"files_dir",lambda rid: tmp_path / str(rid))
    with Session(engine) as db:
        db.add_all([Setting(key="module_kita_be",value="1"),Setting(key="module_dms",value="1"),
                    KitaRecord(collection="kitas",key="a",payload='{"name":"Kita Beispiel"}'),
                    KitaRecord(collection="testate",key="a__bauaufsicht",payload=json.dumps({"kita":"a","typ":"bauaufsicht","assetId":"a"*32})),
                    KitaDocument(id="a"*32,name="Bestand.pdf",media_type="application/pdf",content=b"%PDF-1.4 synthetic"),
                    KitaDocument(id="b"*32,name="Fehler.pdf",media_type="application/pdf",content=b"")])
        db.commit()
        assert kd.migrate_pending(db)==(1,1)
        file=kd.destination(db,"a"*32)
        assert file.record.area.system_key==dms.UNSORTED
        assert (tmp_path / str(file.record_id) / file.file).read_bytes()==b"%PDF-1.4 synthetic"
        assert db.get(KitaDocument,"a"*32).content==b""
        assert db.get(KitaDmsLink,"b"*32) is None
        assert kd.migrate_pending(db)==(0,1)
        assert len(list(db.scalars(select(DmsRecord))))==1
    engine.dispose()
