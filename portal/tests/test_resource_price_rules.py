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


def test_existing_resource_editor_keeps_price_rule_identity_and_blocks_individual_removal(matrix):
    c, url, data = session(matrix)
    rid, _, _, parts, tariffs, *_ = matrix
    rule_room = str(parts[0])
    assert post(c, url, data, room_key=rule_room).status_code == 303
    edit_url = f"/resources/{rid}/edit"
    page = c.get(edit_url)
    units = [{"id": parts[0], "name": "Aktualisierter Werkraum", "price_day": "314"},
             {"id": parts[1], "name": "Seminarraum"}]
    groups = [{"id": tariffs[0], "name": "Aktualisierter Tarif", "percent": 125},
              {"id": tariffs[1], "name": "Gruppe", "percent": 75}]
    submit = {"csrf": csrf_of(page.text), "name": "Neu benannt", "active": "1", "public": "1",
              "units_json": json.dumps(units), "tariffs_json": json.dumps(groups)}
    assert '"price_rule_linked": true' in page.text
    assert c.post(edit_url, data=submit).status_code == 303
    with SessionLocal() as db:
        assert db.get(ResourceUnit, parts[0]).name == "Aktualisierter Werkraum"
        assert db.get(ResourceUnit, parts[0]).price_day == 31400
        assert db.get(ResourceTariff, tariffs[0]).name == "Aktualisierter Tarif"
        assert db.get(ResourceTariff, tariffs[0]).percent == 125
    for changes, kept in (({"units_json": json.dumps(units[1:])}, "Aktualisierter Werkraum"),
                          ({"tariffs_json": json.dumps(groups[1:])}, "Aktualisierter Tarif")):
        blocked = c.post(edit_url, data=submit | {"name": "Nicht speichern"} | changes, follow_redirects=True)
        assert f"Preisregeln verweisen noch auf {kept}" in blocked.text
        assert "Nicht speichern" not in blocked.text
    assert "111,20" in result(c, url, data, room_key=rule_room)
    # Der Datenbank-Schutz greift auch außerhalb des Editors.
    from sqlalchemy.exc import IntegrityError
    with SessionLocal() as db:
        for cls, key in ((ResourceUnit, parts[0]), (ResourceTariff, tariffs[0])):
            db.delete(db.get(cls, key))
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()


def test_preview_fails_closed_for_ambiguous_intervals(matrix):
    c, url, data = session(matrix)
    rid, *_ = matrix
    assert post(c, url, data).status_code == 303
    with SessionLocal() as db:
        old = db.scalar(select(ResourcePriceRule).where(ResourcePriceRule.resource_id == rid))
        from sqlalchemy import inspect
        values = {a.key: getattr(old, a.key) for a in inspect(ResourcePriceRule).column_attrs if a.key != "id"}
        # Simuliert eine zwischenzeitliche, überlappende Parallelerfassung mit anderem Startdatum.
        db.add(ResourcePriceRule(**(values | {"valid_from": "2032-01-01", "amount_cents": 75})))
        db.commit()
    outcome = result(c, url, data)
    assert "Mehrere passende Regeln: manuell prüfen" in outcome
    assert "111,20" not in outcome and "0,75" not in outcome


def test_multiday_advice_uses_explicit_followup_and_daily_validity(matrix):
    c, url, data = session(matrix)
    assert post(c, url, data, amount="40,80", valid_until="2034-01-01").status_code == 303
    assert post(c, url, data, usage="Folgekurs", amount="17,40",
                valid_from="2034-01-01", valid_until="2034-01-02").status_code == 303
    assert post(c, url, data, usage="Folgekurs", amount="",
                valid_from="2034-01-02", state="free").status_code == 303
    html = result(c, url, data, am="2033-12-31", bis="2034-01-02", folge_nutzung="Folgekurs")
    assert "Summe der geprüften Tagessätze</strong>: 58,20" in html
    assert 'datetime="2033-12-31"' in html
    assert 'datetime="2034-01-01"' in html
    assert 'datetime="2034-01-02"' in html
    assert "Unentgeltlich" in html and "0,00" in html
    assert html.count("/recht/test-gebuehren-matrix/p1") == 3
    assert "40,80" in result(c, url, data, am="2033-12-31")


def test_multiday_advice_does_not_total_absent_manual_or_stale_days(matrix):
    c, url, data = session(matrix)
    assert post(c, url, data, valid_until="2034-01-01").status_code == 303
    assert post(c, url, data, usage="Folgekurs", state="manual", amount="",
                valid_from="2034-01-02").status_code == 303
    params = {"am": "2033-12-31", "bis": "2034-01-02", "folge_nutzung": "Folgekurs"}
    html = result(c, url, data, **params)
    assert "Keine Summe: Mindestens ein Tag ist offen" in html
    assert "Keine passende Regel erfasst" in html and "Manuell prüfen" in html
    assert "0,00" not in html and "Summe der geprüften Tagessätze" not in html
    with SessionLocal() as db:
        law = db.get(LawText, matrix[2])
        law.title = "Fiktive geänderte Rechtsquelle"
        db.commit()
    assert "Rechtsquelle erneut prüfen" in result(c, url, data, **params)


@pytest.mark.parametrize(("am", "bis", "follow", "expected"), [
    ("2034-01-02", "2034-01-01", "Kurs", "1 bis 31 Kalendertage"),
    ("2034-01-01", "2034-02-01", "Kurs", "1 bis 31 Kalendertage"),
    ("2034-01-01", "2034-01-02", "", "Nutzungsart für die Folgetage ausdrücklich"),
    ("2034-01-01", "", "Kurs", "braucht einen mehrtägigen Zeitraum"),
    ("2034-01-01", "2034-02-30", "Kurs", "gültiges Datum"),
])
def test_multiday_advice_requires_explicit_bounded_calendar_range(matrix, am, bis, follow, expected):
    c, url, data = session(matrix)
    page = c.get(url, params={key: data[key] for key in ("tariff_id", "room_key", "usage")}
                 | {"am": am, "bis": bis, "folge_nutzung": follow})
    assert page.status_code == 200 and expected in page.text
    assert "Summe der geprüften Tagessätze" not in page.text


