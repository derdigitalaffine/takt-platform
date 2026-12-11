"""Verwaltungsinterne Richtpreise, unabhängig vom bestehenden Buchungscheckout."""

import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import laws
from app.db import LawText, Payment, Resource, ResourceBooking, ResourceTariff, ResourceUnit, SessionLocal, utcnow
from app.resource_price_rules import ResourcePriceRule
from conftest import client, csrf_of, login, settings

ADMIN = ("admin@example.org", "admin-passwort-123")


@pytest.fixture
def matrix():
    settings(module_resources="1", module_laws="1")
    with SessionLocal() as db:
        law = LawText(title="Fiktive Entgeltordnung", slug="test-gebuehren-matrix",
                      published=True, body_md="# Quelle\n\n### § 1 Entgelt\n\nFiktiver Nachweis.",
                      valid_from="2030-01-01", valid_until="2040-01-01")
        db.add(law)
        db.flush()
        laws.store(db, law)
        res = Resource(name="Fiktives Kurszentrum", slug="test-kurszentrum-matrix", owner_id=1,
                       price_day=13_000, mode="instant", min_notice_hours=0,
                       legal_json=json.dumps([{"law_id": law.id, "anchor": "p1"}]))
        res.parts = [ResourceUnit(name="Werkraum", price_day=12_000), ResourceUnit(name="Seminarraum", price_day=8_000)]
        res.tariffs = [ResourceTariff(name="Standard"), ResourceTariff(name="Gruppe", percent=75)]
        other = Resource(name="Anderes Testhaus", slug="test-andere-matrix", owner_id=1,
                         parts=[ResourceUnit(name="Fremder Raum")], tariffs=[ResourceTariff(name="Fremder Tarif")])
        db.add_all([res, other])
        db.commit()
        snapshot = (res.id, res.slug, law.id, [part.id for part in res.parts], [tariff.id for tariff in res.tariffs],
                    other.parts[0].id, other.tariffs[0].id)
    yield snapshot
    with SessionLocal() as db:
        for obj in [db.get(Resource, snapshot[0]),
                    db.scalar(select(Resource).where(Resource.slug == "test-andere-matrix")),
                    db.get(LawText, snapshot[2])]:
            db.delete(obj)
        db.commit()


def session(matrix):
    rid, slug, law_id, _parts, tariffs, *_ = matrix
    c = login(*ADMIN)
    url = f"/resources/{rid}/preisregeln"
    page = c.get(f"/resources/{rid}/edit")
    assert url in page.text
    page = c.get(url)
    assert page.status_code == 200 and "Nur zur internen Auskunft" in page.text
    data = {"csrf": csrf_of(page.text), "tariff_id": str(tariffs[0]), "room_key": "all", "usage": "Kurs",
            "source": f"{law_id}:p1", "source_locator": "Anlage A, Zeile 1", "amount": "111,20",
            "state": "fixed", "valid_from": "2030-01-01", "valid_until": "2040-01-01"}
    return c, url, data


def post(c, url, data, **extra):
    return c.post(url, data=data | extra)


def result(c, url, data, **extra):
    return c.get(url, params={key: data[key] for key in ("tariff_id", "room_key", "usage")}
                 | {"am": "2035-01-01"} | extra).text.split('role="status"')[-1].split("</section>")[0]


