"""Private, resumable in-app interviews that feed the existing draft workflow."""
import asyncio
import hmac
import json
from time import monotonic

from fastapi import Depends, Form, HTTPException, Request
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from . import ai_provider, knowledge as km, knowledge_decisions as decisions, knowledge_interview as interview
from .config import settings
from .db import User, utcnow
from .knowledge_interview_access import interview_provider_status
from .knowledge_interview_context import role_context
from .knowledge_models import KnowledgeInterview, KnowledgeProcessDiagram, KnowledgeSpace
from .main import app, check_csrf, current_user, flash, get_db, rate_limit, redirect, render
from .routes_knowledge import (_article, _reader, _require_text, _space, bpmn_response,
                              bpmn_svg_response, create_draft, diagram_digest)

def _owned(db, user, interview_id):
    _reader(user, db)
    row = db.get(KnowledgeInterview, interview_id)
    if row is None or row.owner_id != user.id:
        raise HTTPException(404)
    return row, _space(db, user, row.space_id, "edit")


def _url(row):
    return f"/wissen/interviews/{row.id}"


def _page(request, db, user, row, space, *, answer="", error="", code=200,
          decision_after=-1, decision_values=None, decision_error="", view="interview", ai_error=False,
          clarification="", confirm_provider=False, provider_changed_in_flight=False,
          role_context_changed=False, recovered_answer=""):
    state = json.loads(row.state_json)
    status = interview_provider_status(db, user, space) if not row.finished else None
    provider = status.provider if status else None
    provider_scope = _provider_scope(row, user, provider) if provider else ""
    role_hints = role_context(db, user, space) if provider else {}
    if confirm_provider or provider_changed_in_flight:
        if provider_changed_in_flight:
            error = ("Die Modellzuweisung oder KI-Freigabe wurde während deiner Anfrage geändert. "
                     "Das bisherige Modellergebnis wurde nicht übernommen. ")
        else:
            error = "Die Modellzuweisung dieser Seite ist nicht mehr aktuell. Es wurde nichts an die KI gesendet. "
        if provider:
            error += f"Der aktuelle Anbieter ist „{provider.name}“. Wähle die KI-Aktion bewusst erneut oder fahre ohne KI fort."
        else:
            error += "Fahre ohne KI fort."
    preview, question, gaps = "", None, []
    if not row.finished:
        preview = interview.markdown(state)
        question, gaps = interview.next_question(state), interview.gaps(state)
        if question and clarification:
            # This validated same-field question is for the response only.
            question = {**question, "question": clarification, "agent": True}
    step_action = ""
    if question and question["id"].startswith("step."):
        step_action = state["steps"][int(question["id"].split(".")[1])].get("action", "")
    decision_steps = decisions.available_steps(state) if not row.finished else {}
    selected_after = decision_after if decision_after in decision_steps else next(iter(decision_steps), -1)
    model_decisions = decisions.effective(state) if decision_steps else {}
    response = render(request, "knowledge_interview.html", user, space=space, item=row, state=state,
                      question=question, gaps=gaps, preview=km.render_markdown(preview),
                      can_draft=interview.has_process(state), may_add_step=len(state["steps"]) < interview.MAX_STEPS,
                      provider_name=provider.name if provider else "",
                      provider_scope=provider_scope,
                      gemma_thinking=bool(provider and interview.gemma4(provider.model_id)),
                      ai_status_code=status.code if status else "",
                      ai_status_message=status.message if status else "",
                      ai_admin_href=status.admin_href if status else None,
                      role_context=role_hints, role_scope=_role_scope(provider_scope, role_hints) if role_hints else "",
                      role_context_changed=role_context_changed,
                      ai_error=ai_error, manual_answer_limit=interview.MAX_FACT,
                      step_action=step_action, answer=answer, error=error, recovered_answer=recovered_answer,
                      decision_steps=decision_steps, selected_after=selected_after,
                      decision_values=decision_values or model_decisions.get(selected_after, {}),
                      decision_hint=state.get("decision_hints", {}).get(str(selected_after), ""),
                      model_decisions=model_decisions, decision_error=decision_error,
                      continuations=decisions.continuations(state) if decision_steps else {},
                      review_view=view == "review",
                      answer_mode=("ai" if provider and state.get("answer_mode", "ai" if state.get("agent_next") else "manual") == "ai"
                                   else "manual"))
    response.status_code = code
    response.headers["Cache-Control"] = "no-store, private"
    return response


