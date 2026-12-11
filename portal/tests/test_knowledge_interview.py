"""Interview evidence, resumability, access and the existing draft workflow."""
import asyncio
import json
import re
from time import monotonic
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET

import pytest
from sqlalchemy import delete, select

from app import ai_provider, knowledge_interview as flow, main, profiles
from app.ai_models import AIProvider, AITaskProfile
from app.db import SessionLocal, User
from app.org_models import OrgRoleGrant
from app.knowledge_models import KnowledgeArticle, KnowledgeGrant, KnowledgeInterview, KnowledgeProcessDiagram, KnowledgeRevision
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


def test_model_role_evidence_rejects_denied_uncertain_and_partial_names():
    field = "general.owner"
    allowed = {field: "Prozessverantwortung"}
    for answer, quote in [
        ("Die Poststelle ist nicht verantwortlich.", "Die Poststelle"),
        ("Nicht die Poststelle, sondern der Bürgerservice ist zuständig.", "Poststelle"),
        ("Nicht die Poststelle sondern der Bürgerservice ist zuständig.", "Poststelle"),
        ("Vielleicht die Poststelle.", "Poststelle"),
        ("Poststelle, glaube ich.", "Poststelle"),
        ("Poststelle?", "Poststelle"),
        ("Poststelle?", "Poststelle?"),
        ("Die Poststellenleitung ist zuständig.", "Poststelle"),
        ("Poststelle ist nicht zuständig. Früher war Poststelle zuständig.", "Poststelle"),
        ("Die Poststelle, die hier nicht zuständig ist, leitet nur weiter.", "Poststelle"),
        ("Als Beispiel: die Poststelle.", "Poststelle"),
        ("Die Poststelle, die im Rathaus sitzt, ist nicht zuständig.", "Poststelle"),
        ("Eine Option wäre z. B. die Poststelle.", "Poststelle"),
        ("Für diesen Vorgang käme die Poststelle, zum Beispiel, infrage.", "Poststelle"),
    ]:
        state = flow.initial()
        assert flow.apply_turn(state, {"evidence": {field: quote}}, answer, allowed, {}) == 0, (answer, quote)
        assert not state["facts"] and question(state) == "general.trigger"


def test_model_keeps_conditional_or_hypothetical_roles_out_of_facts_and_conflicts():
    cases = [
        ("Falls die Leitung fehlt, ist die Poststelle zuständig.", "Poststelle"),
        ("Die Poststelle prüft den Antrag, sofern eine Vertretung nötig ist.", "Poststelle"),
        ("Wenn die Leitung fehlt, übernimmt nicht das Archiv, sondern die Poststelle.", "Poststelle"),
        ("Für den Fall einer Vertretung prüft die Poststelle.", "Poststelle"),
        ("Vertretungsweise übernimmt die Poststelle.", "Poststelle"),
        ("Die Poststelle würde das übernehmen.", "Poststelle"),
        ("Es wäre denkbar, dass die Poststelle prüft.", "Poststelle"),
        ("Wenn das Team fehlt, prüft die Poststelle.", "Wenn das Team fehlt, prüft die Poststelle."),
    ]
    field = "general.owner"
    allowed = {field: "Prozessverantwortung"}
    for answer, quote in cases:
        state = flow.initial()
        assert flow.apply_turn(state, {"evidence": {field: quote}}, answer, allowed, {}) == 0, answer
        assert state["facts"] == {}
        state["facts"]["owner"] = "Bürgerservice"
        assert flow.apply_turn(state, {"conflicts": {field: quote}}, answer, {}, {field: "Bürgerservice"}) == 0
        assert state["conflicts"] == {}
        assert state["facts"]["owner"] == "Bürgerservice"