def test_exact_fixed_advice_and_no_change_to_checkout(matrix):
    c, url, data = session(matrix)
    rid, slug, _law_id, parts, tariffs, *_ = matrix
    booking_date = (utcnow() + timedelta(days=5)).date().isoformat()
    public = client()
    public_page = public.get(f"/r/{slug}")
    query = {"csrf": csrf_of(public_page.text), "date_from": booking_date, "date_to": booking_date,
             "mode": "day", "tariff": str(tariffs[0])}
    before = public.post(f"/r/{slug}/quote", data=query).json()
    assert before["total_cents"] == 13000
    for changes in ({}, {"room_key": str(parts[0]), "amount": "89"},
                    {"tariff_id": str(tariffs[1]), "amount": "90"},
                    {"tariff_id": str(tariffs[1]), "room_key": str(parts[0]), "amount": "42"},
                    {"usage": "Aufbautag", "amount": "34"}):
        assert post(c, url, data, **changes).status_code == 303
    assert "111,20" in result(c, url, data)
    assert "89,00" in result(c, url, data, room_key=str(parts[0]))
    assert "42,00" in result(c, url, data, room_key=str(parts[0]), tariff_id=str(tariffs[1]))
    assert "34,00" in result(c, url, data, usage="aufbautag")
    assert "Keine passende Regel erfasst" in result(c, url, data, room_key=str(parts[1]))
    assert "Anlage A, Zeile 1" in result(c, url, data)
    assert '/recht/test-gebuehren-matrix/p1' in result(c, url, data)
    assert public.post(f"/r/{slug}/quote", data=query).json() == before
    assert "Preisregeln" not in public.get(f"/r/{slug}").text
    assert public.get(url).status_code == 303
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == rid)) is None
        assert db.scalar(select(Payment).where(Payment.purpose.like("%Fiktives Kurszentrum%"))) is None


def test_free_manual_missing_and_half_open_intervals(matrix):
    c, url, data = session(matrix)
    assert post(c, url, data, valid_until="2034-01-01", state="free", amount="").status_code == 303
    assert post(c, url, data, valid_from="2034-01-01", state="manual", amount="").status_code == 303
    assert "Unentgeltlich</strong>: 0,00" in result(c, url, data, am="2033-12-31")
    assert "Manuell prüfen</strong>" in result(c, url, data, am="2034-01-01")
    assert "0,00" not in result(c, url, data, am="2034-01-01")
    assert "Keine passende Regel erfasst" in result(c, url, data, am="2040-01-01")
    overlap = post(c, url, data, valid_from="2033-12-31", valid_until="2034-01-02")
    assert "überschneidet" in overlap.text
    bad = post(c, url, data, usage="Anders", valid_from="2033-02-31")
    assert "gültiges Datum" in bad.text
    assert "Nullbetrag" in post(c, url, data, usage="Anders", amount="0").text
    assert "nur bei Festbetrag" in post(c, url, data, usage="Anders", state="manual").text


def test_resources_and_source_scope_with_safe_edit_and_removal(matrix):
    c, url, data = session(matrix)
    rid, _, law_id, _, _, foreign_part, foreign_tariff = matrix
    for changes, text in (({"tariff_id": str(foreign_tariff)}, "Tarifgruppe dieser Ressource"),
                          ({"room_key": str(foreign_part)}, "genau eine Raumoption"),
                          ({"source": f"{law_id}:p2"}, "verknüpfte Rechtsgrundlage"),
                          ({"valid_from": "2029-01-01"}, "vor der Geltung"),
                          ({"valid_until": ""}, "nicht über die Geltung")):
        assert text in post(c, url, data, **changes).text
    assert post(c, url, data, csrf="", amount="19").status_code == 400
    assert post(c, url, data).status_code == 303
    with SessionLocal() as db:
        rule = db.scalar(select(ResourcePriceRule).where(ResourcePriceRule.resource_id == rid))
        rule_id = str(rule.id)
        law = db.get(LawText, law_id)
        law.body_md += "\n\nVeränderte Grundlage."
        laws.store(db, law)
        db.commit()
    assert "Rechtsquelle erneut prüfen" in result(c, url, data)
    assert "111,20" not in result(c, url, data)
    assert c.get(url, params={"regel": rule_id}).status_code == 200
    assert post(c, url, data, rule_id=rule_id, amount="12,34").status_code == 303
    assert "12,34" in result(c, url, data)
    assert post(c, url, data, rule_id="99999").status_code == 404
    assert post(c, url, data, rule_id=rule_id, action="delete").status_code == 303
    assert "Keine passende Regel erfasst" in result(c, url, data)
