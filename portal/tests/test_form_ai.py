"""KI-Formularassistent: sichere Entwürfe, TAKT-Schema, Freigaben und Schreibschutz."""
import json
import re

import pytest
from sqlalchemy import select

from app import ai_provider, form_ai, forms as fm
from app.ai_models import AIProvider, AITaskProfile
from app.db import Form, SessionLocal, User
from app.security import encrypt, hash_password
from conftest import client, csrf_of, login, settings


ADMIN = ("admin@example.org", "admin-passwort-123")


def _create_form():
    with SessionLocal() as db:
        admin = db.scalar(select(User).where(User.email == ADMIN[0]))
        form = Form(owner_id=admin.id, title="Bisheriger Titel", description="Bisherige Beschreibung",
                    schema_json=json.dumps(fm.clean_schema([
                        {"id": "existing", "type": "radio", "title": "Schaden vorhanden?",
                         "options": [{"id": "yes", "label": "Ja"}, {"id": "no", "label": "Nein"}]}
                    ])), active=False)
        db.add(form)
        db.commit()
        return form.id


@pytest.fixture
def create_provider():
    created = []

    def create(name="Form Assistant Test", model="test-model"):
        with SessionLocal() as db:
            provider = AIProvider(name=name, base_url="https://llm.example.org/api",
                                  model_id=model, text_key_enc=encrypt("test-key"), active=True)
            db.add(provider)
            db.commit()
            created.append(provider.id)
            return provider.id

    yield create
    with SessionLocal() as db:
        for provider_id in created:
            db.delete(db.get(AIProvider, provider_id))
        db.commit()


@pytest.fixture
def assign_form_model(create_provider):
    with SessionLocal() as db:
        profile = db.get(AITaskProfile, "form_draft")
        original = (profile.provider_id, profile.model_id, profile.updated_at) if profile else None

    def assign(provider_id, model_id):
        with SessionLocal() as db:
            db.merge(AITaskProfile(task="form_draft", provider_id=provider_id, model_id=model_id))
            db.commit()

    yield assign
    with SessionLocal() as db:
        profile = db.get(AITaskProfile, "form_draft")
        if original:
            profile.provider_id, profile.model_id, profile.updated_at = original
        elif profile:
            db.delete(profile)
        db.commit()


def _model_option(page, choice):
    return re.search(rf'<option value="{choice}" data-provider-scope="([a-f0-9]{{64}})"([^>]*)>([^<]+)', page.text)


def _suggestion():
    return json.dumps({
        "title": "Schadensmeldung",
        "description": "Bitte schildern Sie den Vorfall.",
        "items": [
            {"id": "details", "type": "long", "title": "Beschreibung", "required": True,
             "show_if": {"mode": "all", "rules": [{"q": "existing", "op": "eq", "value": "Ja"}]}},
            {"id": "point", "type": "geo", "title": "Schadensort", "geometries": ["point"],
             "allow_gps": True},
        ],
        "notes": ["Vor der Veröffentlichung fachlich prüfen."],
    }, ensure_ascii=False)


def test_ai_schema_maps_ids_and_keeps_conditional_reference():
    raw = {"title": "Meldung", "description": "", "items": [
        {"id": "decision", "type": "radio", "title": "Meldung?", "options": ["Ja", "Nein"]},
        {"id": "explain", "type": "long", "title": "Erläuterung",
         "show_if": {"mode": "all", "rules": [{"q": "decision", "op": "eq", "value": "Ja"}]}},
    ]}
    out = form_ai.parse_result(json.dumps(raw), [], "replace", set())
    assert len(out["items"]) == 2
    a, b = out["items"]
    assert a["id"] != "decision" and b["id"] != "explain"
    assert b["show_if"]["rules"][0]["q"] == a["id"]
    assert a["options"][0]["label"] == "Ja"


def test_ai_schema_rejects_unsupported_fields_and_unknown_blocks():
    for item in ({"id": "x", "type": "script", "title": "Ausführen"},
                 {"id": "x", "type": "block", "block_id": 999}):
        with pytest.raises(ValueError):
            form_ai.parse_result(json.dumps({"items": [item]}), [], "replace", set())
    with pytest.raises(ValueError):
        form_ai.parse_result("Hier ist das Formular:", [], "replace", set())