def test_model_keeps_past_and_planned_roles_out_of_facts_and_conflicts():
    field = "general.owner"
    for answer, quote in [
        ("Früher war die Poststelle zuständig.", "Poststelle"),
        ("Bisher prüfte die Poststelle.", "Bisher prüfte die Poststelle"),
        ("Die Poststelle prüfte bis gestern.", "Poststelle"),
        ("Früher prüfte die Poststelle. Heute prüft die Poststelle wieder.", "Poststelle"),
        ("Ab nächster Woche prüft die Poststelle.", "Poststelle"),
        ("Die Poststelle prüft, aber erst ab morgen.", "Poststelle"),
        ("Künftig ist die Poststelle zuständig, heute prüft der Bürgerservice.", "Poststelle"),
        ("Die Poststelle, die damals zuständig war, bleibt in der Liste.", "Poststelle"),
        ("Die Poststelle ist bisher zuständig, und demnächst prüft der Bürgerservice.", "Bürgerservice"),
    ]:
        state = flow.initial()
        assert flow.apply_turn(state, {"evidence": {field: quote}}, answer, {field: "Zuständigkeit"}, {}) == 0, answer
        assert state["facts"] == {}
        state["facts"]["owner"] = "Registratur"
        assert flow.apply_turn(state, {"conflicts": {field: quote}}, answer, {}, {field: "Registratur"}) == 0
        assert state["conflicts"] == {}
        assert state["facts"]["owner"] == "Registratur"


def test_model_keeps_literal_evidence_of_current_roles_after_time_changes():
    field = "general.owner"
    for answer, quote in [
        ("Früher prüfte das Archiv. Heute prüft die Poststelle.", "Poststelle"),
        ("Früher prüfte das Archiv, heute prüft die Poststelle.", "Poststelle"),
        ("Bisher war das Archiv zuständig, inzwischen prüft die Poststelle.", "inzwischen prüft die Poststelle"),
        ("Seit gestern prüft regulär die Poststelle.", "Poststelle"),
        ("Die Poststelle bleibt weiterhin zuständig.", "Poststelle"),
    ]:
        state = flow.initial()
        assert flow.apply_turn(state, {"evidence": {field: quote}}, answer, {field: "Zuständigkeit"}, {}) == 1, answer
        assert state["facts"]["owner"] == quote


def test_clear_role_in_an_independent_sentence_is_not_confused_with_a_condition():
    field = "general.owner"
    allowed = {field: "Prozessverantwortung"}
    for answer, quote in (
        ("Wenn die Leitung fehlt, bleibt der Vorgang offen. Regulär prüft die Poststelle.", "Poststelle"),
        ("Die Poststelle prüft; falls das Archiv fehlt, entfällt ein späterer Schritt.", "Poststelle"),
        ("Zuständig ist die Poststelle. Wenn das Archiv fehlt, entfällt ein späterer Schritt.", "Poststelle."),
        ("Die Poststelle prüft bei Posteingang.", "Poststelle"),
    ):
        state = flow.initial()
        assert flow.apply_turn(state, {"evidence": {field: quote}}, answer, allowed, {}) == 1
        assert state["facts"]["owner"] == quote


def test_model_accepts_clear_role_and_ignores_negative_conflict_suggestion():
    field = "general.owner"
    allowed = {field: "Prozessverantwortung"}
    for answer, quote in [
        ("Poststelle", "Poststelle"),
        ("Nicht die Poststelle, sondern der Bürgerservice ist zuständig.", "Bürgerservice"),
        ("Nicht die Poststelle sondern der Bürgerservice ist zuständig.", "Bürgerservice"),
        ("Poststelle ist nicht zuständig. Der Bürgerservice übernimmt.", "Bürgerservice"),
        ("Die Poststelle ist nicht nur für den Eingang verantwortlich.", "Poststelle"),
        ("Die Poststelle, die im Rathaus sitzt, ist zuständig.", "Poststelle"),
        ("Die Poststelle prüft, zum Beispiel Papierakten.", "Poststelle"),
        ("Die Poststelle prüft, die Kämmerei ist nicht zuständig.", "Poststelle"),
        ("Als Beispiel: die Poststelle. Tatsächlich übernimmt der Bürgerservice.", "Bürgerservice"),
    ]:
        state = flow.initial()
        assert flow.apply_turn(state, {"evidence": {field: quote}}, answer, allowed, {}) == 1, (answer, quote)
        assert state["facts"]["owner"] == quote
        assert flow.apply_turn(state, {"conflicts": {field: "Kämmerei"}}, "Nicht die Kämmerei.", {},
                               {field: quote}) == 0
        assert not state["conflicts"]


def test_model_rejects_contextual_denials_and_examples_as_conflict_suggestions():
    field = "general.owner"
    state = flow.initial()
    state["facts"]["owner"] = "Bürgerservice"
    for answer in ("Die Poststelle, die nicht zuständig ist, leitet weiter.",
                   "Als Beispiel: die Poststelle."):
        assert flow.apply_turn(state, {"conflicts": {field: "Poststelle"}}, answer, {},
                               {field: "Bürgerservice"}) == 0
        assert state["facts"]["owner"] == "Bürgerservice"
        assert not state["conflicts"]


