import json
import pytest
from app import resource_price_rules as rules, resource_rule_policies as policies
from app.db import Resource, SessionLocal
from app.resource_price_rules import ResourcePriceRule
from sqlalchemy import select
from test_resource_price_rules import matrix, session, _native_request_setup


def fields():
    return {
        "state": "event_tier",
        "amount": "",
        "usage": "Staffelveranstaltung",
        "event_tier_upto_1": "50",
        "event_tier_amount_1": "25,00",
        "event_tier_locator_1": "§ 5 Stufe 1",
        "event_tier_upto_2": "100",
        "event_tier_amount_2": "40,00",
        "event_tier_locator_2": "§ 5 Stufe 2",
    }


@pytest.mark.parametrize(
    "number,amount", [(1, 2500), (50, 2500), (51, 4000), (100, 4000)]
)
def test_event_tier_boundary(number, amount):
    policy = policies.load(policies.event_from_form(fields()))
    q = policies.event_component(policy, str(number))
    assert q["cents"] == amount and q["qty"] == 1


@pytest.mark.parametrize("number", [0, 101])
def test_event_tier_missing_count_or_overflow_is_unresolved(number):
    with pytest.raises(ValueError):
        policies.event_component(
            policies.load(policies.event_from_form(fields())), str(number)
        )


def test_unbounded_explicit_zero_band_is_not_inferred():
    data = fields() | {
        "event_tier_upto_3": "0",
        "event_tier_amount_3": "0,00",
        "event_tier_locator_3": "§ 5 ausdrückliche Befreiung",
    }
    policy = policies.load(policies.event_from_form(data))
    assert policies.event_component(policy, "101")["cents"] == 0


def test_event_tier_is_sourced_once_over_multiple_days_and_bound_to_persons(matrix):
    _native_request_setup(matrix)
    staff, url, data = session(matrix)
    assert staff.post(url, data=data | fields()).status_code == 303
    with SessionLocal.begin() as db:
        res = db.get(Resource, matrix[0])
        res.mode = "request"
        res.max_advance_days = 5000
        row = db.scalars(
            select(ResourcePriceRule).where(
                ResourcePriceRule.resource_id == res.id,
                ResourcePriceRule.usage == "Staffelveranstaltung",
            )
        ).one()
        assert row.state == "manual" and row.amount_cents is None
        values = {
            "room_key": "all",
            "tariff_id": data["tariff_id"],
            "usage": "Staffelveranstaltung",
            "am": "2035-09-11",
            "bis": "2035-09-12",
            "folge_nutzung": "Staffelveranstaltung",
            "persons": "51",
        }
        q = rules.quote_rule_booking(db, res, values)
        native = rules.quote_native_request(db, res, values, 1)
        assert q["rent_cents"] == 4000 and q["lines"] == native["lines"]
        assert [x["rent_cents"] for x in q["day_proof"]] == [4000, 0]
        assert all(x["source_locator"] == "§ 5 Stufe 2" for x in q["day_proof"])
        assert (
            rules.quote_rule_booking(db, res, values | {"persons": "50"})["rent_cents"]
            == 2500
        )
        policy = json.loads(row.policy_json)
        policy["rows"][1]["source_locator"] = "Neue Fundstelle bei gleichem Betrag"
        row.policy_json = json.dumps(policy)
        db.flush()
        assert rules.quote_rule_booking(db, res, values)["revision"] != q["revision"]


