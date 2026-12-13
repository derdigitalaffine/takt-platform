"""Real SQLite schema and repository service; no portal state is used."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import create_engine, delete, event, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import db as database
from app.db import Base, Resource, ResourceTariff, ResourceUnit
from app.resource_price_rules import ResourcePriceRule
from app.resource_room_bundles import (
    ResourceRoomBundle,
    ResourceRoomBundleMember,
    create_bundle,
    load_bundle,
)


@pytest.fixture
def fresh_database(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'exact-room-set.sqlite3'}")
    event.listen(engine, "connect", database._sqlite_pragmas)
    yield engine
    engine.dispose()


def seed(engine):
    with Session(engine) as db, db.begin():
        resource = Resource(name="Synthetic venue", slug="venue", parts=[
            ResourceUnit(name=f"Teilraum {i}") for i in range(3)
        ], tariffs=[ResourceTariff(name="Standard")])
        other = Resource(name="Second venue", slug="other", parts=[ResourceUnit(name="Anderer Raum")])
        db.add_all([resource, other])
        db.flush()
        slots = tuple(room.id for room in resource.parts)
        rule = ResourcePriceRule(resource_id=resource.id, tariff_id=resource.tariffs[0].id,
                                 usage="Probe", usage_key="probe", state="fixed", amount_cents=1730,
                                 valid_from="2030-01-02", valid_until="", source_anchor="p1",
                                 source_locator="Synthetische Lesefassung", source_digest="fixture")
        db.add(rule)
        db.flush()
        return resource.id, slots, other.id, other.parts[0].id, rule.id


def test_additive_existing_schema_can_retry_without_changing_old_prices(fresh_database):
    engine = fresh_database
    new_tables = {ResourceRoomBundle.__table__, ResourceRoomBundleMember.__table__}
    Base.metadata.create_all(engine, tables=[
        table for table in Base.metadata.sorted_tables if table not in new_tables
    ])
    resource, slots, _, _, rule_id = seed(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP INDEX uq_resource_unit_scope")
        old = conn.exec_driver_sql("SELECT * FROM resource_price_rules").one()
    assert not inspect(engine).has_table("resource_room_bundle_members")

    def fail_before_member_ddl(conn, cursor, statement, params, context, executemany):
        if "CREATE TABLE resource_room_bundle_members" in statement:
            raise RuntimeError("controlled setup interruption")

    event.listen(engine, "before_cursor_execute", fail_before_member_ddl)
    with pytest.raises(RuntimeError, match="controlled setup"):
        Base.metadata.create_all(engine)
    event.remove(engine, "before_cursor_execute", fail_before_member_ddl)
    assert not inspect(engine).has_table("resource_room_bundle_members")
    Base.metadata.create_all(engine)
    Base.metadata.create_all(engine)
    with Session(engine) as db, db.begin():
        bundle = create_bundle(db, resource, slots[:2])
        assert load_bundle(db, resource, bundle.id) == bundle
        assert db.get(ResourcePriceRule, rule_id).room_key == "all"
        assert db.execute(text("SELECT * FROM resource_price_rules")).one() == old
        assert db.execute(text("PRAGMA foreign_key_check")).all() == []


def test_one_exact_set_per_resource_even_with_concurrent_reversed_submissions(fresh_database):
    engine = fresh_database
    Base.metadata.create_all(engine)
    resource, slots, other, _, _ = seed(engine)
    gate = Barrier(2, timeout=5)

    def save(rooms):
        with Session(engine) as db, db.begin():
            gate.wait()
            return create_bundle(db, resource, rooms)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(save, slots[:2])
        b = pool.submit(save, slots[:2][::-1])
        first, second = a.result(timeout=8), b.result(timeout=8)
    assert first == second and first.room_unit_ids == slots[:2]
    with Session(engine) as db, db.begin():
        assert load_bundle(db, other, first.id) is None
        different = create_bundle(db, resource, slots[1:])
        assert different.id != first.id
    with Session(engine) as db:
        assert len(list(db.scalars(select(ResourceRoomBundle.id)))) == 2


def test_reject_invalid_sets_and_prevent_cross_resource_persistence(fresh_database):
    engine = fresh_database
    Base.metadata.create_all(engine)
    resource, slots, other, outside, _ = seed(engine)
    for invalid in [(slots[0],), (slots[0],) * 2, (slots[0], outside), (True, slots[0]), tuple(range(1, 52))]:
        with Session(engine) as db, pytest.raises(ValueError), db.begin():
            create_bundle(db, resource, invalid)
    with Session(engine) as db, db.begin():
        bundle = create_bundle(db, resource, slots[:2])
    with Session(engine) as db, pytest.raises(IntegrityError), db.begin():
        db.add(ResourceRoomBundleMember(bundle_id=bundle.id, resource_id=resource, room_unit_id=outside))
    with Session(engine) as db, pytest.raises(IntegrityError), db.begin():
        db.add(ResourceRoomBundleMember(bundle_id=bundle.id, resource_id=other, room_unit_id=outside))
    with Session(engine) as db, pytest.raises(IntegrityError), db.begin():
        db.execute(delete(ResourceUnit).where(ResourceUnit.id == slots[0]))
    with Session(engine) as db, db.begin():
        assert load_bundle(db, resource, bundle.id) == bundle
        db.delete(db.get(Resource, resource))
    with Session(engine) as db:
        assert db.get(Resource, other) is not None
        assert load_bundle(db, resource, bundle.id) is None
        assert list(db.scalars(select(ResourceRoomBundleMember.room_unit_id))) == []


def test_partial_or_replaced_membership_never_resolves_to_existing_identity(fresh_database):
    engine = fresh_database
    Base.metadata.create_all(engine)
    resource, slots, _, _, _ = seed(engine)
    with Session(engine) as db, db.begin():
        first = create_bundle(db, resource, slots[:2])
    with engine.begin() as conn:
        conn.execute(delete(ResourceRoomBundleMember).where(
            ResourceRoomBundleMember.bundle_id == first.id, ResourceRoomBundleMember.room_unit_id == slots[1]
        ))
        conn.execute(ResourceRoomBundleMember.__table__.insert(), {
            "bundle_id": first.id, "resource_id": resource, "room_unit_id": slots[2],
        })
    with Session(engine) as db, db.begin():
        with pytest.raises(ValueError, match="Zusammenstellung"):
            load_bundle(db, resource, first.id)
        with pytest.raises(ValueError, match="Zusammenstellung"):
            create_bundle(db, resource, slots[:2])
        assert create_bundle(db, resource, slots[1:]).id != first.id