def test_long_rechenprobe_fingerprints_each_source_once_but_rechecks_next_request(matrix, monkeypatch):
    from app import resource_price_rules

    c, url, data = session(matrix)
    assert post(c, url, data, amount="10").status_code == 303
    assert post(c, url, data, usage="Folgekurs", amount="2").status_code == 303
    original = resource_price_rules.fingerprint
    calls = []

    def spy(law):
        calls.append(law.id)
        return original(law)

    monkeypatch.setattr(resource_price_rules, "fingerprint", spy)
    params = {"am": "2035-01-01", "bis": "2035-01-31", "folge_nutzung": "Folgekurs"}
    html = result(c, url, data, **params)
    assert "Summe der geprüften Tagessätze</strong>: 70,00" in html
    assert html.count("/recht/test-gebuehren-matrix/p1") == 31
    assert calls == [matrix[2]]
    with SessionLocal() as db:
        db.get(LawText, matrix[2]).title = "Fiktiver Nachtrag"
        db.commit()
    after = result(c, url, data, **params)
    assert "Keine Summe: Mindestens ein Tag ist offen" in after
    assert "Rechtsquelle erneut prüfen" in after and "70,00" not in after
    assert calls == [matrix[2], matrix[2]]


def test_internal_booking_base_preview_is_opt_in_and_does_not_change_quotes(matrix):
    c, url, data = session(matrix)
    rid, slug, _, parts, tariffs, outside_room, outside_tariff = matrix
    assert post(c, url, data).status_code == 303
    assert post(c, url, data, room_key=str(parts[0]), amount="42").status_code == 303
    assert "Buchungsgrundpreis · interne Probe" not in result(c, url, data)

    opts = {"probe_mode": "booking_base"}
    whole = result(c, url, data, **opts)
    assert "Buchungsgrundpreis · interne Probe, keine Buchung" in whole and "111,20" in whole
    assert "42,00" in result(c, url, data, room_key=str(parts[0]), **opts)
    assert "Keine passende Regel erfasst" in result(c, url, data, tariff_id=str(tariffs[1]), **opts)
    for changes, text in (
        ({"tariff_id": ""}, "Tarifgruppe dieser Ressource"),
        ({"tariff_id": str(outside_tariff)}, "Tarifgruppe dieser Ressource"),
        ({"room_key": str(outside_room)}, "Teilraum dieser Ressource"),
        ({"bis": "2035-01-02"}, "genau einen ganzen Nutzungstag"),
        ({"folge_nutzung": "Kurs"}, "Für mehrere Nutzungstage"),
    ):
        assert text in result(c, url, data, **opts, **changes)

    pairs = [("tariff_id", str(tariffs[0])), ("usage", "Kurs"), ("am", "2035-01-01"),
             ("probe_mode", "booking_base"), ("room_key", str(parts[0])), ("room_key", str(parts[1]))]
    response = c.get(url, params=pairs)
    assert "genau eine Raumoption" in response.text
    assert "Buchungsgrundpreis · interne Probe" not in response.text
    assert client().get(url, params=pairs).status_code == 303
    public = client()
    today = (utcnow() + timedelta(days=5)).date().isoformat()
    query = {"csrf": csrf_of(public.get(f"/r/{slug}").text), "date_from": today,
             "date_to": today, "mode": "day", "tariff": str(tariffs[0])}
    assert public.post(f"/r/{slug}/quote", data=query).json()["total_cents"] == 13000
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == rid)) is None
        assert db.scalar(select(Payment).where(Payment.purpose.like("%Fiktives Kurszentrum%"))) is None


def test_booking_base_identity_changes_without_legacy_fallback(matrix):
    from app import resource_price_rules as rules

    c, url, data = session(matrix)
    rid, _, law_id, parts, tariffs, *_ = matrix
    assert post(c, url, data).status_code == 303
    assert post(c, url, data, room_key=str(parts[0]), state="free", amount="").status_code == 303
    assert post(c, url, data, room_key=str(parts[1]), state="manual", amount="").status_code == 303

    with SessionLocal() as db:
        resource = db.get(Resource, rid)
        stored = rules.list_rules(db, resource)
        sources = rules.source_choices(db, resource)
        query = {"mode": "day", "date_from": "2035-01-01", "room_scope": "whole",
                 "units": (), "tariff": str(tariffs[0]), "usage": "kURs"}

        def probe(**changes):
            return rules.booking_base_preview(resource, query | changes, stored, sources)

        current = probe()
        assert current["amount_cents"] == 11120 and len(current["rule_revision"]) == 64
        assert probe(usage="  Kurs  ")["rule_revision"] == current["rule_revision"]
        zero = probe(room_scope="unit", units=[parts[0]])
        assert zero["amount_cents"] == 0 and zero["state"] == "free"
        manual = probe(room_scope="unit", units=[parts[1]])
        assert manual["amount_cents"] is None and "rule_revision" not in manual
        for changes in ({"units": parts}, {"room_scope": "unit", "units": parts},
                        {"room_scope": ""}, {"room_scope": "unit", "units": ["all"]},
                        {"mode": "hour"}, {"tariff": ""}):
            with pytest.raises(ValueError):
                probe(**changes)
        assert rules.booking_base_preview(resource, query, stored + stored, sources)["amount_cents"] is None
        rule = next(row for row in stored if row.room_unit_id is None)
        rule.amount_cents = 0  # inconsistent stored fixed amount must not read as a valid free price
        assert probe()["amount_cents"] is None
        rule.state = "invalid"
        assert probe()["amount_cents"] is None
        rule.state = "fixed"
        rule.amount_cents = 8888
        changed = probe()
        assert changed["rule_id"] == current["rule_id"] and changed["rule_revision"] != current["rule_revision"]
        db.get(LawText, law_id).body_md += "\n\nKorrigierte Fassung."
        stale = probe()
        assert stale["amount_cents"] is None and "rule_revision" not in stale


