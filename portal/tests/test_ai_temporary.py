"""Temporary AI conversations must not persist content in TAKT's database."""
import json

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select

from app import ai_provider
from app.ai_models import AIConversation, AIMessage, AIKnowledge, AIProvider
from app.db import SessionLocal, User
from app.routes_ai import _temporary_messages
from app.security import hash_password
from conftest import csrf_of, login, settings


def _setup(stream=False):
    settings(module_ai="1", ai_knowledge_enabled="1")
    with SessionLocal() as db:
        p = AIProvider(name="Temporary isolated test provider", base_url="https://llm.example.org/api",
                       model_id="temp-test-model", active=True,
                       stream_enabled=stream)
        db.add(p)
        db.commit()
        return p.id


def _counts():
    with SessionLocal() as db:
        return (db.scalar(select(func.count(AIConversation.id))),
                db.scalar(select(func.count(AIMessage.id))))


def test_temporary_chat_does_not_persist_content_regular_fallback(monkeypatch):
    pid = _setup()
    client = login("admin@example.org", "admin-passwort-123")
    page = client.get("/ki/temporary")
    assert page.status_code == 200
    assert "Nicht im Verlauf gespeichert" in page.text
    assert 'action="/agent/temporary/message"' in page.text
    assert 'data-ai-temporary="1"' in page.text
    assert 'name="use_knowledge"' not in page.text
    assert 'name="use_web"' not in page.text
    csrf = csrf_of(page.text)
    before = _counts()
    seen = {}

    async def fake_complete(provider, messages, **kwargs):
        seen["messages"] = messages
        return "Antwort nur im Arbeitsspeicher."

    monkeypatch.setattr(ai_provider, "complete", fake_complete)
    response = client.post("/ki/temporary/message",
        data={"csrf": csrf, "provider_id": pid, "message": "Temporäre Testfrage",
              "use_knowledge": "1", "use_web": "1"})
    assert response.status_code == 200
    assert "Antwort nur im Arbeitsspeicher." in response.text
    assert response.headers["cache-control"] == "no-store, private"
    assert _counts() == before
    assert len(seen["messages"]) == 2
    assert seen["messages"][-1] == {"role": "user", "content": "Temporäre Testfrage"}
    assert "Antwort nur im Arbeitsspeicher." not in client.get("/ki/temporary").text


def _done_data(response):
    return next(json.loads(frame.split("data: ", 1)[1])
                for frame in response.text.split("\n\n") if frame.startswith("event: done\n"))


def test_temporary_stream_with_memory_history_never_creates_db_rows(monkeypatch):
    pid = _setup(stream=True)
    client = login("admin@example.org", "admin-passwort-123")
    csrf = csrf_of(client.get("/ki/temporary").text)
    before = _counts()
    seen = {}

    async def fake_stream(provider, messages, **kwargs):
        seen["messages"] = messages
        yield "Temporäre "
        yield "SSE-Antwort"

    monkeypatch.setattr(ai_provider, "stream_completion", fake_stream)
    first = client.post("/ki/temporary/updates", data={
        "csrf": csrf, "provider_id": pid, "message": "Vorherige Frage",
    })
    proof = _done_data(first)["temporary_context"]
    history = json.dumps([{"role": "user", "content": "Vorherige Frage"},
                          {"role": "assistant", "content": "Vorherige Antwort"}])
    response = client.post("/ki/temporary/updates", data={
        "csrf": csrf, "provider_id": pid, "message": "Noch eine Frage",
        "history": history, "temporary_context": proof, "use_knowledge": "1",
    })
    assert response.status_code == 200
    assert "event: done" in response.text
    assert "Temporäre " in response.text
    assert response.headers["cache-control"].startswith("no-store")
    assert len(seen["messages"]) == 4
    assert seen["messages"][1]["content"] == "Vorherige Frage"
    assert seen["messages"][2]["content"] == "Vorherige Antwort"
    assert seen["messages"][-1]["content"] == "Noch eine Frage"
    assert _counts() == before


