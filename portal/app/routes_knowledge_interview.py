"""Private, resumable in-app interviews that feed the existing draft workflow."""
import json

from fastapi import Depends, Form, HTTPException, Request
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from . import ai_provider, ai_task_routing, knowledge as km, knowledge_interview as interview
from .ai_models import AITaskProfile
from .db import User, utcnow
from .knowledge_models import KnowledgeInterview, KnowledgeSpace
from .main import app, check_csrf, current_user, enabled_modules, flash, get_db, rate_limit, redirect, render
from .routes_knowledge import _article, _reader, _require_text, _space, create_draft

PROFILE = "knowledge_interview"


def _owned(db, user, interview_id):
    _reader(user, db)
    row = db.get(KnowledgeInterview, interview_id)
    if row is None or row.owner_id != user.id:
        raise HTTPException(404)
    return row, _space(db, user, row.space_id, "edit")


def _provider(db, user, space):
    # This is a separate data flow: require an explicit administrative
    # assignment, not a fallback to whichever chat provider happens to exist.
    if ("ai" not in enabled_modules() or not user.can("ai_chat")
            or not km.allowed(db, user, space, "ai")
            or not db.get(AITaskProfile, PROFILE)):
        return None
    try:
        provider = ai_task_routing.select_provider(db, PROFILE)
        return provider if provider.text_key_enc and provider.model_id else None
    except ai_provider.AIProviderError:
        return None


def _url(row):
    return f"/wissen/interviews/{row.id}"


def _page(request, db, user, row, space, *, answer="", error="", code=200):
    state = json.loads(row.state_json)
    provider = _provider(db, user, space)
    preview, question, gaps = "", None, []
    if not row.finished:
        preview = interview.markdown(state)
        question, gaps = interview.next_question(state), interview.gaps(state)
    response = render(request, "knowledge_interview.html", user, space=space, item=row, state=state,
                      question=question, gaps=gaps, preview=km.render_markdown(preview),
                      can_draft=interview.has_process(state), may_add_step=len(state["steps"]) < interview.MAX_STEPS,
                      provider_name=provider.name if provider else "", answer=answer, error=error)
    response.status_code = code
    response.headers["Cache-Control"] = "no-store, private"
    return response


def _advance(db, row, version, **fields):
    updated = db.execute(update(KnowledgeInterview).where(
        KnowledgeInterview.id == row.id, KnowledgeInterview.version == version,
        KnowledgeInterview.finished.is_(False)
    ).values(version=version + 1, updated_at=utcnow(), **fields))
    if updated.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Das Interview wurde inzwischen geändert. Bitte lade die Seite neu.")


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
def show_interview(request: Request, interview_id: int, user: User = Depends(current_user),
                   db: Session = Depends(get_db)):
    row, space = _owned(db, user, interview_id)
    return _page(request, db, user, row, space)


@app.post("/wissen/interviews/{interview_id:int}/antwort", dependencies=[Depends(check_csrf)])
async def answer_interview(request: Request, interview_id: int, version: int = Form(...),
                           command: str = Form(...), answer: str = Form(""),
                           user: User = Depends(current_user), db: Session = Depends(get_db)):
    row, space = _owned(db, user, interview_id)
    if row.version != version or row.finished:
        raise HTTPException(409, "Das Interview wurde inzwischen geändert oder abgeschlossen.")
    state = json.loads(row.state_json)
    question = interview.next_question(state)
    if command in {"add_step", "close_steps"}:
        if not question or question["id"] != "steps_closed":
            raise HTTPException(409, "Bitte beantworte zuerst die aktuelle Frage.")
        if command == "add_step" and len(state["steps"]) < interview.MAX_STEPS:
            state["steps"].append({})
        elif command == "close_steps":
            state["steps_closed"] = True
        else:
            raise HTTPException(422, "Die maximale Anzahl an Schritten ist erreicht.")
    elif command == "revisit":
        state["deferred"].clear()
    elif command == "skip" and question:
        state["deferred"].append(question["id"])
    elif command in {"manual", "ai"} and question and question["id"] != "steps_closed":
        answer = answer.strip()
        if not 1 <= len(answer) <= interview.MAX_ANSWER:
            return _page(request, db, user, row, space, code=422,
                         error="Gib bitte eine Antwort mit höchstens 2.400 Zeichen ein.")
        if command == "ai":
            provider = _provider(db, user, space)
            if provider is None:
                raise HTTPException(403, "Die KI-Auswertung ist für diesen Wissensraum nicht verfügbar.")
            rate_limit(request, "wissen-interview-ai", limit=10, window=60, key=str(user.id))
            allowed = interview.eligible_fields(state, question)
            # Never give this narrowly scoped agent other articles, user
            # records, earlier answers, tools, or the document title.
            db.rollback()
            try:
                raw = await ai_provider.complete(provider, [
                    {"role": "system", "content": interview.prompt(allowed)},
                    {"role": "user", "content": answer},
                ], max_tokens=900, timeout_seconds=18)
            except ai_provider.AIProviderError:
                row, space = _owned(db, user, interview_id)
                return _page(request, db, user, row, space, answer=answer, code=503,
                             error="Die KI konnte die Antwort nicht auswerten. Du kannst sie manuell übernehmen.")
            # Permissions and optimistic locking are rechecked after the wait.
            row, space = _owned(db, user, interview_id)
            if row.finished or row.version != version:
                raise HTTPException(409, "Das Interview wurde inzwischen geändert.")
            if _provider(db, user, space) is None:
                raise HTTPException(403, "Die KI-Berechtigung für diesen Wissensraum wurde geändert.")
            evidence = interview.parse(raw)
        else:
            allowed = {question["id"]: question["label"]}
            evidence = {question["id"]: answer}
        if not interview.apply(state, evidence, answer, allowed):
            return _page(request, db, user, row, space, answer=answer, code=422,
                         error="Keine eindeutige Angabe übernommen. Formuliere konkreter oder markiere den Punkt als offen.")
    else:
        raise HTTPException(422, "Diese Aktion passt nicht zum aktuellen Interviewschritt.")
    _advance(db, row, version, state_json=json.dumps(state, ensure_ascii=False))
    db.commit()
    return redirect(_url(row))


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
        return _page(request, db, user, row, space, code=422,
                     error="Erfasse mindestens eine Tätigkeit und bestätige verbleibende Lücken.")
    title, body = _require_text(row.title, interview.markdown(state))
    _advance(db, row, version, finished=True, state_json=json.dumps(interview.initial()))
    draft = create_draft(db, user, space.id, title, "process", body, audit_action="interview_draft")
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