@pytest.mark.parametrize("state,amount", [
    ("fixed", None), ("fixed", 0), ("fixed", -1), ("fixed", 1_000_000_000),
    ("free", None), ("free", 1), ("manual", 123), ("invalid", 123),
])
def test_invalid_persisted_price_never_yields_single_or_period_amount(matrix, state, amount):
    """Existing SQLite rows can predate validation; advice and quote share the check."""
    from app import resource_price_rules as rules

    c, url, data = session(matrix)
    assert post(c, url, data).status_code == 303
    rid, _, _, _, tariffs, *_ = matrix
    with SessionLocal() as db:
        resource = db.get(Resource, rid)
        row = rules.list_rules(db, resource)[0]
        row.state, row.amount_cents = state, amount
        db.commit()
        stored = rules.list_rules(db, resource)
        sources = rules.source_choices(db, resource)
        choice = {"tariff_id": str(tariffs[0]), "room_key": "all", "usage": "Kurs", "am": "2035-01-01"}
        single = rules.preview(resource, choice, stored, sources)
        assert single["state"] == "manual" and single["amount_cents"] is None
        period = rules.preview_days(resource, choice | {"bis": "2035-01-02", "folge_nutzung": "Kurs"},
                                    stored, sources)
        assert period["state"] == "manual" and period["amount_cents"] is None
        assert all(item["amount_cents"] is None for item in period["rows"])
        exact = rules.booking_base_preview(resource, {"mode": "day", "date_from": "2035-01-01",
                                "room_scope": "whole", "units": [], "tariff": str(tariffs[0]), "usage": "Kurs"},
                                stored, sources)
        assert exact["amount_cents"] is None and "rule_revision" not in exact


def test_native_base_comparison_shows_discrepancy_without_quoting_extras(matrix):
    from app.db import ResourceExtra

    c, url, data = session(matrix)
    rid, slug, _, parts, tariffs, *_ = matrix
    assert post(c, url, data, room_key=str(parts[0]), amount="111,20").status_code == 303
    assert post(c, url, data, room_key=str(parts[0]), tariff_id=str(tariffs[1]), amount="90").status_code == 303
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        res.deposit_cents = 5555
        res.extras.append(ResourceExtra(name="Synthetische Reinigung", price_cents=2222, per="once", mandatory=True))
        db.commit()
    params = {"room_key": str(parts[0]), "am": "2035-01-02", "probe_mode": "booking_base",
              "tariff_id": str(tariffs[0]), "usage": "Kurs"}
    response = c.get(url, params=params)
    assert response.status_code == 200 and 'id="native-price-comparison"' in response.text
    assert "111,20" in response.text
    assert "120,00" in response.text and "weichen voneinander ab" in response.text
    assert "55,55" not in response.text and "22,22" not in response.text
    assert 'id="rule-applied-rent"' in response.text
    assert "Nur interne Vorbereitung, nicht für Buchungen aktiviert." in response.text
    matching = c.get(url, params=params | {"tariff_id": str(tariffs[1])})
    assert "Der Betrag stimmt für diese Auswahl überein." in matching.text
    missing = c.get(url, params=params | {"room_key": str(parts[1])})
    assert "Keine passende Regel erfasst" in missing.text and 'id="native-price-comparison"' not in missing.text
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        res.parts[0].price_day = 0
        db.commit()
    zero = c.get(url, params=params)
    assert "Daraus folgt keine Freigabe zur unentgeltlichen Buchung." in zero.text
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        del res.parts[1]
        db.commit()
    collapsed = c.get(url, params=params)
    assert "behandelt den einzigen Teilraum als Gesamtbuchung" in collapsed.text
    assert 'id="rule-applied-rent"' in collapsed.text  # exact scope no longer collapses in the staged calculation

    from app import resource_price_rules as rules, resources
    with SessionLocal() as db:
        resource = db.get(Resource, rid)
        checked = rules.list_rules(db, resource)
        sources = rules.source_choices(db, resource)
        selection = {"mode": "day", "date_from": "2035-01-02", "date_to": "2035-01-02",
                     "room_scope": "unit", "units": [str(parts[0])], "tariff": str(tariffs[0]), "usage": "Kurs"}
        prepared = rules.quote_reviewed_day(db, resource, selection, checked, sources)
        assert prepared["ok"] and prepared["unit_ids"] == {parts[0]}
        assert prepared["total"] == 11120 + 5555 + 2222 and len(prepared["rule_revision"]) == 64
        assert rules.quote_reviewed_day(db, resource, selection, checked + checked, sources) is None
        rejected = resources.quote(db, resource, selection, staff=False, exact_day_rent=(str(parts[0]), tariffs[0], 11120))
        assert not rejected["ok"] and not rejected["lines"]
        legacy = resources.quote(db, resource, selection | {"exact_day_rent": "11120"}, staff=True)
        assert legacy["unit_ids"] is None and legacy["total"] == 13000 + 5555 + 2222
        db.get(LawText, checked[0].law_id).body_md += "\n\nGeänderte Quelle."
        assert rules.quote_reviewed_day(db, resource, selection, checked, sources) is None
    assert "130,00" not in collapsed.text
    assert "Aktuell berechneter Buchungsgrundpreis" not in client().get(f"/r/{slug}").text
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == rid)) is None
        assert db.scalar(select(Payment).where(Payment.purpose.like("%Fiktives Kurszentrum%"))) is None


