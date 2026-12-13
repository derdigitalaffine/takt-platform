"""Authenticated native settings, intentionally independent from the booking quote."""
from datetime import timedelta

from sqlalchemy import func, select

from app.db import LawText, Payment, Resource, ResourceBooking, SessionLocal, utcnow
from app.resource_price_rules import ResourceBundlePriceRule
from app.resource_room_bundles import ResourceRoomBundle
from conftest import client, csrf_of, settings
from test_resource_price_rules import matrix, session


def test_bundle_settings_store_existing_scope_and_never_change_quote(matrix):
    admin, _, data = session(matrix)
    rid, slug, law_id, rooms, tariffs, foreign_room, foreign_tariff = matrix
    url = f"/resources/{rid}/raumbuendelpreise"
    assert url in admin.get(f"/resources/{rid}/edit").text
    page = admin.get(url)
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert "Fremder Raum" not in page.text and "Fremder Tarif" not in page.text
    data = {k: v for k, v in data.items() if k != "room_key"}
    data.update(rooms=list(map(str, rooms)), csrf=csrf_of(page.text))
    visitor = client()
    when = (utcnow() + timedelta(days=3)).date().isoformat()
    public_data = {"date_from": when, "date_to": when, "mode": "day", "tariff": str(tariffs[0]),
                   "csrf": csrf_of(visitor.get(f"/r/{slug}").text)}
    before = visitor.post(f"/r/{slug}/quote", data=public_data).json()
    assert before["total_cents"] == 13000
    assert visitor.get(url).status_code == 303
    assert admin.post(url, data=data | {"csrf": ""}).status_code == 400
    for changes in ({"source": f"{law_id}:p2"}, {"tariff_id": str(foreign_tariff)},
                    {"rooms": [str(rooms[0]), str(foreign_room)]},
                    {"rooms": [str(rooms[0]), str(rooms[0])]},
                    {"rooms": [str(rooms[0])]}, {"usage": ["Kurs", "Montage"]},
                    {"state": "fixed", "amount": "0"}):
        rejected = admin.post(url, data=data | changes)
        assert rejected.status_code == 422
        assert 'role="alert"' in rejected.text
        assert "Fremder Raum" not in rejected.text
        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(ResourceRoomBundle)
                             .where(ResourceRoomBundle.resource_id == rid)) == 0
    assert admin.post(url, data=data).status_code == 303
    assert admin.post(url, data=data | {"rooms": list(reversed(data["rooms"]))}).status_code == 422
    assert admin.post(url, data=data | {"tariff_id": str(tariffs[1]), "state": "free", "amount": ""}).status_code == 303
    assert admin.post(url, data=data | {"usage": "Aufbau", "state": "manual", "amount": ""}).status_code == 303
    saved = admin.get(url)
    assert all(value in saved.text for value in ("Werkraum", "Seminarraum", "111,20", "0,00",
                                                  "Manuell prüfen", "Anlage A, Zeile 1"))
    with SessionLocal() as db:
        rules = db.scalars(select(ResourceBundlePriceRule).where(ResourceBundlePriceRule.resource_id == rid)).all()
        assert len({r.bundle_id for r in rules}) == 1
        assert {r.state: r.amount_cents for r in rules} == {"fixed": 11120, "free": 0, "manual": None}
        assert db.get(Resource, rid).price_day == 13000
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == rid)) is None
        assert db.scalar(select(Payment).where(Payment.purpose.like("%Fiktives Kurszentrum%"))) is None
        ids = [r.id for r in rules]
        db.get(LawText, law_id).internal = True
        db.commit()
    stale = admin.get(url)
    assert "Rechtsquelle erneut prüfen" in stale.text and "111,20" not in stale.text
    assert "Fiktive Entgeltordnung" not in stale.text
    assert admin.post(url, data=data).status_code == 422
    settings(module_laws="0")
    assert admin.post(url, data=data).status_code == 422
    settings(module_laws="1")
    for rule_id in ids:
        removed = admin.post(url, data={"csrf": csrf_of(saved.text), "remove_rule": str(rule_id)})
        assert removed.status_code == 303
    assert "Noch keine Bündelpreise" in admin.get(url).text
    with SessionLocal() as db:
        assert db.scalar(select(ResourceRoomBundle).where(ResourceRoomBundle.resource_id == rid)) is None
    assert visitor.post(f"/r/{slug}/quote", data=public_data).json() == before