def test_additive_price_fields_have_database_defaults_on_fresh_and_upgraded_schema(
    tmp_path, monkeypatch
):
    from app import db as database
    from app.db import ResourceBooking,ResourceClub
    from datetime import datetime
    from sqlalchemy import MetaData, Table, create_engine, text

    engine = create_engine(f"sqlite:///{tmp_path / 'rollback.sqlite'}")
    try:
        database.Base.metadata.create_all(engine)
        with engine.begin() as conn:
            rid = conn.execute(
                Resource.__table__.insert().values(name="Bestand", slug="bestand")
            ).inserted_primary_key[0]
            conn.execute(
                ResourceBooking.__table__.insert().values(
                    ref="RB-Test",
                    resource_id=rid,
                    starts_at=datetime(2035, 1, 1),
                    ends_at=datetime(2035, 1, 2),
                    token="testtoken",
                    total_cents=1234,
                )
            )
            resources_table = Table("resources", MetaData(), autoload_with=conn)
            booking_table = Table("resource_bookings", MetaData(), autoload_with=conn)
            existing = dict(conn.execute(select(resources_table)).mappings().one())
            new_fields = {"price_rule_mode", "price_hour_started"}
            old = {k: v for k, v in existing.items() if k not in new_fields | {"id"}}
            conn.execute(
                resources_table.insert().values(old | {"slug": "alter-client"})
            )
            assert conn.execute(
                text(
                    "SELECT price_rule_mode,price_hour_started FROM resources WHERE slug='alter-client'"
                )
            ).one() == ("legacy", 0)
            existing = dict(conn.execute(select(booking_table)).mappings().one())
            new_booking_fields = {
                "pricing_basis",
                "rule_inputs_json",
                "deposit_evidence_json",
                "extra_rule_evidence_json",
                "individual_evidence_json",
                "tariff_proof_json",
                "period_promotion_json",
                "deferred_extra_json",
                "actual_settlement_json",
                "cancel_policy_json",
                "notice_proof_json",
                "annual_quota_proof_json",
                "periodic_proof_json",
                "person_evidence_json",
                "event_price_evidence_json",
                "cancellation_record_json",
                "individual_intent_json",
                "individual_offer_json",
                "individual_acceptance_json",
                "individual_verified_at",
                "individual_verify_link_digest",
            }
            old = {
                k: v
                for k, v in existing.items()
                if k not in new_booking_fields | {"id"}
            }
            conn.execute(
                booking_table.insert().values(
                    old | {"ref": "RB-Alt", "token": "oldtoken"}
                )
            )
            assert conn.execute(
                text(
                    "SELECT pricing_basis,rule_inputs_json,deposit_evidence_json,extra_rule_evidence_json FROM resource_bookings WHERE ref='RB-Alt'"
                )
            ).one() == ("legacy", "{}", "{}", "[]")
            conn.execute(ResourceClub.__table__.insert().values(name="Altverein",email="altverein@example.org",billing="monthly"))
            conn.execute(text("ALTER TABLE resource_clubs DROP COLUMN monthly_due_days"))
            conn.execute(text("ALTER TABLE resource_clubs DROP COLUMN monthly_due_reference"))
            for name in new_fields:
                conn.execute(text(f"ALTER TABLE resources DROP COLUMN {name}"))
            conn.execute(text("DROP INDEX ix_resource_bookings_individual_verify_link_digest"))
            for name in new_booking_fields:
                conn.execute(text(f"ALTER TABLE resource_bookings DROP COLUMN {name}"))
            for table in ("resource_price_rules", "resource_bundle_price_rules"):
                conn.execute(text(f"ALTER TABLE {table} DROP COLUMN policy_json"))
        monkeypatch.setattr(database, "engine", engine)
        database._migrate()
        database._migrate()
        with engine.connect() as conn:
            assert conn.execute(
                text(
                    "SELECT price_rule_mode,price_hour_started FROM resources WHERE slug='bestand'"
                )
            ).one() == ("legacy", 0)
            assert conn.execute(
                text(
                    "SELECT total_cents,pricing_basis,rule_inputs_json,deposit_evidence_json,extra_rule_evidence_json FROM resource_bookings WHERE ref='RB-Test'"
                )
            ).one() == (1234, "legacy", "{}", "{}", "[]")
            assert conn.execute(text("SELECT individual_intent_json,individual_offer_json,individual_acceptance_json,individual_verified_at,individual_verify_link_digest FROM resource_bookings WHERE ref='RB-Test'")).one() == ("{}", "{}", "{}", None, "")
            assert conn.execute(text("SELECT tariff_proof_json FROM resource_bookings WHERE ref='RB-Test'")).scalar_one() == "{}"
            assert conn.execute(text("SELECT period_promotion_json FROM resource_bookings WHERE ref='RB-Test'")).scalar_one() == "{}"
            assert conn.execute(text("SELECT annual_quota_id,annual_quota_proof_json FROM resource_bookings WHERE ref='RB-Test'")).one()==(None,"{}")
            assert conn.execute(text("SELECT annual_quota_id,annual_quota_proof_json FROM resource_bookings WHERE ref='RB-Alt'")).one()==(None,"{}")
            assert conn.execute(text("SELECT periodic_agreement_id,periodic_proof_json FROM resource_bookings WHERE ref='RB-Test'")).one()==(None,"{}")
            assert conn.execute(text("SELECT person_evidence_json,event_price_evidence_json FROM resource_bookings WHERE ref='RB-Test'")).one()==("{}","{}")
            assert conn.execute(text("SELECT billing,monthly_due_days,monthly_due_reference FROM resource_clubs WHERE email='altverein@example.org'")).one()==("monthly",None,"")
    finally:
        engine.dispose()