def test_manual_role_note_can_keep_its_full_qualification():
    for text in ("Die Poststelle ist nicht allein zuständig; wir klären die Abgrenzung noch.",
                 "Die Poststelle vertritt die Kämmerei, falls diese nicht besetzt ist.",
                 "Früher prüfte die Poststelle. Heute prüft die Kämmerei."):
        state = flow.initial()
        assert flow.apply(state, {"general.owner": text}, text, {"general.owner": "Prozessverantwortung"},
                          model=False) == 1
        assert state["facts"]["owner"] == text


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
    assert "Antwort speichern und weiter" in c.get(path).text
    assert "Antwort mit KI auswerten" not in c.get(path).text
    assert "Unveröffentlichten Entwurf anlegen</button>" not in c.get(path).text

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
    preview = c.get(path + "/vorschau.bpmn")
    assert preview.status_code == 200 and "attachment" in preview.headers["content-disposition"]
    assert ET.fromstring(preview.content).tag.endswith("definitions")
    image = c.get(path + "/vorschau.svg")
    assert image.status_code == 200 and image.headers["content-type"] == "image/svg+xml"
    assert ET.fromstring(image.content).tag.endswith("svg")
    assert "sandbox" in image.headers["content-security-policy"]
    assert reviewer.get(path + "/vorschau.bpmn").status_code == 404
    params = {"csrf": token, "version": 11}
    assert c.post(path + "/entwurf", data=params).status_code == 422
    saved = c.post(path + "/entwurf", data={**params, "acknowledge_gaps": "1"})
    assert saved.status_code == 303
    again = c.post(path + "/entwurf", data={**params, "acknowledge_gaps": "1"})
    assert again.headers["location"] == saved.headers["location"]
    article_id = int(urlsplit(saved.headers["location"]).path.rsplit("/", 1)[1])
    try:
        download_url = f"/wissen/artikel/{article_id}/prozess.bpmn"
        exported = c.get(download_url)
        assert exported.status_code == 200 and exported.content == preview.content
        assert login("wissen-outsider@example.org", "knowledge-test-123").get(download_url).status_code == 403
        with SessionLocal() as db:
            article = db.get(KnowledgeArticle, article_id)
            assert (article.kind, article.status, article.space_id) == ("process", "draft", space_id)
            assert "Schritt 2" in article.body_md and "Prozessverantwortung:** Offen" in article.body_md
            assert "Aktenzeichen an Sachbearbeitung" in article.body_md and "Offene Punkte" in article.body_md
            assert len(list(db.scalars(select(KnowledgeRevision).where(KnowledgeRevision.article_id == article_id)))) == 1
            row = db.get(KnowledgeInterview, row_id)
            assert row.finished and "Antrag" not in row.state_json
            article.body_md += " Geänderte Fassung."
            db.commit()
        assert c.get(download_url).status_code == 404  # Never expose stale/redacted content.
        assert c.get(download_url.replace(".bpmn", ".svg")).status_code == 404
    finally:
        with SessionLocal() as db:
            db.delete(db.get(KnowledgeProcessDiagram, article_id))
            db.delete(db.get(KnowledgeInterview, row_id))
            db.commit()


