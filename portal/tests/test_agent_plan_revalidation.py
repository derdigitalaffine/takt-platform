"""Model and evidence approval remain live during a two-pass TAKT plan."""
import json

import pytest
from sqlalchemy import delete, select

from app import ai_dms, ai_provider, routes_ai
from app.ai_models import AIDmsSource, AIConversation, AIMessage, AIProvider, AITaskProfile
from app.db import DmsRecord, SessionLocal
from conftest import csrf_of, login
from test_agent_modules import ADMIN, isolated, seed  # noqa: F401


def _start():
    client = login(*ADMIN)
    csrf = csrf_of(client.get("/").text)
    response = client.post("/agent/new", data={"csrf": csrf})
    chat_id = int(response.headers["location"].split("chat=")[1])
    return client, csrf, chat_id


@pytest.fixture
def chat(isolated):
    client, csrf, chat_id = _start()
    yield client, csrf, chat_id
    with SessionLocal() as db:
        db.execute(delete(AIMessage).where(AIMessage.conversation_id == chat_id))
        db.execute(delete(AIConversation).where(AIConversation.id == chat_id))
        db.commit()


@pytest.mark.parametrize("change_during_call", (1, 2))
def test_plan_never_continues_or_saves_after_its_approved_model_changes(chat, monkeypatch, change_during_call):
    client, csrf, chat_id = chat
    with SessionLocal() as db:
        provider_id = db.scalar(select(AIProvider.id).where(AIProvider.active.is_(True)).order_by(AIProvider.id))
        assert not db.get(AITaskProfile, "portal_plan")
        db.add(AITaskProfile(task="portal_plan", provider_id=provider_id, model_id="gemma4:test-before"))
        db.commit()

    calls = []

    async def complete(provider, messages, **options):
        calls.append(provider.model_id)
        if len(calls) == change_during_call:
            with SessionLocal() as db:
                db.get(AITaskProfile, "portal_plan").model_id = "gemma4:test-after"
                db.commit()
        return '{"searches":[]}' if len(calls) == 1 else json.dumps({
            "message": "Alter Vorschlag",
            "actions": [{"tool": "create_task", "title": "Musterentwurf"}],
        })

    monkeypatch.setattr(ai_provider, "complete", complete)
    try:
        response = client.post("/agent/plan", data={"csrf": csrf, "chat_id": chat_id,
                                                   "prompt": "/takt Musteraufgabe anlegen"})
        assert response.status_code == 409 and "Modellzuweisung" in response.json()["detail"], response.text
        assert calls == ["gemma4:test-before"] * change_during_call
        assert "Alter Vorschlag" not in response.text and "gemma4:test" not in response.text
        with SessionLocal() as db:
            assert not db.scalar(select(AIMessage.id).where(AIMessage.conversation_id == chat_id))
    finally:
        with SessionLocal() as db:
            db.delete(db.get(AITaskProfile, "portal_plan"))
            db.commit()


@pytest.mark.parametrize("from_history", (False, True))
def test_plan_never_reuses_an_excerpt_after_its_source_is_removed(chat, monkeypatch, from_history):
    _, _, _, record_id, _, _ = seed()
    client, csrf, chat_id = chat
    calls = []
    excerpt = "Nur synthetische Quellenangabe"

    def snapshot(db):
        record = db.get(DmsRecord, record_id)
        return {"kind": "dms", "title": record.title, "url": f"/dms/r/{record_id}",
                "revision": ai_dms.dms_revision(record)}

    if from_history:
        with SessionLocal() as db:
            db.add(AIMessage(conversation_id=chat_id, role="assistant", content=excerpt,
                             sources_json=json.dumps([snapshot(db)])))
            db.commit()

    async def sources(db, user, prompt):
        assert not from_history and ai_dms.authorized(db, user, record_id)
        return [{**snapshot(db), "text": excerpt}]

    async def complete(provider, messages, **options):
        calls.append(messages)
        if len(calls) == 1:
            with SessionLocal() as db:
                db.delete(db.get(AIDmsSource, record_id))
                db.commit()
            return '{"searches":[]}'
        return '{"message":"Alter Befund","actions":[]}'

    monkeypatch.setattr(routes_ai, "_internal_ai_sources", sources)
    monkeypatch.setattr(ai_provider, "complete", complete)
    response = client.post("/agent/plan", data={"csrf": csrf, "chat_id": chat_id,
                    "prompt": "/takt Musteraufgabe planen", "use_knowledge": "0" if from_history else "1"})
    assert response.status_code == 409 and "Quellen oder Fachrechte" in response.json()["detail"], response.text
    assert len(calls) == 1
    # History was authorized for the first call. A freshly retrieved excerpt
    # is only meant for the second call, and therefore never sent in this case.
    assert (excerpt in repr(calls)) == from_history
    with SessionLocal() as db:
        history = list(db.scalars(select(AIMessage.content).where(AIMessage.conversation_id == chat_id)))
        assert history == ([excerpt] if from_history else [])
