"""Isolated test portal for the interview browser journey."""
import json
import os

os.environ.update(PORTAL_BASE_URL="http://127.0.0.1:8782",
                  PORTAL_SECRET_KEY="knowledge-interview-browser-secret-longer-than-32",
                  JWT_APP_SECRET="knowledge-interview-browser-jwt-longer-than-32")
from app import ai_provider
from app.ai_models import AIProvider, AITaskProfile
from app.db import SessionLocal, User, init_db, set_setting
from app.knowledge_models import KnowledgeSpace
from app.main import app
from app.security import hash_password

init_db()
with SessionLocal() as db:
    set_setting(db, "module_knowledge", "1")
    set_setting(db, "module_ai", "1")
    author = User(email="interview@example.org", name="Wissen Test",
                  permissions="knowledge_read,knowledge_edit",
                  password_hash=hash_password("test-browser-passwort"))
    ai_author = User(email="gemma-interview@example.org", name="Gemma Interview Test",
                     permissions="knowledge_read,knowledge_edit,knowledge_ai,ai_chat",
                     password_hash=hash_password("test-browser-passwort"))
    provider = AIProvider(name="Gemma fixture", model_id="gemma4:e4b", base_url="https://invalid.example/v1",
                          text_key_enc="mock-no-network", active=True)
    db.add_all([author, ai_author, provider])
    db.flush()
    db.add(KnowledgeSpace(title="Test-Sachgebiet", description="", owner_id=author.id))
    db.add(KnowledgeSpace(title="Gemma-Test-Sachgebiet", description="", owner_id=ai_author.id))
    db.add(AITaskProfile(task="knowledge_interview", provider_id=provider.id, model_id="gemma4:e4b"))
    db.commit()


async def mock_complete(provider, messages, **options):
    """Only synthetic examples: no real model or outside network is used."""
    assert provider.model_id == "gemma4:e4b"
    payload = json.loads(messages[-1]["content"])
    assert payload["titel"] == "Onlineantrag annehmen"
    assert "rollenhinweise" not in payload  # Not opted in.
    answer = payload["antwort"]
    if not answer:
        if options.get("reasoning_effort"):
            raise ai_provider.AIUnsupportedReasoning()
        return json.dumps({"evidence": {}, "conflicts": {},
                           "next": {"field": "general.trigger", "question": "Über welchen Kanal erreicht euch der Antrag?"}})
    if answer == "Das kommt darauf an.":
        return json.dumps({"evidence": {}, "conflicts": {},
                           "next": {"field": "general.trigger",
                                    "question": "Kannst du einen konkreten Eingangskanal nennen?"}})
    if answer in {"Als Beispiel: die Poststelle.",
                  "Die Poststelle, die hier nicht zuständig ist, leitet nur weiter.",
                  "Falls die Leitung fehlt, ist die Poststelle zuständig.",
                  "Früher war die Poststelle zuständig.",
                  "Ab nächster Woche prüft die Poststelle."}:
        return json.dumps({"evidence": {"general.owner": "Poststelle"}, "conflicts": {},
                           "next": {"field": "general.owner", "question": "Welche Stelle ist tatsächlich zuständig?"}})
    if answer == "Dieser Text bleibt nach einer Störung erhalten.":
        raise ai_provider.AIProviderTimeout("Testdetail das nicht angezeigt wird")
    assert options["reasoning_effort"] == "low"
    if payload["frage"] == "general.trigger":
        return json.dumps({"evidence": {"general.trigger": answer}, "conflicts": {},
                           "next": {"field": "general.owner", "question": "Wer trägt die Verantwortung für diesen Antragseingang?"}})
    assert payload["bisher"]["general.trigger"] == "Der Antrag geht über das Onlineformular ein."
    return json.dumps({
        "evidence": {"general.owner": "Bürgerservice"}, "conflicts": {"general.trigger": "per Post"},
        "next": {"field": "general.result", "question": "Woran erkennt ihr, dass der Eingang bearbeitet ist?"},
    })


ai_provider.complete = mock_complete