def test_explicit_ai_profile_can_extract_multiple_fields_and_denies_unauthorized_users(sample, monkeypatch):
    org_id, space_id, _, user_id, _, _ = sample
    settings(module_ai="1")
    with SessionLocal() as db:
        user = db.get(User, user_id)
        user.permissions += ",knowledge_ai,ai_chat"
        user.profile_data_enc = profiles.store({"job_title": "Sachbearbeitung Poststelle", "employee_number": "VERTRAULICH"})
        db.add(OrgRoleGrant(org_id=org_id, user_id=user_id, role="planner"))
        grant = KnowledgeGrant(resource_kind="space", resource_id=space_id, principal_kind="user",
                               principal_id=user_id, capability="ai", effect="allow")
        provider = AIProvider(name="Testprofil", model_id="gemma4:e4b", base_url="https://example.org/v1",
                              text_key_enc="fixture-mocked", active=True)
        db.add_all([grant, provider])
        db.flush()
        db.add(AITaskProfile(task="knowledge_interview", provider_id=provider.id, model_id="gemma4:e4b"))
        db.commit()
        provider_id = provider.id
    row_id = None
    try:
        c, token, path = start(space_id)
        assert "Wie möchtest du das Interview führen?" in c.get(path).text
        first_page = c.get(path).text
        assert "KI-Interview starten" in first_page
        assert 'value="ai">Antwort mit KI auswerten</button>' not in first_page
        assert 'id="include-role-context"' in first_page and "Sachbearbeitung Poststelle" in first_page
        role_signature = r'name="role_scope" value="([a-f0-9]{64})"'
        initial_roles = re.search(role_signature, first_page)[1]
        row_id = int(path.rsplit("/", 1)[1])

        denied_answers = (
            "Die Poststelle ist nicht verantwortlich.",
            "Die Poststelle, die hier nicht zuständig ist, leitet nur weiter.",
            "Als Beispiel: die Poststelle.",
        )

        async def mock_complete(provider, messages, **kwargs):
            assert provider.name == "Testprofil"
            assert kwargs["reasoning_effort"] == "low" and kwargs["max_tokens"] >= 2048
            context = json.loads(messages[1]["content"])
            assert context["titel"] == "Posteingang bearbeiten"
            assert "VERTRAULICH" not in messages[1]["content"] and "wissen-reader@" not in messages[1]["content"]
            if not context["antwort"]:
                assert context["rollenhinweise"]["stellenbezeichnung"] == "Sachbearbeitung Poststelle"
                assert context["rollenhinweise"]["bereichsrollen"] == ["Bereichsplanung"]
                return json.dumps({"next": {"field":"general.trigger", "question":"Wie landet ein Brief bei der Poststelle?"}})
            if context["antwort"] in denied_answers:
                return json.dumps({"evidence":{"general.owner":"Poststelle"},
                                   "next":{"field":"general.owner",
                                           "question":"Welche Stelle verantwortet den gesamten Prozess?"}})
            if context["antwort"] == "Ein unklarer zweiter Versuch.":
                return json.dumps({"evidence":{},
                                   "next":{"field":"general.trigger",
                                           "question":"Welches konkrete Ereignis löst diesen Ablauf aus?"}})
            if context["frage"] == "general.trigger":
                assert not context["bisher"] and "rollenhinweise" not in context
                return ('<|channel>thought\n{"evidence":{"general.owner":"Erfunden"}}<channel|>'
                        '{"evidence":{"general.trigger":"Der Brief geht ein.", "general.owner":"Die Poststelle"},'
                        '"conflicts":{},"next":{"field":"step.0.action","question":"Was macht die Poststelle zuerst mit dem Brief?"}}')
            assert context["frage"] == "step.0.action"
            assert context["bisher"]["general.owner"] == "Die Poststelle"
            return json.dumps({"evidence":{"step.0.action":"Brief registrieren"},
                               "conflicts":{"general.owner":"Bürgerservice"},
                               "next":{"field":"step.0.executor","question":"Wer registriert den Brief im Posteingang?"}})

        monkeypatch.setattr("app.ai_provider.complete", mock_complete)
        def submit(version, command, answer="", **options):
            data = {"csrf": token, "version": version, "command": command, "answer": answer}
            if command in {"ai", "ai_question"}:
                page = c.get(path).text
                for field in ("provider_scope", "role_scope"):
                    if match := re.search(r'name="' + field + r'" value="([a-f0-9]{64})"', page):
                        data[field] = match[1]
            return c.post(path + "/antwort", data={**data, **options})

        assert submit(1, "ai_question", provider_scope="").status_code == 409
        assert submit(1, "ai_question", include_role_context="1", role_scope="").status_code == 409
        with SessionLocal() as db:
            db.get(User, user_id).profile_data_enc = profiles.store({"job_title": "Neue Testposition"})
            db.commit()
        stale_roles = submit(1, "ai_question", include_role_context="1", role_scope=initial_roles)
        assert stale_roles.status_code == 409
        assert "Es wurde nichts an die KI gesendet" in stale_roles.text
        assert "Neue Testposition" in stale_roles.text and initial_roles not in stale_roles.text
        assert "checked" not in re.search(r'<input[^>]*id="include-role-context"[^>]*>', stale_roles.text)[0]
        with SessionLocal() as db:
            assert db.get(KnowledgeInterview, row_id).version == 1
            db.get(User, user_id).profile_data_enc = profiles.store(
                {"job_title": "Sachbearbeitung Poststelle", "employee_number": "VERTRAULICH"})
            db.commit()
        assert submit(1, "ai_question", include_role_context="1").status_code == 303
        next_page = c.get(path).text
        assert "Wie landet ein Brief bei der Poststelle?" in next_page
        assert "checked" not in re.search(r'<input[^>]*id="include-role-context"[^>]*>', next_page)[0]
        with SessionLocal() as db:
            before = db.get(KnowledgeInterview, row_id).state_json
        # A local quota response must leave the interview form usable without
        # making another model call or saving the submitted answer.
        with monkeypatch.context() as limited:
            limited.setitem(main._attempts, f"wissen-interview-ai:{user_id}", [monotonic()] * 10)
            async def no_call(*args, **kwargs):
                raise AssertionError("The model must not be called after the local quota is reached.")
            limited.setattr(ai_provider, "complete", no_call)
            text = "Dieser Antwortentwurf bleibt trotz KI-Pause erhalten."
            throttled = submit(2, "ai", text)
            assert throttled.status_code == 429
            assert throttled.headers["cache-control"] == "no-store, private"
            assert text + "</textarea>" in throttled.text
            assert "Diese Antwort ohne KI speichern" in throttled.text
            with SessionLocal() as db:
                row = db.get(KnowledgeInterview, row_id)
                assert row.version == 2 and row.state_json == before
        stale_scope = re.search(r'name="provider_scope" value="([a-f0-9]{64})"', c.get(path).text)[1]
        with SessionLocal() as db:
            profile = db.get(AITaskProfile, "knowledge_interview")
            profile.model_id = "fixture-after-change"
            db.commit()
        preserved = "Antwort bleibt nach dem Modellwechsel ungesendet."
        rejected = submit(2, "ai", preserved, provider_scope=stale_scope)
        assert rejected.status_code == 409 and rejected.headers["cache-control"] == "no-store, private"
        assert preserved + "</textarea>" in rejected.text
        assert "Es wurde nichts an die KI gesendet." in rejected.text and "Testprofil" in rejected.text
        assert "Diese Antwort ohne KI speichern" in rejected.text
        assert stale_scope not in rejected.text and "fixture-mocked" not in rejected.text
        with SessionLocal() as db:
            row = db.get(KnowledgeInterview, row_id)
            assert row.version == 2 and row.state_json == before
            db.get(AITaskProfile, "knowledge_interview").model_id = "gemma4:e4b"
            db.commit()
        for answer in denied_answers:
            unrelated = submit(2, "ai", answer)
            assert unrelated.status_code == 422 and unrelated.headers["cache-control"] == "no-store, private"
            assert answer + "</textarea>" in unrelated.text
            assert "Wie landet ein Brief bei der Poststelle?" in unrelated.text
            assert "Welche Stelle verantwortet den gesamten Prozess?" not in unrelated.text
            assert "KI-Auswertung erneut versuchen" in unrelated.text
        followup = submit(2, "ai", "Ein unklarer zweiter Versuch.")
        assert followup.status_code == 422
        assert "Welches konkrete Ereignis löst diesen Ablauf aus?" in followup.text
        assert "Ein unklarer zweiter Versuch.</textarea>" in followup.text
        assert "Diese Antwort ohne KI speichern" in followup.text
        with SessionLocal() as db:
            row = db.get(KnowledgeInterview, row_id)
            assert row.version == 2 and row.state_json == before
        assert submit(2, "ai", "Der Brief geht ein. Die Poststelle verantwortet den Prozess.").status_code == 303
        assert "Was macht die Poststelle zuerst mit dem Brief?" in c.get(path).text
        assert "Erfunden" not in c.get(path).text
        assert submit(3, "ai", "Brief registrieren. Die Gesamtverantwortung liegt beim Bürgerservice.").status_code == 303
        html = c.get(path).text
        assert "Welche Angabe trifft auf den beschriebenen Ablauf zu?" in html
        assert "Bürgerservice" in html
        assert "Widersprüchlich – offen" in c.get(path + "?view=review").text
        assert submit(4, "use_proposed").status_code == 303
        assert "Wer registriert den Brief im Posteingang?" in c.get(path).text
        with SessionLocal() as db:
            row = db.get(KnowledgeInterview, row_id)
            assert json.loads(row.state_json)["facts"]["owner"] == "Bürgerservice"
            db.delete(db.get(AITaskProfile, "knowledge_interview"))
            db.commit()
        private_text = "Antwort bleibt im Eingabefeld. " * 22
        revoked = submit(5, "ai", private_text)
        assert revoked.status_code == 403
        assert private_text.strip() + "</textarea>" in revoked.text
        assert "Antwort ohne KI speichern" in revoked.text
        assert 'maxlength="2400"' in revoked.text
        long_manual = submit(5, "manual", private_text)
        assert long_manual.status_code == 422 and "höchstens 500 Zeichen" in long_manual.text
        assert submit(5, "manual", "Muster-Sachbearbeitung prüft den Vorgang.").status_code == 303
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
            for grant in db.scalars(select(OrgRoleGrant).where(OrgRoleGrant.user_id == user_id)):
                db.delete(grant)
            db.commit()