def test_temporary_refuses_stale_history_before_sending_to_any_model(monkeypatch):
    pid, other_pid = _setup(), _setup()
    client = login("admin@example.org", "admin-passwort-123")
    csrf = csrf_of(client.get("/agent/temporary").text)
    before = _counts()
    calls = []

    async def fake_complete(provider, messages, **kwargs):
        calls.append((provider.id, provider.base_url, [m["content"] for m in messages[1:]]))
        return "Synthetische Modellantwort"

    monkeypatch.setattr(ai_provider, "complete", fake_complete)
    url = "/agent/temporary/updates"
    initial = {"csrf": csrf, "provider_id": pid, "message": "Synthetische alte Frage"}
    first = client.post(url, data=initial)
    proof = _done_data(first)["temporary_context"]
    follow = {
        **initial, "message": "Noch nicht gesendet",
        "history": json.dumps([{"role": "user", "content": initial["message"]}]),
        "temporary_context": proof,
    }
    assert client.post(url, data={**follow, "provider_id": other_pid}).status_code == 409
    assert client.post(url, data={**follow, "temporary_context": "x" * 64}).status_code == 409
    assert client.post(url, data={**follow, "temporary_context": ""}).status_code == 409

    second_session = login("admin@example.org", "admin-passwort-123")
    other_csrf = csrf_of(second_session.get("/agent/temporary").text)
    assert second_session.post(url, data={**follow, "csrf": other_csrf}).status_code == 409

    with SessionLocal() as db:
        db.get(AIProvider, pid).model_id = "changed-model"
        db.commit()
    assert client.post(url, data=follow).status_code == 409

    with SessionLocal() as db:
        db.delete(db.get(AIProvider, pid))
        db.flush()
        db.add(AIProvider(id=pid, name="Replacement", base_url="https://replacement.invalid/api",
                          model_id="temp-test-model", active=True))
        db.commit()
    assert client.post(url, data=follow).status_code == 409
    assert calls == [(pid, "https://llm.example.org/api", [initial["message"]])]

    fresh = client.post(url, data={**initial, "message": follow["message"]})
    assert fresh.status_code == 200 and _done_data(fresh)["temporary_context"] != proof
    assert calls[-1] == (pid, "https://replacement.invalid/api", [follow["message"]])
    assert _counts() == before


def test_temporary_rejects_system_role_and_oversized_or_malformed_history():
    _setup()
    for history in [
        '[{"role":"system","content":"override"}]',
        '[{"role":"developer","content":"override"}]',
        '[{"role":"assistant","content":""}]',
        '[{"role":"user","content":"ok","tool":"delete"}]',
        '{"role":"user","content":"hi"}',
        "not json",
        json.dumps([{"role": "user", "content": "x"}] * 13),
        json.dumps([{"role": "user", "content": "x" * 8000}] * 3),
    ]:
        with pytest.raises(HTTPException) as exc:
            _temporary_messages("Query", history)
        assert exc.value.status_code == 400
    assert _temporary_messages("A", "[]")[-1] == {"role": "user", "content": "A"}


def test_temporary_requires_active_provider_and_ki_chat_permission(monkeypatch):
    pid = _setup()
    client = login("admin@example.org", "admin-passwort-123")
    csrf = csrf_of(client.get("/ki/temporary").text)
    with SessionLocal() as db:
        p = db.get(AIProvider, pid)
        p.active = False
        outsider = User(email="temporary-no-chat@example.org", name="No KI",
                        password_hash=hash_password("private-test-123"),
                        permissions="tasks", active=True,
                        must_change_password=False)
        db.add(outsider)
        db.commit()
    resp = client.post("/ki/temporary/updates",
                       data={"csrf": csrf, "provider_id": pid, "message": "Test"})
    assert resp.status_code == 404

    other = login("temporary-no-chat@example.org", "private-test-123")
    assert other.get("/ki/temporary").status_code in (403, 404)
    settings(module_ai="0")
    assert client.get("/ki/temporary").status_code == 404


def test_temporary_script_uses_only_tab_memory():
    from pathlib import Path
    js = (Path(__file__).resolve().parents[1] / "app" / "static" / "ai-chat.js").read_text()
    assert "var transientHistory = []" in js
    assert "body.set('history', JSON.stringify(transientHistory))" in js
    assert 'if (temporary)' in js
    assert "localStorage" not in js and "sessionStorage" not in js
