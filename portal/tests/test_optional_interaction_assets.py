"""Public and everyday pages need not load invitation and agent draft scripts."""

import re
from pathlib import Path

from conftest import client, login, settings

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"


def test_pages_with_email_chips_declare_tagify():
    for path in TEMPLATES.glob("*.html"):
        if re.search(r"<input\b[^>]*\bjs-emails\b", path.read_text()):
            assert "{% set uses_email_tags =" in path.read_text(), path.name


def test_login_and_dashboard_only_load_needed_interactions():
    anon = client().get("/login")
    assert anon.status_code == 200
    for asset in ["agent-dock.js", "agent-drafts.js", "nav.js", "vendor/tagify/tagify.js"]:
        assert '/static/' + asset not in anon.text
    settings(module_ai="0", module_tasks="1")
    admin = login("admin@example.org", "admin-passwort-123")
    home = admin.get("/")
    assert home.status_code == 200
    assert '/static/nav.js' in home.text
    assert '/static/vendor/tagify/' not in home.text
    assert '/static/agent-drafts.js' not in home.text
    assert '/static/agent-dock.js' not in home.text
    settings(module_ai="1")
    home = admin.get("/")
    assert '/static/agent-dock.js' in home.text and 'data-agent-dock' in home.text
    assert '/static/agent-drafts.js' not in home.text


def test_invitation_view_and_explicit_agent_draft_keep_their_assets():
    settings(module_tasks="1", module_ai="1")
    admin = login("admin@example.org", "admin-passwort-123")
    invite = admin.get("/meetings/plan")
    assert invite.status_code == 200
    assert '/static/vendor/tagify/tagify.js' in invite.text
    assert '/static/vendor/tagify/tagify.css' in invite.text
    assert '/static/agent-drafts.js' not in invite.text
    draft = admin.get("/aufgaben/neu?agent_plan=test")
    assert draft.status_code == 200
    assert '/static/agent-drafts.js' in draft.text