def test_stale_tab_keeps_answer_outside_the_new_question_without_saving_it(sample, monkeypatch):
    _, space_id, _, _, _, _ = sample
    client, csrf, path = start(space_id)
    row_id = int(path.rsplit("/", 1)[1])
    try:
        monkeypatch.setattr(ai_provider, "complete", lambda *a, **k: pytest.fail("stale answer sent to model"))
        data = {"csrf": csrf, "version": 1, "command": "manual"}
        assert client.post(path + "/antwort", data={**data, "answer": "Ein neuer Antrag geht ein."}).status_code == 303
        stale = "Eingabe <Beispiel> aus dem zweiten Tab."
        response = client.post(path + "/antwort", data={**data, "answer": stale})
        assert response.status_code == 409
        assert response.headers["cache-control"] == "no-store, private"
        assert re.search(r'<textarea[^>]*id="interview-recovered-answer"[^>]*readonly[^>]*>'
                         r'Eingabe &lt;Beispiel&gt; aus dem zweiten Tab\.</textarea>', response.text)
        recovered = re.search(r'<textarea[^>]*id="interview-recovered-answer"[^>]*>', response.text)
        assert recovered and 'name=' not in recovered[0]
        assert re.search(r'<textarea[^>]*name="answer"[^>]*></textarea>', response.text)
        assert "Welche Rolle trägt die Gesamtverantwortung" in response.text
        with SessionLocal() as db:
            row = db.get(KnowledgeInterview, row_id)
            assert row.version == 2 and stale not in row.state_json
            row.finished = True
            db.commit()
        finished = client.post(path + "/antwort", data={**data, "answer": stale})
        assert finished.status_code == 409 and "aus dem zweiten Tab" not in finished.text
    finally:
        with SessionLocal() as db:
            db.delete(db.get(KnowledgeInterview, row_id))
            db.commit()