def test_pending_booking_rent_review_uses_saved_selection_and_never_mutates(matrix):
    from app import resources
    from app.db import ResourceShare, User
    from app.security import hash_password

    c, url, data = session(matrix)
    rid, slug, law_id, parts, tariffs, foreign_room, _ = matrix
    c.post(url, data=data | {"room_key": str(parts[0])})
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        span = resources.span(res, {"mode": "day", "date_from": "2035-01-02"})
        booking = ResourceBooking(resource_id=rid, ref="RB-RENT-CHECK", token="rent-check-placeholder",
                                  mode="day", status="requested", starts_at=span["start"], ends_at=span["end"],
                                  unit_ids=str(parts[0]), tariff_id=tariffs[0], tariff_name="Standard",
                                  total_cents=12_000, deposit_cents=2_000)
        db.add(booking)
        db.commit()
        bid = booking.id
        n_payments = len(list(db.scalars(select(Payment.id))))
    path = f"/resources/bookings/{bid}/preispruefung"
    assert path in c.get(f"/resources/bookings/{bid}").text
    with SessionLocal() as db:
        reader = User(name="Testleser", email="preispruefung-reader@example.invalid",
                      password_hash=hash_password("lokales-preis-testpasswort"))
        db.add(reader)
        db.flush()
        db.add(ResourceShare(resource_id=rid, user_id=reader.id, level=2))
        db.commit()
        reader_id = reader.id
    reader = login("preispruefung-reader@example.invalid", "lokales-preis-testpasswort")
    assert path not in reader.get(f"/resources/bookings/{bid}").text
    assert reader.get(path, params={"nutzung": "Kurs"}).status_code == 403
    page = c.get(path, params={"nutzung": "Kurs", "unit_ids": str(foreign_room),
                              "tariff": str(tariffs[1]), "amount_cents": "1"})
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert "Geprüfter Grundpreis: 111,20" in page.text
    assert "Geprüfter Grundpreis" not in c.get(path, params={"nutzung": ["Kurs", "Kurs"]}).text
    assert client().get(path, follow_redirects=False).status_code in (302, 303, 401, 403)
    with SessionLocal() as db:
        booking = db.get(ResourceBooking, bid)
        assert (booking.status, booking.total_cents, booking.deposit_cents, booking.unit_ids) == (
            "requested", 12_000, 2_000, str(parts[0]))
        assert booking.payment_id is None and booking.deposit_payment_id is None
        assert len(list(db.scalars(select(Payment.id)))) == n_payments
        res = db.get(Resource, rid)
        booking.unit_ids = ""
        db.commit()
    assert "nicht als eindeutige Nutzungsoption" in c.get(path, params={"nutzung": "Kurs"}).text
    with SessionLocal() as db:
        booking = db.get(ResourceBooking, bid)
        booking.unit_ids = str(parts[0])
        law = db.get(LawText, law_id)
        law.body_md += "\n\nFiktive Quellenänderung."
        laws.store(db, law)
        db.commit()
    assert "Geprüfter Grundpreis" not in c.get(path, params={"nutzung": "Kurs"}).text
    with SessionLocal() as db:
        db.get(ResourceBooking, bid).status = "confirmed"
        db.commit()
    assert c.get(path, params={"nutzung": "Kurs"}).status_code == 404
    with SessionLocal() as db:
        db.delete(db.get(ResourceBooking, bid))
        db.delete(db.get(User, reader_id))
        db.commit()


@pytest.fixture
def reviewed_request(matrix):
    from app import resources

    c, url, data = session(matrix)
    rid, slug, law_id, parts, tariffs, *_ = matrix
    assert post(c, url, data, room_key=str(parts[0])).status_code == 303
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        span = resources.span(res, {"mode": "day", "date_from": "2035-01-02"})
        booking = ResourceBooking(resource_id=rid, ref="RB-RENT-WRITE", token="rent-write-placeholder",
                                  mode="day", status="requested", starts_at=span["start"], ends_at=span["end"],
                                  unit_ids=str(parts[0]), tariff_id=tariffs[0], tariff_name="Standard",
                                  lines_json='[{"kind":"rent","cents":12000,"qty":1}]',
                                  cancel_json='[{"kind":"rent","cents":12000,"qty":1}]',
                                  total_cents=12_000, deposit_cents=2_000)
        db.add(booking)
        db.commit()
        bid = booking.id
    path = f"/resources/bookings/{bid}/preispruefung"
    yield c, path, bid
    with SessionLocal() as db:
        db.delete(db.get(ResourceBooking, bid))
        db.commit()


def review_form(c, path):
    import re

    page = c.get(path, params={"nutzung": "Kurs"})
    revision = re.search(r'name="revision" value="([a-f0-9]{64})"', page.text)
    assert page.status_code == 200 and revision
    return {"csrf": csrf_of(page.text), "nutzung": "Kurs", "revision": revision[1]}


def test_save_checked_rent_reports_evidence_without_changing_request(reviewed_request):
    from app.resource_price_rules import ResourceBookingRentReview

    c, path, bid = reviewed_request
    form = review_form(c, path)
    with SessionLocal() as db:
        original = db.get(ResourceBooking, bid)
        booking_before = {key: value for key, value in vars(original).items() if not key.startswith("_")}
        payments_before = list(db.scalars(select(Payment.id)))
        assert db.scalar(select(ResourceBookingRentReview).where(ResourceBookingRentReview.booking_id == bid)) is None
    tampered = c.post(path, data=form | {"amount_cents": "1"})
    assert tampered.status_code == 422
    assert c.post(path, data={k: v for k, v in form.items() if k != "csrf"}).status_code == 400
    assert c.post(path, data=form).status_code == 303
    assert c.post(path, data=form).status_code == 303
    page = c.get(path)
    assert page.headers["cache-control"] == "no-store"
    assert page.headers["referrer-policy"] == "no-referrer"
    assert all(value in page.text for value in ("Zuletzt gespeicherter Prüfstand", "111,20", "02.01.2035",
                                                "Anlage A, Zeile 1", "kein aktueller Buchungspreis"))
    assert "Prüfstand speichern" not in c.get(path, params={"nutzung": "Kurs"}).text
    with SessionLocal() as db:
        [row] = list(db.scalars(select(ResourceBookingRentReview).where(ResourceBookingRentReview.booking_id == bid)))
        assert (row.actor_id, row.amount_cents, row.currency, row.revision, row.usage) == (
            1, 11120, "EUR", form["revision"], "Kurs")
        rule = db.get(ResourcePriceRule, row.rule_id)
        assert len(row.rule_revision) == 64
        assert (row.law_id, row.source_anchor, row.source_digest, row.source_locator) == (
            rule.law_id, rule.source_anchor, rule.source_digest, rule.source_locator)
        assert {k: v for k, v in vars(db.get(ResourceBooking, bid)).items() if not k.startswith("_")} == booking_before
        assert list(db.scalars(select(Payment.id))) == payments_before