class _InterviewChanged(HTTPException):
    def __init__(self):
        super().__init__(409, "Das Interview wurde inzwischen geändert oder abgeschlossen.")


def _answer_conflict(request, db, user, row, space, answer):
    # Recover only inside a still-editable interview. Keep the older answer
    # outside every form so the newest question cannot inherit it by accident.
    if row.finished or not 1 <= len(answer) <= interview.MAX_ANSWER or not answer.strip():
        raise _InterviewChanged()
    return _page(request, db, user, row, space, code=409, recovered_answer=answer,
                 error="Das Interview wurde inzwischen in einem anderen Tab oder auf einem anderen Gerät geändert. "
                       "Du siehst unten den aktuellen Stand. Deine Antwort wurde nicht übernommen.")


def _advance(db, row, version, **fields):
    updated = db.execute(update(KnowledgeInterview).where(
        KnowledgeInterview.id == row.id, KnowledgeInterview.version == version,
        KnowledgeInterview.finished.is_(False)
    ).values(version=version + 1, updated_at=utcnow(), **fields))
    if updated.rowcount != 1:
        db.rollback()
        raise _InterviewChanged()


@app.get("/wissen/interviews")
def list_interviews(request: Request, space_id: int = 0, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    _reader(user, db)
    spaces = [space for space in db.scalars(select(KnowledgeSpace).order_by(KnowledgeSpace.title))
              if km.allowed(db, user, space, "edit")]
    by_id = {space.id: space for space in spaces}
    if space_id:
        _space(db, user, space_id, "edit")
    rows = (list(db.scalars(select(KnowledgeInterview).where(
        KnowledgeInterview.owner_id == user.id,
        KnowledgeInterview.space_id.in_([space_id] if space_id else by_id.keys()),
    ).order_by(KnowledgeInterview.updated_at.desc()).limit(50))) if by_id else [])
    response = render(request, "knowledge_interviews.html", user, spaces=spaces,
                      rows=rows, selected=space_id, by_id=by_id)
    response.headers["Cache-Control"] = "no-store, private"
    return response


@app.post("/wissen/interviews", dependencies=[Depends(check_csrf)])
def start_interview(request: Request, space_id: int = Form(...), title: str = Form(...),
                    user: User = Depends(current_user), db: Session = Depends(get_db)):
    _reader(user, db)
    space = _space(db, user, space_id, "edit")
    rate_limit(request, "wissen-interview-start", limit=12, window=60, key=str(user.id))
    title, _ = _require_text(title)
    row = KnowledgeInterview(space_id=space.id, owner_id=user.id, title=title,
                             state_json=json.dumps(interview.initial()))
    db.add(row)
    db.commit()
    return redirect(_url(row))


@app.get("/wissen/interviews/{interview_id:int}")
def show_interview(request: Request, interview_id: int, decision_after: int = -1, view: str = "interview",
                   user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    row, space = _owned(db, user, interview_id)
    return _page(request, db, user, row, space, decision_after=decision_after,
                 view="review" if decision_after >= 0 else view)


def _provider_identity(provider):
    return (provider.id, provider.name, provider.model_id, provider.base_url,
            provider.text_key_enc, provider.allow_private)


def _provider_scope(row, user, provider):
    # The person approves a destination as it was shown in this exact form.
    # Only an opaque signature is rendered, never endpoint or credentials.
    payload = json.dumps([
        "takt-knowledge-interview-provider.v1", row.id, row.version, user.id,
        _provider_identity(provider),
    ], ensure_ascii=False, separators=(",", ":")).encode()
    return hmac.digest(settings.secret_key.encode(), payload, "sha256").hex()


def _role_scope(provider_scope, hints):
    payload = json.dumps(["takt-knowledge-interview-roles.v1", provider_scope, hints],
                         ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hmac.digest(settings.secret_key.encode(), payload, "sha256").hex()


def _matches_scope(submitted, expected):
    return len(submitted) == len(expected) and submitted.isascii() and hmac.compare_digest(submitted, expected)


class _ProviderApprovalChanged(HTTPException):
    """The form is still editable, but its original KI approval is stale."""


class _RoleContextChanged(Exception):
    """Approved optional role hints changed after dispatch."""


def _failure_message(exc):
    kind = ai_provider.failure_kind(exc)
    if kind == "timeout":
        return ("Das Modell hat nicht rechtzeitig geantwortet. Versuche es erneut, nachdem das Modell "
                "gestartet ist, oder sende einen kürzeren Abschnitt.")
    if kind == "blocked":
        return "Der Modellanbieter hat die Antwort verweigert oder gefiltert. Deine Eingabe wurde nicht ausgewertet; du kannst sie manuell übernehmen."
    if kind == "unexpected_tool":
        return "Das Modell hat einen Werkzeugaufruf statt einer Interviewantwort geliefert. Prüfe das zugewiesene Interviewmodell oder übernimm die Antwort manuell."
    if kind == "truncated":
        return "Das Modell hat seine Ausgabe abgebrochen, bevor die fertige Antwort vorlag. Versuche einen kürzeren Abschnitt."
    if kind == "context_limit":
        return "Das Modell meldet ein Kontextlimit. Versuche einen kürzeren Abschnitt oder prüfe das Kontextfenster des Modells."
    if kind == "unavailable":
        return "TAKT konnte den Modellanbieter nicht erreichen. Prüfe, ob er läuft und vom Portal aus erreichbar ist."
    if isinstance(exc, ai_provider.AIProviderHTTPError):
        code = exc.status_code
        if kind == "access":
            return f"Der Modellanbieter verweigert den Zugriff (HTTP {code}). Prüfe den API-Zugang und die Modellfreigabe."
        if kind == "not_found":
            return "Der Modellanbieter findet das Modell oder den API-Pfad nicht (HTTP 404). Prüfe beides in der KI-Konfiguration."
        if kind == "rate_limit":
            return "Der Modellanbieter hat sein Anfragelimit erreicht (HTTP 429). Warte kurz und versuche es erneut."
        if kind == "request_format":
            return f"Der Modellanbieter lehnt das Anfrageformat ab (HTTP {code}). Prüfe Modell und OpenAI-kompatiblen API-Endpunkt."
        return f"Der Modellanbieter meldet HTTP {code}. Prüfe seinen Status und versuche es erneut."
    return "TAKT hat keine nutzbare Antwort vom Modellanbieter erhalten. Prüfe den Provider mit dem Test in der KI-Konfiguration."


async def _complete_turn(provider, messages, refresh_provider):
    options = interview.request_options(provider.model_id)
    gemma = interview.gemma4(provider.model_id)
    # A cold local Gemma may need more time than a normal chat request.
    # Respect the configured timeout and cap the entire turn including retry.
    budget = min(120 if gemma else options["timeout_seconds"],
                 max(5, provider.timeout_seconds or options["timeout_seconds"]))
    deadline = monotonic() + budget

    async def once(target, call_options):
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError
        return await asyncio.wait_for(ai_provider.complete(
            target, messages, **{**call_options, "timeout_seconds": max(5, int(remaining))},
        ), timeout=remaining)

    try:
        return await once(provider, options), False
    except ai_provider.AIUnsupportedReasoning:
        if "reasoning_effort" not in options:
            raise
        # Same approved model and endpoint, same data; do not silently select
        # another provider and do not retry an ambiguous 400/422.
        options.pop("reasoning_effort")
        return await once(refresh_provider(), options), True
    except ai_provider.AIOutputTruncated:
        if not gemma or options["max_tokens"] >= 4096 or deadline - monotonic() < 12:
            raise
        options["max_tokens"] = 4096
        return await once(refresh_provider(), options), False


@app.post("/wissen/interviews/{interview_id:int}/antwort", dependencies=[Depends(check_csrf)])
async def answer_interview(request: Request, interview_id: int, version: int = Form(...),
                           command: str = Form(...), answer: str = Form(""),
                           include_role_context: bool = Form(False), provider_scope: str = Form(""),
                           role_scope: str = Form(""),
                           user: User = Depends(current_user), db: Session = Depends(get_db)):
    row, space = _owned(db, user, interview_id)
    if row.version != version or row.finished:
        return _answer_conflict(request, db, user, row, space, answer)
    state = json.loads(row.state_json)
    question = interview.next_question(state)
    if command == "ai_question" and state.get("answer_mode") == "manual" and answer.strip():
        return _page(request, db, user, row, space, answer=answer[:interview.MAX_ANSWER], code=409,
                     error="Deine Antwort ist noch nicht gespeichert. Speichere sie ohne KI oder leere das Feld vor dem Wechsel. Es wurde nichts an die KI gesendet.")
    if command in {"add_step", "close_steps"}:
        if not question or question["id"] != "steps_closed":
            raise HTTPException(409, "Bitte beantworte zuerst die aktuelle Frage.")
        if command == "add_step" and len(state["steps"]) < interview.MAX_STEPS:
            state["steps"].append({})
        elif command == "close_steps":
            state["steps_closed"] = True
        else:
            raise HTTPException(422, "Die maximale Anzahl an Schritten ist erreicht.")
    elif command in {"keep_previous", "use_proposed"}:
        if not question or not interview.resolve(state, question["id"], command == "use_proposed"):
            raise HTTPException(409, "Es gibt an dieser Stelle keinen offenen Widerspruch.")
    elif command == "manual_mode":
        state["answer_mode"] = "manual"
        state.pop("agent_next", None)
    elif command == "revisit":
        state["deferred"].clear()
    elif command == "skip" and question:
        state["deferred"].append(question["id"])
        state.pop("agent_next", None)
    elif (command in {"manual", "ai", "ai_question"} and question and question["id"] != "steps_closed"
          and "previous" not in question):
        answer = answer.strip()
        if command == "manual" and not 1 <= len(answer) <= interview.MAX_FACT:
            return _page(request, db, user, row, space, answer=answer[:interview.MAX_ANSWER], code=422,
                         error="Gib zum manuellen Speichern eine Antwort mit höchstens 500 Zeichen ein.")
        if command == "ai" and not 1 <= len(answer) <= interview.MAX_ANSWER:
            return _page(request, db, user, row, space, code=422,
                         error="Gib bitte eine Antwort mit höchstens 2.400 Zeichen ein.")
        if command in {"ai", "ai_question"}:
            status = interview_provider_status(db, user, space)
            provider = status.provider
            if provider is None:
                return _page(request, db, user, row, space, answer=answer, code=403,
                             ai_error=command, error=status.message)
            expected = _provider_scope(row, user, provider)
            if not _matches_scope(provider_scope, expected):
                return _page(request, db, user, row, space, answer=answer, code=409, ai_error=command,
                             confirm_provider=True)
            approved_roles = role_context(db, user, space) if include_role_context else None
            if include_role_context and (
                not approved_roles or not _matches_scope(role_scope, _role_scope(expected, approved_roles))
            ):
                return _page(request, db, user, row, space, answer=answer, code=409, ai_error=command,
                             role_context_changed=True,
                             error="Die Rollenhinweise dieser Seite sind nicht mehr aktuell bestätigt. "
                                   "Es wurde nichts an die KI gesendet. Wähle die Hinweise erneut aus oder fahre ohne sie fort.")
            try:
                rate_limit(request, "wissen-interview-ai", limit=10, window=60, key=str(user.id))
            except HTTPException as exc:
                if exc.status_code != 429:
                    raise
                return _page(request, db, user, row, space, answer=answer, code=429, ai_error=command,
                             error="Zu viele KI-Anfragen in kurzer Zeit. Warte kurz oder fahre jetzt ohne KI fort.")
            allowed, filled = interview.model_context(state, question)
            candidates = interview.question_candidates(state, question)
            identity = _provider_identity(provider)
            # Only this interview, bounded stage context, and no tools.
            model_data = {"titel": row.title, "frage": question["id"], "bisher": filled,
                          "antwort": answer if command == "ai" else "", "fragefelder": candidates}
            if approved_roles:
                model_data["rollenhinweise"] = approved_roles
            state.pop("include_role_context", None)  # Legacy flags do not authorize a new request.
            model_input = json.dumps(model_data, ensure_ascii=False)
            def current_interview():
                row, space = _owned(db, user, interview_id)
                if row.finished or row.version != version:
                    raise _InterviewChanged()
                return row, space

            def current():
                row, space = current_interview()
                approved = interview_provider_status(db, user, space).provider
                if approved is None:
                    raise _ProviderApprovalChanged(403)
                if _provider_identity(approved) != identity:
                    raise _ProviderApprovalChanged(409)
                if approved_roles is not None and role_context(db, user, space) != approved_roles:
                    raise _RoleContextChanged()
                return row, space, approved

            def refresh_provider():
                _, _, approved = current()
                db.rollback()
                return approved

            db.rollback()
            failure = None
            try:
                try:
                    raw, compatible = await _complete_turn(provider, [
                        {"role": "system", "content": interview.prompt(allowed)},
                        {"role": "user", "content": model_input},
                    ], refresh_provider)
                except (ai_provider.AIProviderError, TimeoutError) as exc:
                    failure = exc
                row, space, _ = current()
            except _InterviewChanged:
                row, space = _owned(db, user, interview_id)
                return _answer_conflict(request, db, user, row, space, answer)
            except _ProviderApprovalChanged as exc:
                # Do not catch a revoked interview ACL or concurrent advance.
                # Only echo text in the same still-authorized form.
                row, space = current_interview()
                return _page(request, db, user, row, space, answer=answer, code=exc.status_code,
                             ai_error=command, provider_changed_in_flight=True)
            except _RoleContextChanged:
                row, space = current_interview()
                return _page(request, db, user, row, space, answer=answer, code=409, ai_error=command,
                             role_context_changed=True,
                             error="Die Rollenhinweise wurden während deiner Anfrage geändert. "
                                   "TAKT hat kein Modellergebnis übernommen und nichts erneut gesendet. "
                                   "Wähle die Hinweise erneut aus oder fahre ohne sie fort.")
            if failure is not None:
                return _page(request, db, user, row, space, answer=answer, code=503, ai_error=command,
                             error=_failure_message(failure))
            result = interview.parse(raw)
            if not result:
                return _page(request, db, user, row, space, answer=answer, code=502, ai_error=command,
                             error="Das Modell hat keine nutzbare strukturierte Endantwort geliefert. Versuche es erneut oder fahre ohne KI fort.")
            applied = interview.apply_turn(state, result, answer, allowed, filled) if command == "ai" else 0
            if command == "ai" and interview.add_decision_hint(state, result, answer, question):
                applied += 1
            next_selected = interview.set_agent_question(state, result, candidates)
            if command == "ai" and not applied:
                # An unrelated next question is not evidence that the current
                # answer was understood. Neither the answer nor the model's
                # proposed next step should mutate this interview in this case.
                followup = state.get("agent_next", {})
                clarify_here = next_selected and followup.get("field") == question["id"]
                return _page(request, db, user, row, space, answer=answer, code=422, ai_error="ai",
                             clarification=followup["question"] if clarify_here else "",
                             error=("Die KI braucht eine genauere Angabe zu dieser Frage." if clarify_here else
                                    "Die KI konnte keine eindeutige Angabe übernehmen. Präzisiere deine Antwort oder übernimm sie ohne KI."))
            if applied or next_selected:
                state["answer_mode"] = "ai"
                if compatible:
                    flash(request, "Das Modell wurde ohne zusätzliche Thinking-Vorgabe angefragt, weil der Anbieter sie nicht unterstützt.")
        else:
            state.pop("agent_next", None)
            state["answer_mode"] = "manual"
            allowed = {question["id"]: question["label"]}
            applied = interview.apply(state, {question["id"]: answer}, answer, allowed, model=False)
            next_selected = False
        if not applied and not next_selected:
            return _page(request, db, user, row, space, answer=answer, code=422,
                         error="Keine eindeutige Angabe übernommen. Formuliere konkreter oder markiere den Punkt als offen.")
    else:
        raise HTTPException(422, "Diese Aktion passt nicht zum aktuellen Interviewschritt.")
    try:
        _advance(db, row, version, state_json=json.dumps(state, ensure_ascii=False))
    except _InterviewChanged:
        row, space = _owned(db, user, interview_id)
        return _answer_conflict(request, db, user, row, space, answer)
    db.commit()
    return redirect(_url(row))


@app.post("/wissen/interviews/{interview_id:int}/entscheidung", dependencies=[Depends(check_csrf)])
def save_decision(request: Request, interview_id: int, version: int = Form(...),
                  anchor: int = Form(...), command: str = Form("save"), question: str = Form(""),
                  label_a: str = Form(""), target_a: str = Form(""),
                  label_b: str = Form(""), target_b: str = Form(""),
                  user: User = Depends(current_user), db: Session = Depends(get_db)):
    row, space = _owned(db, user, interview_id)
    if row.finished or row.version != version:
        raise HTTPException(409, "Das Interview wurde inzwischen geändert oder abgeschlossen.")
    state = json.loads(row.state_json)
    key = str(anchor)
    if command == "save":
        try:
            choice = decisions.define(state, anchor, question, label_a, target_a, label_b, target_b)
        except ValueError as exc:
            values = {"question": question[:120], "paths": [{"label": label_a[:120], "target": target_a[:6]},
                                                             {"label": label_b[:120], "target": target_b[:6]}]}
            return _page(request, db, user, row, space, code=422, decision_after=anchor,
                         decision_values=values, decision_error=str(exc), view="review")
        state.setdefault("decisions", {})[key] = choice
        state.setdefault("decision_hints", {}).pop(key, None)
        state.setdefault("continuations", {}).pop(key, None)
        flash(request, "Die bestätigte Entscheidung ist jetzt im BPMN-Modell enthalten.")
    elif command == "set_next":
        try:
            state.setdefault("continuations", {})[key] = decisions.define_next(state, anchor, target_a)
        except ValueError as exc:
            return _page(request, db, user, row, space, code=422, decision_after=anchor,
                         decision_error=str(exc), view="review")
        flash(request, "Der Folgeschritt ist bestätigt.")
    elif command == "remove_next" and key in state.get("continuations", {}):
        state["continuations"].pop(key)
    elif command == "remove" and key in state.get("decisions", {}):
        state["decisions"].pop(key)
    elif command == "dismiss_hint" and key in state.get("decision_hints", {}):
        state["decision_hints"].pop(key)
        state.setdefault("dismissed_decision_hints", []).append(key)
    else:
        raise HTTPException(422, "Unbekannte Aktion für diese Entscheidung.")
    _advance(db, row, version, state_json=json.dumps(state, ensure_ascii=False))
    db.commit()
    return redirect(f"{_url(row)}?view=review&decision_after={anchor}#process-decisions")


def _preview_xml(db, user, interview_id):
    row, _ = _owned(db, user, interview_id)
    state = json.loads(row.state_json)
    if row.finished or not interview.has_process(state):
        raise HTTPException(404, "Keine BPMN-Vorschau verfügbar.")
    from .knowledge_bpmn import render_bpmn
    return render_bpmn(row.title, state)


@app.get("/wissen/interviews/{interview_id:int}/vorschau.bpmn")
def preview_bpmn(interview_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return bpmn_response(_preview_xml(db, user, interview_id), f"interview-{interview_id}-vorschau.bpmn")


@app.get("/wissen/interviews/{interview_id:int}/vorschau.svg")
def preview_svg(interview_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return bpmn_svg_response(_preview_xml(db, user, interview_id))


@app.post("/wissen/interviews/{interview_id:int}/entwurf", dependencies=[Depends(check_csrf)])
def draft_interview(request: Request, interview_id: int, version: int = Form(...),
                    acknowledge_gaps: bool = Form(False), user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    row, space = _owned(db, user, interview_id)
    if row.finished:
        if row.article_id:
            _article(db, user, row.article_id)
            return redirect(f"/wissen/artikel/{row.article_id}")
        raise HTTPException(409, "Dieses Interview ist bereits abgeschlossen.")
    state = json.loads(row.state_json)
    if not interview.has_process(state) or (interview.gaps(state) and not acknowledge_gaps):
        return _page(request, db, user, row, space, code=422, view="review",
                     error="Erfasse mindestens eine Tätigkeit und bestätige verbleibende Lücken.")
    title, body = _require_text(row.title, interview.markdown(state))
    _advance(db, row, version, finished=True, state_json=json.dumps(interview.initial()))
    draft = create_draft(db, user, space.id, title, "process", body, audit_action="interview_draft")
    from .knowledge_bpmn import render_bpmn
    db.add(KnowledgeProcessDiagram(article_id=draft.id, source_digest=diagram_digest(draft),
                                   bpmn_xml=render_bpmn(title, state)))
    row.article_id = draft.id
    db.commit()
    flash(request, "Prozessentwurf erstellt. Er bleibt bis zur fachlichen Freigabe unveröffentlicht.")
    return redirect(f"/wissen/artikel/{draft.id}")


@app.post("/wissen/interviews/{interview_id:int}/verwerfen", dependencies=[Depends(check_csrf)])
def discard_interview(interview_id: int, version: int = Form(...), user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    row, _ = _owned(db, user, interview_id)
    deleted = db.execute(delete(KnowledgeInterview).where(
        KnowledgeInterview.id == row.id, KnowledgeInterview.version == version,
        KnowledgeInterview.finished.is_(False)
    ))
    if deleted.rowcount != 1:
        raise HTTPException(409, "Dieses Interview wurde bereits geändert oder abgeschlossen.")
    db.commit()
    return redirect("/wissen/interviews")