@pytest.mark.parametrize("event, expected", [
    ("model_reassigned", 409),
    ("profile_removed_before_retry", 403),
    ("roles_changed_before_retry", 409),
    ("roles_changed_during_result", 409),
    ("editing_revoked_after_timeout", 403),
    ("interview_advanced", 409),
])
def test_in_flight_interview_approval_changes_do_not_lose_authorized_input(sample, monkeypatch, event, expected):
    _, space_id, _, user_id, _, _ = sample
    settings(module_ai="1")
    with SessionLocal() as db:
        user = db.get(User, user_id)
        user.permissions += ",knowledge_ai,ai_chat"
        user.profile_data_enc = profiles.store({"job_title": "Bisherige Testposition"})
        provider = AIProvider(name="Erstes Testmodell", model_id="gemma4:e4b", base_url="https://example.org/v1",
                              text_key_enc="fixture-secret", active=True, timeout_seconds=18)
        next_provider = AIProvider(name="Neues Testmodell", model_id="gemma4:e2b",
                                   base_url="https://second.example.org/v1", text_key_enc="second-secret", active=True)
        db.add_all([provider, next_provider, KnowledgeGrant(resource_kind="space", resource_id=space_id,
                    principal_kind="user", principal_id=user_id, capability="ai", effect="allow")])
        db.flush()
        provider_ids = (provider.id, next_provider.id)
        db.add(AITaskProfile(task="knowledge_interview", provider_id=provider.id, model_id=provider.model_id))
        db.commit()
    row_id = None
    try:
        client, csrf, path = start(space_id)
        row_id = int(path.rsplit("/", 1)[1])
        form = client.get(path).text
        scope = re.search(r'name="provider_scope" value="([a-f0-9]{64})"', form)[1]
        roles = re.search(r'name="role_scope" value="([a-f0-9]{64})"', form)[1]
        with SessionLocal() as db:
            original = db.get(KnowledgeInterview, row_id).state_json
        submissions = []
        answer = "Der Musterantrag geht ein."

        async def change_while_answering(selected, messages, **options):
            submissions.append(selected.id)
            assert selected.id == provider_ids[0]
            assert json.loads(messages[-1]["content"])["antwort"] == answer
            with SessionLocal() as db:
                profile = db.get(AITaskProfile, "knowledge_interview")
                if event == "model_reassigned":
                    profile.provider_id, profile.model_id = provider_ids[1], "gemma4:e2b"
                elif event == "profile_removed_before_retry":
                    db.delete(profile)
                elif event.startswith("roles_changed"):
                    db.get(User, user_id).profile_data_enc = profiles.store({"job_title": "Geänderte Testposition"})
                elif event == "interview_advanced":
                    row = db.get(KnowledgeInterview, row_id)
                    state = json.loads(row.state_json)
                    state["facts"]["trigger"] = "Die andere Sitzung hat bereits geantwortet."
                    row.state_json = json.dumps(state)
                    row.version = 2
                else:
                    db.get(User, user_id).permissions = "knowledge_read,knowledge_ai,ai_chat"
                db.commit()
            if event in {"profile_removed_before_retry", "roles_changed_before_retry"}:
                raise ai_provider.AIUnsupportedReasoning()
            if event == "editing_revoked_after_timeout":
                raise TimeoutError
            return '{"evidence":{"general.trigger":"Der Musterantrag geht ein."}}'

        monkeypatch.setattr(ai_provider, "complete", change_while_answering)
        response = client.post(path + "/antwort", data={"csrf": csrf, "version": 1, "command": "ai",
                               "answer": answer, "provider_scope": scope, "role_scope": roles, "include_role_context": "1"})
        assert response.status_code == expected
        assert submissions == [provider_ids[0]]
        with SessionLocal() as db:
            row = db.get(KnowledgeInterview, row_id)
            if event == "interview_advanced":
                assert row.version == 2 and answer not in row.state_json
                assert json.loads(row.state_json)["facts"]["trigger"] == "Die andere Sitzung hat bereits geantwortet."
            else:
                assert row.version == 1 and row.state_json == original
        if event == "interview_advanced":
            assert response.headers["cache-control"] == "no-store, private"
            assert 'id="interview-recovered-answer"' in response.text and answer + "</textarea>" in response.text
            assert re.search(r'<textarea[^>]*name="answer"[^>]*></textarea>', response.text)
            assert "Welche Rolle trägt die Gesamtverantwortung" in response.text
        elif event == "editing_revoked_after_timeout":
            assert answer not in response.text and "Neues Testmodell" not in response.text
        else:
            assert response.headers["cache-control"] == "no-store, private"
            assert answer + "</textarea>" in response.text
            assert "während deiner Anfrage geändert" in response.text
            assert "Es wurde nichts an die KI gesendet" not in response.text
            assert "fixture-secret" not in response.text and "second-secret" not in response.text
            if event == "model_reassigned":
                assert "Neues Testmodell" in response.text
                assert scope not in response.text
                assert "Diese Antwort ohne KI speichern" in response.text
                checkbox = re.search(r'<input[^>]*id="include-role-context"[^>]*>', response.text)
                assert checkbox and "checked" not in checkbox[0]
            elif event.startswith("roles_changed"):
                assert "Geänderte Testposition" in response.text and roles not in response.text
                assert "Rollenhinweise wurden während deiner Anfrage geändert" in response.text
                checkbox = re.search(r'<input[^>]*id="include-role-context"[^>]*>', response.text)
                assert checkbox and "checked" not in checkbox[0]
                assert "Diese Antwort ohne KI speichern" in response.text
            else:
                assert 'name="command" value="ai"' not in response.text
                assert "Antwort ohne KI speichern" in response.text
            assert client.post(path + "/antwort", data={
                "csrf": csrf, "version": 1, "command": "manual", "answer": answer,
            }).status_code == 303
            assert submissions == [provider_ids[0]]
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
            for provider_id in provider_ids:
                db.delete(db.get(AIProvider, provider_id))
            db.commit()