def test_save_stale_review_refuses_changed_rule_source_and_request(matrix, reviewed_request):
    from app.resource_price_rules import ResourceBookingRentReview

    c, path, bid = reviewed_request
    rid, _slug, law_id, parts, tariffs, *_ = matrix
    form = review_form(c, path)
    with SessionLocal() as db:
        row = db.scalar(select(ResourcePriceRule).where(ResourcePriceRule.resource_id == rid))
        row.amount_cents += 900
        db.commit()
    stale = c.post(path, data=form)
    assert stale.status_code == 409 and "Bitte den Grundpreis erneut prüfen" in stale.text
    assert 'value="Kurs"' in stale.text and "Prüfstand speichern" not in stale.text
    new_form = review_form(c, path)
    with SessionLocal() as db:
        db.get(ResourceBooking, bid).unit_ids = str(parts[1])
        db.commit()
    assert c.post(path, data=new_form).status_code == 409
    with SessionLocal() as db:
        db.get(ResourceBooking, bid).unit_ids = str(parts[0])
        db.get(LawText, law_id).title += " geändert"
        db.commit()
    assert c.post(path, data=new_form).status_code == 409
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBookingRentReview).where(ResourceBookingRentReview.booking_id == bid)) is None
        db.get(ResourceBooking, bid).status = "confirmed"
        db.commit()
    assert c.post(path, data=new_form).status_code == 404


def test_price_review_save_requires_current_resource_right(matrix, reviewed_request):
    from app.db import ResourceShare, User
    from app.resource_price_rules import ResourceBookingRentReview
    from app.security import hash_password

    _c, path, bid = reviewed_request
    with SessionLocal() as db:
        staff = User(name="Test-Sachbearbeitung", email="preispruefung-staff@example.invalid",
                     password_hash=hash_password("lokales-preis-testpasswort"))
        db.add(staff)
        db.flush()
        share = ResourceShare(resource_id=matrix[0], user_id=staff.id, level=3)
        db.add(share)
        db.commit()
        uid, share_id = staff.id, share.id
    try:
        staff_client = login("preispruefung-staff@example.invalid", "lokales-preis-testpasswort")
        form = review_form(staff_client, path)
        with SessionLocal() as db:
            db.get(ResourceShare, share_id).level = 2
            db.commit()
        assert staff_client.get(path).status_code == 403
        assert staff_client.post(path, data=form).status_code == 403
        with SessionLocal() as db:
            assert db.scalar(select(ResourceBookingRentReview).where(ResourceBookingRentReview.booking_id == bid)) is None
    finally:
        with SessionLocal() as db:
            db.delete(db.get(User, uid))
            db.commit()


@pytest.mark.parametrize("old_lines,total,deposit", [
    ('invalid json', 12000, 2000),
    ('{}', 12000, 2000),
    ('[{"kind":"rent","cents":12000,"qty":1}]', 12000, 2000),
    ('[{"kind":"rent","cents":10000,"qty":1},{"kind":"deposit","cents":2000}]', 12001, 2000),
    ('[{"kind":"rent","cents":10000,"qty":true},{"kind":"deposit","cents":2000}]', 12000, 2000),
    ('[{"kind":"rent","cents":10000,"qty":1},{"kind":"credit","cents":2000}]', 12000, 0),
    ('[{"kind":"rent","cents":10000,"qty":1},{"kind":"rent","cents":2000,"qty":1}]', 12000, 0),
])
def test_review_does_not_offer_a_total_for_inconsistent_stored_price(reviewed_request, old_lines, total, deposit):
    c, path, bid = reviewed_request
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        b.lines_json, b.total_cents, b.deposit_cents = old_lines, total, deposit
        db.commit()
    page = c.get(path, params={"nutzung": "Kurs"})
    assert page.status_code == 200 and "Geprüfter Grundpreis: 111,20" in page.text
    assert "Kein Vergleich" in page.text
    assert "Rechenbeispiel mit geprüfter Grundmiete" not in page.text


def test_review_proposal_replaces_only_rent_in_existing_price(reviewed_request):
    c, path, bid = reviewed_request
    before = [{"kind": "rent", "cents": 10000, "qty": 1},
              {"kind": "extra", "cents": 1500, "qty": 1},
              {"kind": "deposit", "cents": 2000, "qty": 1}]
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        b.lines_json, b.total_cents, b.deposit_cents = json.dumps(before), 13500, 2000
        # Current configuration no longer matches the original booking's deposit.
        b.resource.deposit_cents = 8000
        db.commit()
        old_cancel = b.cancel_json
    page = c.get(path, params={"nutzung": "Kurs"})
    assert page.status_code == 200
    assert "Kein Vergleich" not in page.text
    assert "Gespeicherte Grundmiete</dt><dd>100,00" in page.text
    assert "Unveränderte Zusatzpositionen</dt><dd>15,00" in page.text
    assert "Unveränderte Kaution</dt><dd>20,00" in page.text
    assert "einschließlich Kaution</dt><dd>146,20" in page.text
    assert "80,00" not in page.text
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert (b.status, b.total_cents, b.deposit_cents, b.payment_id) == ("requested", 13500, 2000, None)
        assert json.loads(b.lines_json) == before and b.cancel_json == old_cancel


