"""Optional widgets must keep their dependencies off unrelated pages."""

import re
from pathlib import Path

from conftest import client, login, settings

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"


def test_widget_templates_declare_their_assets():
    for path in TEMPLATES.glob("*.html"):
        if path.name.startswith("_"):
            continue
        page = path.read_text()
        if re.search(r"<table\b[^>]*\bjs-table\b", page) or "m.rec_table(" in page:
            assert "{% set uses_data_tables =" in page, path.name
        if " data-coloris" in page:
            assert "{% set uses_color_picker =" in page, path.name


def test_common_pages_skip_optional_vendor_assets():
    settings(module_tasks="1")
    admin = login("admin@example.org", "admin-passwort-123")
    for session, path in [(client(), "/login"), (admin, "/"), (admin, "/tasks")]:
        response = session.get(path)
        assert response.status_code == 200
        assert "/static/vendor/datatables/" not in response.text
        assert "/static/vendor/coloris/" not in response.text


def test_widget_pages_include_matching_assets_only():
    settings(module_forms="1")
    admin = login("admin@example.org", "admin-passwort-123")
    tables = admin.get("/admin/sessions")
    assert tables.status_code == 200
    assert tables.text.count("/static/vendor/datatables/") == 5
    assert "/static/vendor/coloris/" not in tables.text
    design = admin.get("/admin/design")
    assert design.status_code == 200
    assert design.text.count("/static/vendor/coloris/") == 2
    assert "/static/vendor/datatables/" not in design.text