def test_gemma_parser_rejects_thought_without_final_and_locked_or_unrelated_questions():
    assert flow.gemma4("google/gemma-4-26B-A4B-it")
    assert flow.gemma4("gemma4:e2b") and not flow.gemma4("gemma-3-4b")
    assert flow.parse('<|channel>thought\n{"general.owner":"Nur Gedanke"}') == {}
    assert flow.parse('<think>{"general.owner":"Nur Gedanke"}</think>') == {}
    assert flow.parse('<|channel>thought\nGedanke<channel|><|channel>final\n{"evidence":{}}<channel|>') == {"evidence": {}}
    state = flow.initial()
    allowed = flow.question_candidates(state, flow.next_question(state))
    assert not flow.set_agent_question(state, {"next":{"field":"step.1.executor","question":"Wer führt den Schritt durch?"}}, allowed)
    assert not flow.set_agent_question(state, {"next":{"field":"general.owner","question":"Wie lautet dein Passwort?"}}, allowed)
    assert flow.set_agent_question(state, {"next":{"field":"general.owner","question":"Wer verantwortet diesen Prozess?"}}, allowed)
    assert flow.next_question(state)["id"] == "general.owner"


def test_only_interview_callers_request_reasoning_and_only_final_text_is_returned(monkeypatch):
    from types import SimpleNamespace
    sent = []
    async def request(provider, operation, key, *, payload, timeout_seconds=None):
        sent.append(payload)
        return {"choices":[{"finish_reason":"stop","message":{"reasoning":"privates Denken","content":"{}"}}]}
    monkeypatch.setattr(ai_provider, "_request", request)
    provider = SimpleNamespace(model_id="gemma4:e4b", text_key_enc="fixture")
    assert asyncio.run(ai_provider.complete(provider, [], **flow.request_options(provider.model_id))) == "{}"
    assert asyncio.run(ai_provider.complete(provider, [])) == "{}"
    assert sent[0]["reasoning_effort"] == "low" and "reasoning_effort" not in sent[1]


