from datetime import date
import pytest
from app import kita_be as be


def test_month_end_and_testat():
    assert be.months(date(2024, 8, 31), 6) == date(2025, 2, 28)
    now = date(2026, 11, 30)
    assert be.testat({"status": "Liegt vor", "gueltigBis": "2027-05-30"}, now)["label"] == "Jetzt kümmern"
    assert be.testat({"status": "Liegt vor", "gueltigBis": "2026-11-29", "neuBeantragt": "2026-10-01"}, now)["color"] == "danger"
    assert be.testat({"status": "Liegt vor", "gueltigBis": "2027-05-30", "neuBeantragt": "2026-10-01"}, now)["color"] == "info"


def test_nachreichung_and_auflage():
    now = date(2026, 11, 30)
    assert be.testat({"status": "Wird nachgereicht", "nachreichenBis": "2026-12-30"}, now)["color"] == "warning"
    assert be.auflage({"status": "erledigt", "frist": "2026-01-01"}, now)["color"] == "success"


def test_latest_and_new_facility():
    rows = {"a": {"kita": "x", "typ": "hygiene", "person": "A", "zuletzt": "2025-01-01"}, "b": {"kita": "x", "typ": "hygiene", "person": "A", "zuletzt": "2026-01-01"}}
    assert list(be.latest(rows)) == ["b"]
    data = {c: {} for c in be.COLLECTIONS}
    data["kitas"]["x"] = {"name": "Test", "antragZiel": "2027-02-01"}
    items, matrix = be.dashboard(data, date(2026, 11, 30))
    assert len([i for i in items if i["kind"] == "testate"]) == 9
    assert matrix["x"]["brandschutz"]["label"] == "Fehlt"


def test_invalid_date_and_config():
    with pytest.raises(ValueError):
        be.clean("testate", {"status": "Liegt vor", "gueltigBis": "2026-02-30"})
    with pytest.raises(ValueError):
        be.clean("config", {"vorlaufTestate": 0, "vorlaufSchulungen": 3})
