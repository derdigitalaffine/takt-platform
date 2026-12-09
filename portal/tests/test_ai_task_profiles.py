"""Task-based model profiles and safe server catalog: no real LLM calls."""
import asyncio

import pytest
from sqlalchemy import select

from app import ai_provider, ai_task_routing
from app.ai_models import AIProvider, AITaskProfile
from app.db import SessionLocal, User
from app.security import hash_password
from conftest import csrf_of, login, settings


ADMIN = ("admin@example.org", "admin-passwort-123")


def _make_provider(name):
    with SessionLocal() as db:
        p = AIProvider(name=name, base_url="https://llm.example.org/v1",
                       model_id="default-model", active=True,
                       text_key_enc="", image_key_enc="")
        db.add(p)
        db.commit()
        return p.id


def test_task_profile_admin_save_resolve_reset_and_fail_closed():
    settings(module_ai="1")
    pid = _make_provider("task routing smoke")
    c = login(*ADMIN)
    csrf = csrf_of(c.get("/admin/ai").text)
    with SessionLocal() as db:
        # Unassigned tasks keep the existing default selection.
        legacy = db.get(AIProvider, pid)
        assert ai_task_routing.select_provider(db, "form_draft", fallback=legacy).id == pid
    saved = c.post("/admin/ai/task-profile", data={
        "csrf": csrf, "task": "form_draft", "provider_id": pid,
        "model_id": "custom-structured-model",
    })
    assert saved.status_code == 303, saved.text
    try:
        with SessionLocal() as db:
            profile = db.get(AITaskProfile, "form_draft")
            assert profile.provider_id == pid
            resolved = ai_task_routing.select_provider(db, "form_draft")
            assert resolved.model_id == "custom-structured-model"
            assert resolved.base_url == "https://llm.example.org/v1"
            assert resolved.text_key_enc == ""
            assert db.get(AIProvider, pid).model_id == "default-model"
        assert "custom-structured-model" in c.get("/admin/ai").text
        assert c.post("/admin/ai/task-profile", data={
            "csrf": csrf, "task": "../not-registered",
            "provider_id": pid, "model_id": "abc",
        }).status_code == 400
        assert c.post("/admin/ai/task-profile", data={
            "csrf": "invalid", "task": "form_draft",
            "provider_id": pid, "model_id": "evil",
        }).status_code == 400
        with SessionLocal() as db:
            db.get(AIProvider, pid).active = False
            db.commit()
            with pytest.raises(ai_provider.AIProviderError):
                ai_task_routing.select_provider(db, "form_draft")
            db.get(AIProvider, pid).active = True
            db.commit()
        # A referenced provider must not be deleted without removing task route.
        deleted = c.post(f"/admin/ai/provider/{pid}/delete", data={"csrf": csrf})
        assert deleted.status_code == 303
        with SessionLocal() as db:
            assert db.get(AIProvider, pid) is not None
    finally:
        with SessionLocal() as db:
            profile = db.get(AITaskProfile, "form_draft")
            if profile:
                db.delete(profile)
            db.commit()
    reset = c.post("/admin/ai/task-profile", data={
        "csrf": csrf, "task": "form_draft", "provider_id": 0,
    })
    assert reset.status_code == 303


def test_catalog_uses_reported_capabilities_only_and_is_admin_only(monkeypatch):
    settings(module_ai="1")
    pid = _make_provider("catalog parser smoke")

    async def fake_request(_provider, operation, _key, *, payload=None):
        assert operation == "models" and payload is None
        return {"data": [
            {"id": "vision-agent", "context_length": 32768,
             "capabilities": {"vision": True, "tools": False}},
            {"id": "unknown-model"},
            {"id": "unknown-model"},
            {"id": "", "supports_streaming": True},
            {"bogus": "ignored"},
        ]}

    monkeypatch.setattr(ai_provider, "_request", fake_request)
    c = login(*ADMIN)
    response = c.get(f"/admin/ai/provider/{pid}/models")
    assert response.status_code == 200
    assert response.headers.get("cache-control") == "private, no-store"
    records = response.json()["models"]
    assert len(records) == 2
    assert records[0]["features"]["vision"] == "reported"
    assert records[0]["features"]["tools"] == "unsupported"
    assert records[0]["features"]["json"] == "unknown"
    assert records[0]["context_tokens"] == 32768
    assert records[1]["features"]["vision"] == "unknown"
    html = c.get("/admin/ai").text
    assert 'data-ai-task-form' in html
    assert '/static/ai-task-profiles.js' in html
    assert 'Ortsrecht · Texttreue' in html
    with SessionLocal() as db:
        existing = db.scalar(select(User).where(User.email == "task-route-reader@example.org"))
        if existing is None:
            db.add(User(email="task-route-reader@example.org", name="Reader",
                        password_hash=hash_password("reader-passwort"),
                        must_change_password=False, is_admin=False, active=True))
            db.commit()
    reader = login("task-route-reader@example.org", "reader-passwort")
    assert reader.get(f"/admin/ai/provider/{pid}/models").status_code == 403
    assert reader.get("/admin/ai").status_code == 403