def test_switch_to_ai_keeps_unsaved_manual_text_without_model_request(sample, monkeypatch):
    _, space_id, _, user_id, _, _ = sample
    settings(module_ai="1")
    with SessionLocal() as db:
        user = db.get(User, user_id)
        user.permissions += ",knowledge_ai,ai_chat"
        provider = AIProvider(name="Testprofil", model_id="gemma4:e4b", base_url="https://example.org/v1",
                              text_key_enc="fixture-mocked", active=True)
        db.add_all([provider, KnowledgeGrant(resource_kind="space", resource_id=space_id, principal_kind="user",
                                             principal_id=user_id, capability="ai", effect="allow")])
        db.flush()
        db.add(AITaskProfile(task="knowledge_interview", provider_id=provider.id, model_id="gemma4:e4b"))
        db.commit()
        provider_id = provider.id
    row_id = None
    calls = []

    async def complete(provider, messages, **options):
        calls.append(json.loads(messages[1]["content"]))
        return json.dumps({"next": {"field":"general.trigger", "question":"Was startet den Vorgang?"}})

    monkeypatch.setattr("app.ai_provider.complete", complete)
    try:
        c, token, path = start(space_id)
        row_id = int(path.rsplit("/", 1)[1])
        endpoint = path + "/antwort"
        assert c.post(endpoint, data={"csrf":token,"version":1,"command":"manual_mode"}).status_code == 303
        page = c.get(path).text
        fields = {key: re.search(r'name="' + key + r'" value="([a-f0-9]{64})"', page)[1]
                  for key in ("provider_scope","role_scope")}
        data = {"csrf":token,"version":2,"command":"ai_question", **fields}
        text = "  Der Eingang eines Antrags löst die Prüfung aus.  "
        refused = c.post(endpoint, data={**data,"answer":text})
        assert refused.status_code == 409 and text in refused.text
        assert "Es wurde nichts an die KI gesendet" in refused.text
        assert not calls
        with SessionLocal() as db:
            row = db.get(KnowledgeInterview, row_id)
            assert row.version == 2 and not json.loads(row.state_json)["facts"]
        assert c.post(endpoint, data={**data,"answer":""}).status_code == 303
        assert len(calls) == 1 and calls[0]["antwort"] == ""
        assert "Was startet den Vorgang?" in c.get(path).text
    finally:
        with SessionLocal() as db:
            if row_id is not None and (row := db.get(KnowledgeInterview,row_id)):
                db.delete(row)
            db.execute(delete(AITaskProfile).where(AITaskProfile.provider_id == provider_id))
            db.delete(db.get(AIProvider,provider_id))
            db.commit()
        settings(module_ai="0")
