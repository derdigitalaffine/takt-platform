"""Interview evidence, resumability, access and the existing draft workflow."""
from urllib.parse import urlsplit

from sqlalchemy import select

from app import knowledge_interview as flow
from app.ai_models import AIProvider, AITaskProfile
from app.db import SessionLocal, User
from app.knowledge_models import KnowledgeArticle, KnowledgeGrant, KnowledgeInterview, KnowledgeRevision
from conftest import csrf_of, login, settings
from test_knowledge import sample  # noqa: F401


def question(state):
    return flow.next_question(state)["id"]


def test_questions_follow_gaps_and_only_copy_literal_evidence():
    state = flow.initial()
    assert question(state) == "general.trigger"
    answer = "Mail geht ein. Gesamtverantwortung: Poststelle."
    evidence = {"general.trigger": "Mail geht ein.", "general.owner": "Erfundene Leitung", "step.0.action": "Mail geht ein."}
    assert flow.apply(state, evidence, answer, flow.eligible_fields(state, flow.next_question(state))) == 1
    assert question(state) == "general.owner"
    assert flow.apply(state, {"general.owner": "Weiß ich nicht"}, "Weiß ich nicht",
                      {"general.owner": "Prozessverantwortung"}) == 0
    state["deferred"].append("general.owner")
    assert question(state) == "step.0.action"
    assert flow.apply(state, {"step.0.action": "Antrag sortieren", "step.0.executor": "Poststelle"},
                      "Poststelle: Antrag sortieren.", flow.eligible_fields(state, flow.next_question(state))) == 2
    assert question(state) == "step.0.responsible"
    assert flow.apply(state, {"step.0.action": "Umschreiben"}, "Umschreiben", {"step.0.action": "Tätigkeit"}) == 0
    state["facts"]["result"] = "Text ![Bild](https://example.org/pixel)"
    draft = flow.markdown(state)
    assert "Erfundene Leitung" not in draft and "Offene Punkte" in draft
    assert r"\!\[Bild\]" in draft
    assert flow.parse("```json\n{\"general.owner\": \"Poststelle\"}\n```") == {"general.owner": "Poststelle"}
    assert flow.parse("Hier ist dein Text") == {}


def start(space_id):
    c = login("wissen-reader@example.org", "knowledge-test-123")
    home = c.get("/wissen")
    assert "Prozessinterviews" in home.text
    token = csrf_of(home.text)
    result = c.post("/wissen/interviews", data={"space_id": space_id, "title": "Posteingang bearbeiten", "csrf": token})
    assert result.status_code == 303
    return c, token, result.headers["location"]


