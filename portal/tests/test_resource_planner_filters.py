"""Planerfilter bleiben auch ohne JavaScript über ein natives GET-Formular erreichbar."""
import re
from uuid import uuid4

from app.db import Organization, Resource, SessionLocal
from conftest import login, settings


def test_planner_applies_organization_with_explicit_submit():
    settings(module_resources="1")
    suffix = uuid4().hex[:8]
    keep = f"Planer A {suffix}"
    hide = f"Planer B {suffix}"
    with SessionLocal() as db:
        org = Organization(name=f"Planer {suffix}", kind="og", active=True)
        db.add(org)
        db.flush()
        oid = org.id
        db.add_all([
            Resource(name=keep, slug=f"planer-a-{suffix}", provider_id=oid, owner_id=1, active=True),
            Resource(name=hide, slug=f"planer-b-{suffix}", owner_id=1, active=True),
        ])
        db.commit()

    client = login("admin@example.org", "admin-passwort-123")
    params = {"start": "2037-04-06"}
    unfiltered = client.get("/resources/planner", params=params)
    assert unfiltered.status_code == 200 and keep in unfiltered.text and hide in unfiltered.text
    form = re.search(r'<form method="get"[^>]*>[^<]*<input[^>]*name="start"[^>]*>.*?</form>', unfiltered.text, re.S)
    assert form is not None
    assert 'name="organization"' in form.group()
    assert 'name="start" value="2037-04-06"' in form.group()
    assert 'type="submit">Filtern</button>' in form.group()
    assert "onchange=" not in form.group()

    filtered = client.get("/resources/planner", params={**params, "organization": oid})
    assert filtered.status_code == 200 and keep in filtered.text and hide not in filtered.text