def test_bundle_settings_authorization_and_foreign_deletion(matrix):
    from app.db import ResourceShare, User
    from app.security import hash_password
    from conftest import login

    admin, _, data = session(matrix)
    rid, _, _, rooms, *_ = matrix
    url = f"/resources/{rid}/raumbuendelpreise"
    with SessionLocal() as db, db.begin():
        other_id = db.scalar(select(Resource.id).where(Resource.slug == "test-andere-matrix"))
        reader = User(email="bundle-reader@example.invalid", name="Nur Ressourcenauskunft",
                      password_hash=hash_password("lokales-buendel-testpasswort"))
        db.add(reader)
        db.flush()
        db.add(ResourceShare(resource_id=rid, user_id=reader.id, level=2))
    readonly = login("bundle-reader@example.invalid", "lokales-buendel-testpasswort")
    post_data = {k: v for k, v in data.items() if k != "room_key"}
    post_data.update(rooms=list(map(str, rooms)), csrf=csrf_of(readonly.get("/").text))
    assert readonly.get(url).status_code == 403
    assert readonly.post(url, data=post_data).status_code == 403
    assert readonly.get(f"/resources/{other_id}/raumbuendelpreise").status_code == 404
    admin_token = csrf_of(admin.get(url).text)
    assert admin.post(url, data=post_data | {"csrf": admin_token}).status_code == 303
    with SessionLocal() as db:
        rule_id = db.scalar(select(ResourceBundlePriceRule.id).where(ResourceBundlePriceRule.resource_id == rid))
    assert admin.post(f"/resources/{other_id}/raumbuendelpreise",
                      data={"csrf": admin_token, "remove_rule": str(rule_id)}).status_code == 404
    with SessionLocal() as db:
        assert db.get(ResourceBundlePriceRule, rule_id).resource_id == rid


def test_bundle_day_probe_uses_exact_rooms_without_booking_or_legacy_fallback(matrix):
    admin, legacy, data = session(matrix)
    rid, slug, law_id, rooms, tariffs, _foreign_room, foreign_tariff = matrix
    url = f"/resources/{rid}/raumbuendelpreise"
    assert admin.post(legacy, data=data | {"amount": "79"}).status_code == 303
    payload = {key: value for key, value in data.items() if key != "room_key"}
    payload |= {"rooms": list(map(str, rooms)), "csrf": csrf_of(admin.get(url).text)}
    assert admin.post(url, data=payload).status_code == 303
    assert admin.post(url, data=payload | {"tariff_id": str(tariffs[1]), "state": "free", "amount": ""}).status_code == 303
    with SessionLocal() as db:
        bundle = db.scalar(select(ResourceRoomBundle.id).where(ResourceRoomBundle.resource_id == rid))
    params = {"bundle": str(bundle), "tariff_id": str(tariffs[0]), "usage": "Kurs", "am": "2035-02-01"}

    def displayed(changes=None):
        response = admin.get(url, params=params | (changes or {}))
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        return response.text.split('id="bundle-probe-outcome"', 1)[1].split("</section>", 1)[0]

    assert "Geprüfte Grundmiete" in displayed() and "111,20" in displayed()
    assert "0,00" in displayed({"tariff_id": str(tariffs[1])})
    no_match = displayed({"am": "2040-01-01"})
    assert "Keine passende Regel erfasst" in no_match and "79,00" not in no_match
    assert not any(value in displayed({"bundle": str(bundle + 100)}) for value in ("79,00", "111,20"))
    assert "Tarifgruppe dieser Ressource" in displayed({"tariff_id": str(foreign_tariff)})
    assert "Bitte genau" in displayed({"tariff_id": [str(tariffs[0]), str(tariffs[1])]})
    assert client().get(url, params=params).status_code == 303

    with SessionLocal() as db, db.begin():
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == rid)) is None
        assert db.scalar(select(Payment).where(Payment.purpose.like("%Fiktives Kurszentrum%"))) is None
        db.get(LawText, law_id).internal = True
    stale = displayed()
    assert "Rechtsquelle erneut prüfen" in stale
    assert "111,20" not in stale and "Anlage A, Zeile 1" not in stale
    visitor = client()
    when = (utcnow() + timedelta(days=3)).date().isoformat()
    public_data = {"date_from": when, "date_to": when, "mode": "day", "tariff": str(tariffs[0]),
                   "csrf": csrf_of(visitor.get(f"/r/{slug}").text)}
    assert visitor.post(f"/r/{slug}/quote", data=public_data).json()["total_cents"] == 13000