@pytest.fixture
def complete_price_snapshot(reviewed_request):
    c, path, bid = reviewed_request
    lines = [
        {"kind": "rent", "label": "Grundmiete Altangebot", "cents": 10000, "unit_cents": 10000, "qty": 1},
        {"kind": "extra", "label": "Zusatzleistung", "cents": 1500, "unit_cents": 1500, "qty": 1},
        {"kind": "deposit", "label": "Kaution", "cents": 2000, "unit_cents": 2000, "qty": 1},
    ]
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        b.lines_json, b.total_cents, b.deposit_cents = json.dumps(lines), 13500, 2000
        db.commit()
    return c, path, bid


def offer_form(c, path):
    import re
    page = c.get(path, params={"nutzung": "Kurs"})
    revision = re.search(r'name="vorschlagsstand" value="([a-f0-9]{64})"', page.text)
    assert page.status_code == 200 and revision
    return {"csrf": csrf_of(page.text), "nutzung": "Kurs", "vorschlagsstand": revision[1]}


def test_only_saved_review_can_create_internal_offer_without_public_effect(complete_price_snapshot):
    c, path, bid = complete_price_snapshot
    guest = client()
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        public = f"/r/b/{b.token}"
        before = (b.lines_json, b.extras_json, b.cancel_json, b.total_cents, b.deposit_cents, b.updated_at)
        payments_before = list(db.scalars(select(Payment.id)))
    assert 'name="vorschlagsstand"' not in c.get(path, params={"nutzung": "Kurs"}).text
    saved = review_form(c, path)
    assert c.post(path, data=saved).status_code == 303
    form = offer_form(c, path)
    target = path + "/vorschlag"
    assert c.post(target, data=form | {"total": "1"}).status_code == 422
    assert c.post(target, data={k: v for k, v in form.items() if k != "csrf"}).status_code == 400
    assert c.post(target, data=form).status_code == 303
    assert c.post(target, data=form).status_code == 303
    assert "146,20" in c.get(path).text
    assert "Interner Preisvorschlag" in c.get(path).text
    public_view = guest.get(public)
    assert "135,00" in public_view.text and "146,20" not in public_view.text
    assert "Interner Preisvorschlag" not in public_view.text and "Jetzt bezahlen" not in public_view.text
    from io import BytesIO
    from pypdf import PdfReader
    pdf = guest.get(public + "/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    pdf_text = "\n".join(p.extract_text() for p in PdfReader(BytesIO(pdf.content)).pages)
    assert "135,00" in pdf_text and "146,20" not in pdf_text
    from app.resource_price_rules import ResourceBookingRentOffer, ResourceBookingRentReview
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        assert before == (b.lines_json, b.extras_json, b.cancel_json, b.total_cents, b.deposit_cents, b.updated_at)
        assert b.status == "requested" and not b.payment_id and not b.deposit_payment_id
        assert list(db.scalars(select(Payment.id))) == payments_before
        [offer] = db.scalars(select(ResourceBookingRentOffer).join(ResourceBookingRentReview).where(
            ResourceBookingRentReview.booking_id == bid)).all()
        assert (offer.total_cents, offer.actor_id, offer.baseline_revision) == (14620, 1, form["vorschlagsstand"])
        lines = json.loads(offer.lines_json)
        assert lines[0]["cents"] == lines[0]["unit_cents"] == 11120
        assert lines[1:] == json.loads(b.lines_json)[1:]


@pytest.mark.parametrize("change", ["position", "storno", "regel", "status"])
def test_offer_form_rejects_stale_request_or_money_snapshot(complete_price_snapshot, change):
    c, path, bid = complete_price_snapshot
    assert c.post(path, data=review_form(c, path)).status_code == 303
    form = offer_form(c, path)
    with SessionLocal() as db:
        b = db.get(ResourceBooking, bid)
        if change == "position":
            b.lines_json = b.lines_json.replace("Zusatzleistung", "Neue Position")
        elif change == "storno":
            b.cancel_json = "[]"
        elif change == "regel":
            rule = db.scalar(select(ResourcePriceRule).where(ResourcePriceRule.resource_id == b.resource_id))
            rule.amount_cents += 10
        else:
            b.status = "confirmed"
        db.commit()
    assert c.post(path + "/vorschlag", data=form).status_code == (404 if change == "status" else 409)
    from app.resource_price_rules import ResourceBookingRentOffer, ResourceBookingRentReview
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBookingRentOffer).join(ResourceBookingRentReview).where(
            ResourceBookingRentReview.booking_id == bid)) is None


def test_offer_requires_current_resource_write_right(matrix, complete_price_snapshot):
    from app.db import ResourceShare, User
    from app.resource_price_rules import ResourceBookingRentOffer, ResourceBookingRentReview
    from app.security import hash_password

    admin, path, bid = complete_price_snapshot
    with SessionLocal() as db:
        staff = User(name="Test-Sachbearbeitung Preisvorschlag", email="preisvorschlag-staff@example.invalid",
                     password_hash=hash_password("lokales-preis-testpasswort"))
        db.add(staff)
        db.flush()
        share = ResourceShare(resource_id=matrix[0], user_id=staff.id, level=3)
        db.add(share)
        db.commit()
        uid, share_id = staff.id, share.id
    try:
        assert admin.post(path, data=review_form(admin, path)).status_code == 303
        staff_client = login("preisvorschlag-staff@example.invalid", "lokales-preis-testpasswort")
        form = offer_form(staff_client, path)
        with SessionLocal() as db:
            db.get(ResourceShare, share_id).level = 2
            db.commit()
        assert staff_client.get(path).status_code == 403
        assert staff_client.post(path + "/vorschlag", data=form).status_code == 403
        with SessionLocal() as db:
            assert db.scalar(select(ResourceBookingRentOffer).join(ResourceBookingRentReview).where(
                ResourceBookingRentReview.booking_id == bid)) is None
    finally:
        with SessionLocal() as db:
            db.delete(db.get(User, uid))
            db.commit()