def test_ai_schema_rejects_future_conditional_dependencies():
    with pytest.raises(ValueError):
        form_ai.parse_result(json.dumps({"items": [
            {"id": "later", "type": "short", "title": "Erster Wert",
             "show_if": {"rules": [{"q": "after", "op": "filled", "value": ""}]}},
            {"id": "after", "type": "short", "title": "Zweiter Wert"},
        ]}), [], "replace", set())


def test_append_rejects_an_id_already_used_by_the_existing_form():
    current = fm.clean_schema([{"id": "status", "type": "short", "title": "Bisheriger Status"}])
    proposed = [
        {"id": "status", "type": "short", "title": "Neuer Status"},
        {"id": "followup", "type": "long", "title": "Nachfrage",
         "show_if": {"rules": [{"q": "status", "op": "filled"}]}},
    ]
    with pytest.raises(ValueError, match="bereits im Formular"):
        form_ai.parse_result(json.dumps({"items": proposed}), current, "append", set())

    # Replacement has no retained fields; reuse of a temporary model ID is valid here.
    replacement = form_ai.parse_result(json.dumps({"items": proposed}), current, "replace", set())
    first, second = replacement["items"]
    assert second["show_if"]["rules"][0]["q"] == first["id"]


@pytest.mark.parametrize("key", ["show_if", "required_if"])
@pytest.mark.parametrize("q", ["not_in_form", "self", 123])
def test_ai_conditions_are_never_silently_removed(key, q):
    item = {"id": "self", "type": "short", "title": "Angabe",
            key: {"rules": [{"q": q, "op": "filled"}]}}
    with pytest.raises(ValueError, match="Bedingung"):
        form_ai.parse_result(json.dumps({"items": [item]}), [], "append", set())


def test_append_rejects_partly_lost_condition_instead_of_weakening_it():
    current = fm.clean_schema([{"id": "existing", "type": "short", "title": "Standort"}])
    item = {"id": "followup", "type": "long", "title": "Nachfrage",
            "show_if": {"mode": "all", "rules": [
                {"q": "existing", "op": "filled"},
                {"q": "unknown", "op": "empty"},
            ]}}
    with pytest.raises(ValueError, match="Bedingung"):
        form_ai.parse_result(json.dumps({"items": [item]}), current, "append", set())


@pytest.mark.parametrize("data", [
    {"id": 123, "type": "short"},
    {"id": "field", "type": ["short"]},
    {"id": "field", "type": "short", "show_if": {"rules": [{"q": "before", "op": []}]}},
])
def test_ai_structural_identifiers_require_strings(data):
    with pytest.raises(ValueError, match="Feldkennung|Feldtyp|Bedingung"):
        form_ai.parse_result(json.dumps({"items": [data]}), [], "replace", set())


def test_ai_draft_endpoint_is_read_only_and_uses_takt_context(monkeypatch, create_provider, assign_form_model):
    settings(module_ai="1", module_forms="1")
    form_id, provider_id = _create_form(), create_provider()
    assign_form_model(provider_id, "test-model")
    captured = []

    async def fake_complete(provider, messages, *, image=False, max_tokens=1024):
        captured.append(messages)
        return _suggestion()

    monkeypatch.setattr(ai_provider, "complete", fake_complete)
    c = login(*ADMIN)
    page = c.get(f"/forms/{form_id}")
    assert page.status_code == 200
    assert "KI-Formularassistent" in page.text
    assert "/static/form-ai-assistant.js" in page.text
    csrf = csrf_of(page.text)
    with SessionLocal() as db:
        before = db.get(Form, form_id).schema_json
    payload = {"csrf": csrf, "prompt": "Meldung mit Standort und einer Bedingung",
               "mode": "append", "provider_id": "0", "provider_scope": _model_option(page, 0)[1],
               "current_json": before,
               "form_title": "Bisheriger Titel", "form_description": "Bisherige Beschreibung"}
    response = c.post(f"/forms/{form_id}/ai-draft", data=payload)
    assert response.status_code == 200, response.text
    draft = response.json()
    assert len(draft["items"]) == 2
    assert draft["items"][0]["show_if"]["rules"][0]["q"] == "existing"
    assert draft["items"][1]["geometries"] == ["point"]
    assert draft["mode"] == "append"
    assert captured and "geo" in captured[0][0]["content"]
    assert "vorhandene_elemente" in captured[0][1]["content"]
    with SessionLocal() as db:
        assert db.get(Form, form_id).schema_json == before