def test_catalog_rejects_malformed_list(monkeypatch):
    pid = _make_provider("malformed catalog smoke")
    with SessionLocal() as db:
        provider = db.get(AIProvider, pid)

        async def wrong(*args, **kwargs):
            return {"data": "not-a-list"}

        monkeypatch.setattr(ai_provider, "_request", wrong)
        with pytest.raises(ai_provider.AIProviderError):
            asyncio.run(ai_provider.list_model_details(provider))


@pytest.mark.parametrize("change", ["provider", "endpoint", "model", "conversation"])
def test_detached_agent_context_stays_with_its_original_scope(monkeypatch, change):
    """All recipients are synthetic and the real transport is never called."""
    import json
    from app.ai_models import AIConversation, AIMessage

    settings(module_ai="1")
    first = _make_provider("temporary context A")
    second = _make_provider("temporary context B")
    marker = "Fiktiver Bezug Komet-12345"
    calls = []

    async def complete(provider, messages, **options):
        calls.append((provider.id, tuple(m["content"] for m in messages)))
        if options["max_tokens"] == 650:
            return json.dumps({"searches": []})
        return json.dumps({"actions": [], "message": "Testantwort"})

    monkeypatch.setattr(ai_provider, "complete", complete)
    chats = []
    with SessionLocal() as db:
        profile = db.get(AITaskProfile, "portal_plan")
        old = (profile.provider_id, profile.model_id) if profile else None
        if not profile:
            profile = AITaskProfile(task="portal_plan")
            db.add(profile)
        profile.provider_id, profile.model_id = first, "test-model"
        if change == "conversation":
            user = db.scalar(select(User).where(User.email == ADMIN[0]))
            available = [AIConversation(owner_id=user.id, provider_id=second) for _ in range(2)]
            db.add_all(available)
            db.flush()
            chats = [chat.id for chat in available]
        db.commit()

    try:
        c = login(*ADMIN)
        csrf = csrf_of(c.get("/").text)

        def plan(text, *, chat_id=0):
            calls.clear()
            response = c.post("/agent/plan", data=dict(csrf=csrf, chat_id=chat_id, prompt="/takt " + text))
            assert response.status_code == 200, response.text
            assert len(calls) == 2

        initial_chat = chats[0] if chats else 0
        plan(marker, chat_id=initial_chat)
        plan("Ergänzung im selben Auftrag.", chat_id=initial_chat)
        assert all(any(marker in msg for msg in messages) for _, messages in calls)

        with SessionLocal() as db:
            profile = db.get(AITaskProfile, "portal_plan")
            if change == "provider":
                profile.provider_id = second
            elif change == "endpoint":
                db.get(AIProvider, first).base_url = "https://different-recipient.example.invalid/v1"
            elif change == "model":
                profile.model_id = "another-model"
            db.commit()

        plan("Ein neuer Auftrag.", chat_id=chats[1] if chats else 0)
        assert all(not any(marker in msg or "Ergänzung im selben Auftrag" in msg for msg in messages)
                   for _, messages in calls)
        with SessionLocal() as db:
            assert not db.scalars(select(AIMessage).where(AIMessage.conversation_id.in_(chats))).all()
    finally:
        with SessionLocal() as db:
            for chat_id in chats:
                db.delete(db.get(AIConversation, chat_id))
            profile = db.get(AITaskProfile, "portal_plan")
            if old:
                profile.provider_id, profile.model_id = old
            else:
                db.delete(profile)
            db.flush()
            db.delete(db.get(AIProvider, first))
            db.delete(db.get(AIProvider, second))
            db.commit()