def _native_request_setup(matrix):
    from app.db import ResourceExtra

    staff, rules, data = session(matrix)
    rid, slug, _, rooms, tariffs, *_ = matrix
    url = f"/resources/{rid}/buchungsanfrage-mit-preis"
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        res.mode = "request"
        res.deposit_cents = 1_500
        res.extras = [ResourceExtra(name="Pflichtzuschlag", price_cents=500, per="once", mandatory=True),
                      ResourceExtra(name="Nur bei Absage", price_cents=300, per="once", cancel_rule="only", cancel_days=4)]
        db.commit()
    for room, tariff, amount in (("all", tariffs[0], "112"), (str(rooms[0]), tariffs[0], "86"),
                                 ("all", tariffs[1], "60"), (str(rooms[0]), tariffs[1], "41")):
        assert post(staff, rules, data, room_key=room, tariff_id=str(tariff), amount=amount).status_code == 303
    selection = {"am": "2035-01-11", "tariff_id": str(tariffs[1]), "room_key": str(rooms[0]),
                 "usage": data["usage"], "persons": "12"}
    return staff, url, selection


def _native_confirm_form(c, url, selection):
    import re

    page = c.get(url, params=selection)
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    found = re.search(r'name="revision" value="([a-f0-9]{64})"', page.text)
    assert found, page.text[-4500:]
    return page, selection | {"revision": found[1], "csrf": csrf_of(page.text), "name": "Synthetische Anfrage"}


def test_staff_exact_matrix_creates_pending_native_price_and_does_not_run_settlement(matrix, monkeypatch):
    from app import resources
    from app.resource_price_rules import ResourceBookingRentReview

    staff, url, selection = _native_request_setup(matrix)
    rid, slug, law_id, rooms, tariffs, *_ = matrix
    for func in ("_mail", "_staff_mail", "_finalize", "new_payment", "sync_dms"):
        monkeypatch.setattr(resources, func, lambda *a, **k: pytest.fail("No side effects when storing a pending quote"))
    assert url in staff.get(f"/resources/{rid}/book").text
    for room, tariff, quote in (("all", tariffs[0], "132,00"), (str(rooms[0]), tariffs[0], "106,00"),
                                ("all", tariffs[1], "80,00"), (str(rooms[0]), tariffs[1], "61,00")):
        page, _ = _native_confirm_form(staff, url, selection | {"room_key": room, "tariff_id": str(tariff)})
        assert f"Gesamt inklusive ggf. Kaution: {quote}" in page.text
    unavailable = staff.get(url, params=selection | {"room_key": str(rooms[1])})
    assert unavailable.status_code == 422 and 'name="revision"' not in unavailable.text
    _, form = _native_confirm_form(staff, url, selection)
    assert staff.post(url, data=form | {"total": "1"}).status_code == 422
    assert staff.post(url, data=form | {"csrf": "wrong"}).status_code == 400
    saved = staff.post(url, data=form)
    assert saved.status_code == 303
    path = saved.headers["location"]
    detail = staff.get(path)
    assert "Der geprüfte Buchungspreis ist dokumentiert" in detail.text
    assert path + "/edit" not in detail.text
    assert staff.get(path + "/edit").status_code == 409
    assert staff.post(path + "/edit", data={"csrf": form["csrf"]}).status_code == 409
    assert staff.post(path + "/move", data={"csrf": form["csrf"]}).status_code == 409
    assert staff.get(path + "/kontakt").status_code == 200
    assert staff.post(url, data=form).status_code == 409
    with SessionLocal() as db:
        booking = db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id == rid)).one()
        assert booking.status == "requested" and booking.internal and booking.decided_at is None
        assert booking.email == "" and booking.payment_id is None and booking.deposit_payment_id is None
        assert booking.tariff_id == tariffs[1] and booking.unit_ids == str(rooms[0])
        assert (booking.total_cents, booking.deposit_cents) == (6100, 1500)
        assert [(x["kind"], x["cents"]) for x in json.loads(booking.lines_json)] == [
            ("rent", 4100), ("extra", 500), ("deposit", 1500)]
        assert json.loads(booking.cancel_json)[0]["cents"] == 300
        review = db.scalars(select(ResourceBookingRentReview).where(ResourceBookingRentReview.booking_id == booking.id)).one()
        assert (review.law_id, review.room_key, review.amount_cents, review.actor_id) == (law_id, str(rooms[0]), 4100, 1)
    guest = client()
    assert guest.get(url).status_code == 303
    public_page = guest.get(f"/r/{slug}")
    assert url not in public_page.text
    q = guest.post(f"/r/{slug}/quote", data={"csrf": csrf_of(public_page.text), "mode": "day",
                    "date_from": (utcnow() + timedelta(days=3)).date().isoformat(),
                    "units": str(rooms[0]), "tariff": str(tariffs[1])}).json()
    assert q["total_cents"] == 11000  # Legacy 75 % of room price plus mandatory extra and deposit.