def test_ai_draft_checks_csrf_and_editor_permission(create_provider):
    settings(module_ai="1", module_forms="1")
    form_id, provider_id = _create_form(), create_provider()
    admin = login(*ADMIN)
    csrf = csrf_of(admin.get(f"/forms/{form_id}").text)
    no_csrf = admin.post(f"/forms/{form_id}/ai-draft",
                         data={"prompt": "Neue Fragen", "provider_id": str(provider_id)})
    assert no_csrf.status_code == 400

    with SessionLocal() as db:
        new = User(email="form-ai-viewer@example.org", name="Viewer",
                   password_hash=hash_password("passwort-123"),
                   permissions="forms,ai_chat", active=True, must_change_password=False)
        db.add(new)
        db.commit()
    viewer = login("form-ai-viewer@example.org", "passwort-123")
    viewer_csrf = csrf_of(viewer.get("/forms").text)
    response = viewer.post(f"/forms/{form_id}/ai-draft",
                           data={"csrf": viewer_csrf, "prompt": "Neue Fragen",
                                 "provider_id": str(provider_id)})
    assert response.status_code == 404


def test_ai_draft_requires_enabled_ai_module():
    settings(module_ai="0", module_forms="1")
    form_id = _create_form()
    admin = login(*ADMIN)
    page = admin.get(f"/forms/{form_id}")
    assert "form-ai-assistant.js" not in page.text
    response = admin.post(f"/forms/{form_id}/ai-draft",
                          data={"csrf": csrf_of(page.text), "prompt": "Ein Formular"})
    assert response.status_code == 403


def test_form_ai_displays_and_uses_the_central_override_or_explicit_choice(monkeypatch, create_provider, assign_form_model):
    settings(module_ai="1", module_forms="1")
    form_id = _create_form()
    alternative = create_provider("A alternatives Modell", "explicit-model")
    assigned = create_provider("Z Formularprofil", "provider-base")
    assign_form_model(assigned, "profile-override")

    captured = []

    async def complete(provider, messages, **kwargs):
        captured.append((provider.id, provider.model_id))
        return json.dumps({"items": [{"id": "test", "type": "short", "title": "Frage"}]})

    monkeypatch.setattr(ai_provider, "complete", complete)
    c = login(*ADMIN)
    url = f"/forms/{form_id}"
    page = c.get(url)
    option = _model_option(page, 0)
    assert option is not None, "A configured model override must be preselected"
    assert option[2].strip() == "selected"
    assert option[3] == "Standard: Z Formularprofil · profile-override"
    for choice, expected in ((0, "profile-override"), (alternative, "explicit-model"),
                             (assigned, "provider-base")):
        response = c.post(url + "/ai-draft", data={
            "csrf": csrf_of(page.text), "prompt": "Entwurf erzeugen",
            "provider_id": choice, "provider_scope": _model_option(page, choice)[1],
        })
        assert response.status_code == 200, response.text
        assert response.json()["model_id"] == expected
    assert captured == [(assigned, "profile-override"), (alternative, "explicit-model"),
                        (assigned, "provider-base")]


