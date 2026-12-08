"""Authenticated modules reuse the same heading structure and action slots."""
import re

import pytest

from conftest import login, settings

ADMIN = ("admin@example.org", "admin-passwort-123")


@pytest.mark.parametrize(("path", "title_id", "title"), [
    ("/", "dash-title", "Meine Übersicht"),
    ("/admin", "admin-page-title", "Administration"),
    ("/admin/users", "admin-users-page-title", "Benutzer &amp; Gruppen"),
    ("/admin/organization", "admin-org-page-title", "Organisation"),
    ("/signage/screens", "sg-workspace-title", "Anzeigen verwalten"),
    ("/signage/fleet", "sg-workspace-title", "Geräte &amp; Betriebszustand"),
])
def test_shared_workspace_header(path, title_id, title):
    settings(module_signage="1")
    page = login(*ADMIN).get(path)
    assert page.status_code == 200
    heading = re.search(
        rf'<header class="workspace-head" aria-labelledby="{title_id}">(.*?)</header>',
        page.text, re.S,
    )
    assert heading
    assert f'<h1 id="{title_id}">{title}</h1>' in heading[1]
    assert page.text.count(f'id="{title_id}"') == 1
    assert 'class="workspace-head-mark" aria-hidden="true"' in heading[1]
    if path == "/signage/screens":
        assert "workspace-head-actions" not in heading[1]
    if path == "/signage/fleet":
        assert 'href="/signage"' in heading[1]
    assert "sg-page-intro" not in page.text