def test_private_resumable_interview_creates_one_unpublished_canonical_draft(sample):
    _, space_id, _, _, _, _ = sample
    c, token, path = start(space_id)
    row_id = int(path.rsplit("/", 1)[1])
    reviewer = login("wissen-checker@example.org", "knowledge-test-123")
    assert reviewer.get(path).status_code == 404
    assert "Posteingang bearbeiten" not in reviewer.get("/wissen/interviews").text
    assert c.post(path + "/antwort", data={"version": 1, "command": "manual", "answer": "Ohne CSRF"}).status_code >= 400
    assert c.get(path).headers["cache-control"] == "no-store, private"
    assert "Antwort übernehmen" in c.get(path).text
    assert "Mit KI auswerten" not in c.get(path).text

    def turn(version, command, answer=""):
        return c.post(path + "/antwort", data={"csrf": token, "version": version, "command": command, "answer": answer})

    assert turn(1, "ai", "Wird nicht gesendet.").status_code == 403
    assert turn(1, "manual", "Antrag geht per Post ein.").status_code == 303
    assert turn(1, "manual", "Veraltet.").status_code == 409
    assert turn(2, "skip").status_code == 303
    assert turn(3, "manual", "Antrag registrieren.").status_code == 303
    assert "Welche Rolle führt" in c.get(path).text
    assert turn(4, "manual", "Poststelle").status_code == 303
    assert turn(5, "manual", "Fachbereich Bürgerservice").status_code == 303
    assert turn(6, "manual", "Keine Freigabe erforderlich").status_code == 303
    assert turn(7, "manual", "Aktenzeichen an Sachbearbeitung").status_code == 303
    assert turn(8, "add_step").status_code == 303
    assert "Schritt 2: Tätigkeit" in c.get(path).text
    assert turn(9, "manual", "Unterlagen prüfen.").status_code == 303
    assert turn(10, "manual", "Sachbearbeitung").status_code == 303
    params = {"csrf": token, "version": 11}
    assert c.post(path + "/entwurf", data=params).status_code == 422
    saved = c.post(path + "/entwurf", data={**params, "acknowledge_gaps": "1"})
    assert saved.status_code == 303
    again = c.post(path + "/entwurf", data={**params, "acknowledge_gaps": "1"})
    assert again.headers["location"] == saved.headers["location"]
    article_id = int(urlsplit(saved.headers["location"]).path.rsplit("/", 1)[1])
    try:
        with SessionLocal() as db:
            article = db.get(KnowledgeArticle, article_id)
            assert (article.kind, article.status, article.space_id) == ("process", "draft", space_id)
            assert "Schritt 2" in article.body_md and "Prozessverantwortung:** Offen" in article.body_md
            assert "Aktenzeichen an Sachbearbeitung" in article.body_md and "Offene Punkte" in article.body_md
            assert len(list(db.scalars(select(KnowledgeRevision).where(KnowledgeRevision.article_id == article_id)))) == 1
            row = db.get(KnowledgeInterview, row_id)
            assert row.finished and "Antrag" not in row.state_json
    finally:
        with SessionLocal() as db:
            db.delete(db.get(KnowledgeInterview, row_id))
            db.commit()


def test_explicit_ai_profile_can_extract_multiple_fields_and_denies_unauthorized_users(sample, monkeypatch):
    _, space_id, _, user_id, _, _ = sample
    settings(module_ai="1")
    with SessionLocal() as db:
        user = db.get(User, user_id)
        user.permissions += ",knowledge_ai,ai_chat"
        grant = KnowledgeGrant(resource_kind="space", resource_id=space_id, principal_kind="user",
                               principal_id=user_id, capability="ai", effect="allow")
        provider = AIProvider(name="Testprofil", model_id="test", base_url="https://example.org/v1",
                              text_key_enc="fixture-mocked", active=True)
        db.add_all([grant, provider])
        db.flush()
        db.add(AITaskProfile(task="knowledge_interview", provider_id=provider.id, model_id="test"))
        db.commit()
        provider_id = provider.id
    row_id = None
    try:
        c, token, path = start(space_id)
        assert "Mit KI auswerten" in c.get(path).text
        row_id = int(path.rsplit("/", 1)[1])

        async def mock_complete(provider, messages, **kwargs):
            assert provider.name == "Testprofil"
            assert messages[1]["content"] == "Der Brief geht ein. Die Poststelle verantwortet den Prozess."
            assert "Posteingang bearbeiten" not in messages[0]["content"]
            return '{"general.trigger":"Der Brief geht ein.", "general.owner":"Die Poststelle", "step.0.executor":"Erfunden"}'

        monkeypatch.setattr("app.ai_provider.complete", mock_complete)
        payload = {"csrf": token, "version": 1, "command": "ai",
                   "answer": "Der Brief geht ein. Die Poststelle verantwortet den Prozess."}
        assert c.post(path + "/antwort", data=payload).status_code == 303
        assert "Schritt 1: Tätigkeit" in c.get(path).text
        assert "Erfunden" not in c.get(path).text
        with SessionLocal() as db:
            db.delete(db.get(AITaskProfile, "knowledge_interview"))
            db.commit()
        payload["version"] = 2
        assert c.post(path + "/antwort", data=payload).status_code == 403
    finally:
        settings(module_ai="0")
        with SessionLocal() as db:
            row = db.get(KnowledgeInterview, row_id) if row_id else None
            if row:
                db.delete(row)
            profile = db.get(AITaskProfile, "knowledge_interview")
            if profile:
                db.delete(profile)
                db.flush()
            db.delete(db.get(AIProvider, provider_id))
            db.commit()