def test_staff_price_changes_permissions_and_unsupported_paths_never_save_a_request(matrix):
    from app.db import ResourceShare, User
    from app.security import hash_password

    staff, url, selection = _native_request_setup(matrix)
    rid, _, law_id, rooms, tariffs, *_ = matrix
    _, form = _native_confirm_form(staff, url, selection)
    with SessionLocal() as db:
        db.get(Resource, rid).deposit_cents = 2000
        db.commit()
    assert staff.post(url, data=form).status_code == 409
    _, fresh = _native_confirm_form(staff, url, selection)
    with SessionLocal() as db:
        db.get(LawText, law_id).published = False
        db.commit()
    assert staff.post(url, data=fresh).status_code == 409
    with SessionLocal() as db:
        db.get(LawText, law_id).published = True
        delegated = User(name="Synthetische Sachbearbeitung", email="preis-pilot-scope@example.invalid",
                         password_hash=hash_password("lokales-preis-testpasswort"))
        db.add(delegated)
        db.flush()
        share = ResourceShare(resource_id=rid, user_id=delegated.id, level=3)
        db.add(share)
        db.commit()
        delegate_id, share_id = delegated.id, share.id
    try:
        reader = login("preis-pilot-scope@example.invalid", "lokales-preis-testpasswort")
        _, selected = _native_confirm_form(reader, url, selection)
        with SessionLocal() as db:
            db.get(ResourceShare, share_id).level = 2
            db.commit()
        assert reader.get(url).status_code == 403
        assert reader.post(url, data=selected).status_code == 403
    finally:
        with SessionLocal() as db:
            db.delete(db.get(User, delegate_id))
            assert db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == rid)) is None
            db.get(Resource, rid).terms_text = "Nicht im Pilot abbildbar"
            db.commit()
    assert staff.get(url).status_code == 404
    assert staff.post(url, data=fresh).status_code == 404
    with SessionLocal() as db:
        assert db.scalar(select(ResourceBooking).where(ResourceBooking.resource_id == rid)) is None


def test_staff_priced_request_concurrent_submit_cannot_double_book_room_or_whole(matrix):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.resource_price_rules import ResourceBookingRentReview

    staff, url, selection = _native_request_setup(matrix)
    second = login(*ADMIN)
    _, single = _native_confirm_form(staff, url, selection)
    _, whole = _native_confirm_form(second, url, selection | {"room_key": "all"})
    barrier = Barrier(2, timeout=5)

    def serve(c, fields):
        barrier.wait()
        return c.post(url, data=fields).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        calls = (pool.submit(serve, staff, single), pool.submit(serve, second, whole))
        assert sorted(call.result(timeout=12) for call in calls) == [303, 409]
    with SessionLocal() as db:
        b = db.scalars(select(ResourceBooking).where(ResourceBooking.resource_id == matrix[0])).one()
        assert b.status == "requested" and b.payment_id is None
        db.scalars(select(ResourceBookingRentReview).where(ResourceBookingRentReview.booking_id == b.id)).one()


def test_internal_exact_room_bundle_prices_once_and_preserves_occupancy(matrix):
    from app import resources
    from app.db import ResourceClosure, ResourceExtra

    rid, _slug, _law, rooms, tariffs, foreign, *_ = matrix
    with SessionLocal() as db:
        res = db.get(Resource, rid)
        res.mode = "request"
        res.deposit_cents = 4_000
        res.extras.append(ResourceExtra(name="Pflichtausstattung", mandatory=True, price_cents=2_000))
        db.flush()
        day = (utcnow() + timedelta(days=14)).date().isoformat()
        ids = tuple(sorted(rooms))
        tariff = tariffs[1]
        selected = {"mode": "day", "date_from": day, "date_to": day,
                    "tariff": str(tariff), "units": [str(i) for i in reversed(ids)]}
        trusted = (ids, tariff, 17_000)
        exact = resources.quote(db, res, selected, staff=True, exact_day_rent=trusted)
        assert exact["ok"] and exact["unit_ids"] == set(ids)
        assert [(line["kind"], line["cents"]) for line in exact["lines"]] == [
            ("rent", 17_000), ("extra", 2_000), ("deposit", 4_000)]
        assert "Werkraum + Seminarraum" in exact["lines"][0]["label"]
        assert exact["deposit"] == 4_000 and exact["total"] == 23_000
        legacy = resources.quote(db, res, selected | {"exact_day_rent": trusted}, staff=True)
        assert legacy["ok"] and legacy["unit_ids"] is None
        assert legacy["lines"][0]["cents"] == round(13_000 * .75)
        for selection, rate, staff in [
            (selected, trusted, False),
            (selected | {"units": []}, trusted, True),
            (selected | {"units": [str(ids[0])]}, trusted, True),
            (selected | {"units": [str(ids[0]), str(foreign)]}, trusted, True),
            (selected | {"units": [str(ids[0]), str(ids[1]), str(ids[1])]}, trusted, True),
            (selected, (tuple(reversed(ids)), tariff, 17_000), True),
            (selected, ((ids[0], ids[0]), tariff, 17_000), True),
            (selected, (",".join(map(str, ids)), tariff, 17_000), True),
            (selected, (ids, tariffs[0], 17_000), True),
            (selected | {"date_to": (utcnow() + timedelta(days=15)).date().isoformat()}, trusted, True),
        ]:
            denied = resources.quote(db, res, selection, staff=staff, exact_day_rent=rate)
            assert not denied["ok"] and not denied["lines"]
        closure = ResourceClosure(resource_id=rid, unit_id=ids[0], starts_at=exact["start"], ends_at=exact["end"])
        db.add(closure)
        db.flush()
        assert not resources.quote(db, res, selected, staff=True, exact_day_rent=trusted)["ok"]
        db.delete(closure)
        db.flush()
        third = ResourceUnit(name="Anderer Raum", price_day=3_000)
        res.parts.append(third)
        db.flush()
        exact = resources.quote(db, res, selected, staff=True, exact_day_rent=trusted)
        assert exact["ok"]
        booking = resources.create(db, res, exact, {"title": "Bündel-Test"}, {},
                                   internal=True, pending_internal=True)
        assert booking.status == "requested" and not booking.payment_id
        assert booking.unit_ids == ",".join(map(str, ids))
        assert not resources.quote(db, res, selected | {"units": [str(ids[0])]}, staff=True)["ok"]
        assert resources.quote(db, res, selected | {"units": [str(third.id)]}, staff=True)["ok"]
        db.rollback()