def test_stale_model_choice_does_not_send_data_to_a_different_recipient(monkeypatch, create_provider, assign_form_model):
    settings(module_ai="1", module_forms="1")
    form_id = _create_form()
    other_form = _create_form()
    alternative = create_provider("A Alternativmodell")
    assigned = create_provider("Z Standardmodell")
    assign_form_model(assigned, "original-model")

    async def unexpected_call(*args, **kwargs):
        pytest.fail("No model may receive a stale, missing, or foreign selection")

    monkeypatch.setattr(ai_provider, "complete", unexpected_call)
    c = login(*ADMIN)
    url = f"/forms/{form_id}"
    page = c.get(url)
    payload = {"csrf": csrf_of(page.text), "prompt": "Nicht senden",
               "provider_id": 0, "provider_scope": _model_option(page, 0)[1]}
    assert c.post(f"/forms/{other_form}/ai-draft", data=payload).status_code == 409
    other_session = login(*ADMIN)
    fresh_csrf = csrf_of(other_session.get(url).text)
    assert other_session.post(url + "/ai-draft", data={**payload, "csrf": fresh_csrf}).status_code == 409
    assert c.post(url + "/ai-draft", data={**payload, "provider_scope": ""}).status_code == 409
    assert c.post(url + "/ai-draft", data={**payload, "provider_id": alternative}).status_code == 409

    with SessionLocal() as db:
        db.get(AITaskProfile, "form_draft").model_id = "new-model"
        db.get(AIProvider, alternative).text_key_enc = encrypt("rotated-key")
        db.commit()
    assert c.post(url + "/ai-draft", data=payload).status_code == 409
    assert c.post(url + "/ai-draft", data={**payload, "provider_id": alternative,
                  "provider_scope": _model_option(page, alternative)[1]}).status_code == 409

    with SessionLocal() as db:
        db.get(AIProvider, assigned).active = False
        db.commit()
    unavailable = c.get(url)
    assert _model_option(unavailable, 0) is None
    assert _model_option(unavailable, alternative)
    assert '<option value="" selected disabled>Modell auswählen</option>' in unavailable.text
    result = c.post(url + "/ai-draft", data=payload, headers={"Accept": "application/json"})
    assert result.status_code == 409
    assert "nichts an die KI gesendet" in result.json()["detail"]


@pytest.mark.parametrize(("failure", "guidance"), [
    (ai_provider.AIProviderTimeout("interne Fehlerdetails"), "nicht rechtzeitig geantwortet"),
    (ai_provider.AIOutputTruncated("interne Fehlerdetails"), "weniger Bausteine"),
    (ai_provider.AIContextLimit("interne Fehlerdetails"), "zu umfangreich"),
    (ai_provider.AIOutputBlocked("interne Fehlerdetails"), "Entwurf nicht freigegeben"),
    (ai_provider.AIUnexpectedToolCall("interne Fehlerdetails"), "keine Aktion ausgeführt"),
    (ai_provider.AIProviderHTTPError(429, "interne Fehlerdetails"), "Anfragelimit"),
    (ai_provider.AIProviderHTTPError(403, "interne Fehlerdetails"), "Administration kann den KI-Zugang prüfen"),
    (ai_provider.AIProviderError("interne Fehlerdetails"), "keinen nutzbaren Formularentwurf"),
])
def test_form_ai_provider_failure_has_safe_guidance_and_does_not_retry(
        monkeypatch, create_provider, assign_form_model, failure, guidance):
    settings(module_ai="1", module_forms="1")
    form_id = _create_form()
    create_provider("A alternatives Modell")
    selected = create_provider("Z Formularprofil")
    assign_form_model(selected, "profile-model")
    calls = []

    async def unavailable(provider, messages, **kwargs):
        calls.append((provider.id, provider.model_id))
        raise failure

    monkeypatch.setattr(ai_provider, "complete", unavailable)
    c = login(*ADMIN)
    url = f"/forms/{form_id}"
    page = c.get(url)
    with SessionLocal() as db:
        before = db.get(Form, form_id).schema_json
    result = c.post(url + "/ai-draft", headers={"Accept": "application/json"}, data={
        "csrf": csrf_of(page.text), "prompt": "Fiktiver Formularauftrag",
        "provider_id": 0, "provider_scope": _model_option(page, 0)[1],
        "current_json": before,
    })
    assert result.status_code == 502
    assert guidance in result.json()["detail"]
    assert "interne Fehlerdetails" not in result.text
    assert "Fiktiver Formularauftrag" not in result.text
    assert calls == [(selected, "profile-model")]
    with SessionLocal() as db:
        assert db.get(Form, form_id).schema_json == before
