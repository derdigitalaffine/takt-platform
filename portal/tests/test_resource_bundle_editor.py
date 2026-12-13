"""Resource-editor safeguards for tariffs referenced by exact room-bundle prices."""

import json

from app.db import Resource, SessionLocal
from conftest import csrf_of
from test_resource_price_rules import matrix, session


def test_resource_editor_explains_bundle_tariff_reference_before_save(matrix):
    from app.resource_price_rules import ResourceBundlePriceRule, preview_bundle_rule, store_bundle_rule
    from app.resource_room_bundles import create_bundle

    c, _, data = session(matrix)
    rid, _, _, parts, tariffs, *_ = matrix
    with SessionLocal() as db, db.begin():
        res = db.get(Resource, rid)
        bundle = create_bundle(db, rid, parts)
        bundle_id = bundle.id
        bundle_data = {key: value for key, value in data.items() if key != "room_key"}
        rule = store_bundle_rule(db, res, bundle_id, bundle_data)
        rule_id = rule.id

    url = f"/resources/{rid}/edit"
    page = c.get(url)
    assert '"bundle_price_rule_linked": true' in page.text
    assert '"bundle_price_rule_linked": false' in page.text
    base = {"csrf": csrf_of(page.text), "name": "Aktualisierter Name",
            "units_json": json.dumps([{"id": parts[0], "name": "Werkraum"},
                                      {"id": parts[1], "name": "Seminarraum"}])}

    blocked = c.post(url, data=base | {"tariffs_json": json.dumps([{"id": tariffs[1], "name": "Gruppe"}])})
    assert blocked.status_code == 303
    follow = c.get(blocked.headers["location"])
    assert "Bündelpreisregeln verweisen noch auf Standard" in follow.text
    with SessionLocal() as db:
        assert db.get(Resource, rid).name == "Fiktives Kurszentrum"
        assert db.get(ResourceBundlePriceRule, rule_id).tariff_id == tariffs[0]

    allowed = c.post(url, data=base | {"tariffs_json": json.dumps([{"id": tariffs[0], "name": "Neu benannt"}])})
    assert allowed.status_code == 303
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        assert res.name == "Aktualisierter Name"
        assert [(row.id, row.name) for row in res.tariffs] == [(tariffs[0], "Neu benannt")]
        assert preview_bundle_rule(db, res, bundle_id, bundle_data | {"am": "2035-02-01"})["amount_cents"] == 11120
        assert db.get(ResourceBundlePriceRule, rule_id).tariff_id == tariffs[0]
