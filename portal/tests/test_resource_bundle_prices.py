"""Prices for exact resource bundles are opt-in storage, not a native quote."""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import db as database
from app.db import Base, LawText, Resource, ResourceTariff, ResourceUnit
from app.resource_price_rules import (ResourceBundlePriceRule, ResourcePriceRule, list_rules, preview,
                                      preview_bundle_rule, source_choices, store_bundle_rule, validate)
from app.resource_room_bundles import create_bundle


@pytest.fixture
def store(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'bundle-fees.sqlite3'}")
    event.listen(engine, "connect", database._sqlite_pragmas)
    extension = ResourceBundlePriceRule.__table__
    Base.metadata.create_all(engine, tables=[
        table for table in Base.metadata.sorted_tables if table is not extension
    ])
    with Session(engine) as db, db.begin():
        law = LawText(title="Fiktive Gebührengrundlage", slug="probe-quellen", published=True,
                      body_md="Quellenstand A", valid_from="2030-01-01", valid_until="2040-01-01")
        db.add(law)
        db.flush()
        res = Resource(name="Musterhaus", slug="musterhaus", price_day=9900,
                       legal_json=json.dumps([{"law_id": law.id}]),
                       parts=[ResourceUnit(name=f"Teilraum {i}") for i in range(3)],
                       tariffs=[ResourceTariff(name="Gruppe A"), ResourceTariff(name="Gruppe B")])
        other = Resource(name="Anderes Testhaus", slug="anderes-haus",
                         parts=[ResourceUnit(name=f"Anderer Teilraum {i}") for i in range(2)],
                         tariffs=[ResourceTariff(name="Fremder Tarif")])
        db.add_all([res, other])
        db.flush()
        bundle_a = create_bundle(db, res.id, [p.id for p in res.parts[:2]])
        bundle_b = create_bundle(db, res.id, [p.id for p in res.parts[1:]])
        foreign = create_bundle(db, other.id, [p.id for p in other.parts])
        values = {"tariff_id": str(res.tariffs[0].id), "usage": "Anlass",
                  "source": f"{law.id}:", "source_locator": "Anlage Z, Zeile 1", "amount": "111,20",
                  "state": "fixed", "valid_from": "2035-01-01", "valid_until": "2036-01-01"}
        for room, amount in (("all", "99"), (str(res.parts[0].id), "17")):
            db.add(ResourcePriceRule(resource_id=res.id, **validate(
                res, values | {"room_key": room, "amount": amount}, source_choices(db, res), [])))
        data = (res.id, bundle_a.id, bundle_b.id, foreign.id, values, str(res.tariffs[1].id),
                other.tariffs[0].id, law.id)
    with engine.begin() as conn:
        old_rows = conn.exec_driver_sql("SELECT * FROM resource_price_rules ORDER BY id").all()
        conn.exec_driver_sql("DROP INDEX uq_resource_tariff_scope")
    assert not inspect(engine).has_table(extension.name)
    Base.metadata.create_all(engine)
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        assert conn.exec_driver_sql("SELECT * FROM resource_price_rules ORDER BY id").all() == old_rows
        assert conn.execute(text("PRAGMA foreign_key_check")).all() == []
    yield engine, data
    engine.dispose()


def test_exclusive_non_proportional_exact_lookup_and_unchanged_legacy(store):
    engine, (rid, a, b, foreign, values, tariff2, outside, law_id) = store
    when = {"am": "2035-02-01"}
    with Session(engine) as db, db.begin():
        res = db.get(Resource, rid)
        assert preview_bundle_rule(db, res, a, values | when)["state"] == "missing"
        for bundle, tariff, amount in ((a, values["tariff_id"], "20"), (b, values["tariff_id"], "37"),
                                       (a, tariff2, "98"), (b, tariff2, "51")):
            store_bundle_rule(db, res, bundle, values | {"tariff_id": tariff, "amount": amount})
            assert preview_bundle_rule(db, res, bundle, values | when | {"tariff_id": tariff})["amount_cents"] == int(amount) * 100
        assert preview_bundle_rule(db, res, a, values | {"am": "2036-01-01"})["state"] == "missing"
        store_bundle_rule(db, res, a, values | {"valid_from": "2036-01-01", "valid_until": "2037-01-01",
                                                "state": "free", "amount": ""})
        assert preview_bundle_rule(db, res, a, values | {"am": "2036-01-01"})["amount_cents"] == 0
        with pytest.raises(ValueError, match="überschneidet"):
            store_bundle_rule(db, res, a, values | {"valid_from": "2035-06-01"})
        for invalid, override in ((foreign, {}), (a, {"room_key": "all"}), (a, {"tariff_id": str(outside)})):
            with pytest.raises(ValueError):
                preview_bundle_rule(db, res, invalid, values | when | override)
        laws = source_choices(db, res)
        assert len(list_rules(db, res)) == 2
        assert preview(res, values | when | {"room_key": "all"}, list_rules(db, res), laws)["amount_cents"] == 9900
        with pytest.raises(ValueError):
            preview(res, values | when | {"room_key": f"bundle:{a}"}, list_rules(db, res), laws)
        db.get(LawText, law_id).body_md = "Quellenstand B"
        checked = preview_bundle_rule(db, res, a, values | when)
        assert checked["amount_cents"] is None and checked["state"] == "manual"


def test_database_rejects_cross_resource_binding_and_removes_only_complete_resource(store):
    engine, (rid, a, b, foreign, values, tariff2, outside, law_id) = store
    with Session(engine) as db, db.begin():
        res = db.get(Resource, rid)
        row = store_bundle_rule(db, res, a, values)
        snapshot = {field.name: getattr(row, field.name) for field in row.__table__.columns if field.name != "id"}
    for illegal in ({"bundle_id": foreign}, {"tariff_id": outside}, {"amount_cents": None},
                    {"valid_until": "2034-01-01"}):
        with Session(engine) as db, pytest.raises(IntegrityError), db.begin():
            db.add(ResourceBundlePriceRule(**(snapshot | illegal)))
    with Session(engine) as db, pytest.raises(IntegrityError), db.begin():
        db.delete(db.get(ResourceTariff, int(values["tariff_id"])))
    with Session(engine) as db, db.begin():
        db.delete(db.get(Resource, rid))
    with Session(engine) as db:
        assert db.scalars(select(ResourceBundlePriceRule)).all() == []
        assert db.scalars(select(ResourcePriceRule)).all() == []
        assert len(db.scalars(select(Resource)).all()) == 1



def test_overlapping_writes_are_serialized_for_one_bundle(store):
    engine, (rid, a, b, foreign, values, tariff2, outside, law_id) = store
    gate = Barrier(2, timeout=5)

    def store_rule(start):
        try:
            with Session(engine) as db, db.begin():
                res = db.get(Resource, rid)
                gate.wait()
                store_bundle_rule(db, res, a, values | {"valid_from": start})
            return "stored"
        except ValueError as exc:
            assert "überschneidet" in str(exc)
            return "overlap"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(store_rule, day) for day in ("2035-02-01", "2035-03-01")]
        assert sorted(job.result(timeout=10) for job in results) == ["overlap", "stored"]
    with Session(engine) as db:
        assert len(db.scalars(select(ResourceBundlePriceRule)).all()) == 1
