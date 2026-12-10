"""Authenticated, opt-in and municipality-scoped funding workspace."""
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from . import funding
from .db import User
from .funding_models import FundingEvent, FundingProcedure, FundingProject
from .main import app, check_csrf, current_user, enabled_modules, flash, get_db, redirect, render

ROOT = "/foerdercockpit"


def access(db, user):
    if "funding" not in enabled_modules():
        raise HTTPException(404)
    scope = funding.scope(db, user)
    if not scope.bodies:
        raise HTTPException(403, "Kein Fördermandat für eine aktive Körperschaft.")
    return scope


def project_for(db, scope, project_id):
    row = db.get(FundingProject, project_id.hex)
    if row is None or scope.unit_body.get(row.unit_id) != row.applicant_id:
        raise HTTPException(404)
    return row


def page(request, user, scope, status=200, **values):
    response = render(request, "funding.html", user, root=ROOT, scope=scope, **values)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


def detail(request, user, db, scope, project, **values):
    procedures = list(db.scalars(select(FundingProcedure).where(
        FundingProcedure.project_id == project.id
    ).order_by(FundingProcedure.program, FundingProcedure.id)))
    events = db.execute(select(FundingEvent, User.name).outerjoin(
        User, FundingEvent.actor_id == User.id
    ).where(FundingEvent.project_id == project.id).order_by(FundingEvent.id.desc()).limit(30)).all()
    return page(request, user, scope, project=project, procedures=procedures, events=events, **values)


def audit(db, project, user, action):
    db.add(FundingEvent(project_id=project.id, actor_id=user.id, action=action))


def allowed_int(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal() or len(value) > 18:
        return None
    return int(value)


def bounded(form, key, max_length):
    value = form.get(key, "")
    return value.strip()[:max_length + 1] if isinstance(value, str) else ""


@app.get(ROOT)
def funding_list(request: Request, q: str = "", body: str = "",
                 user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope = access(db, user)
    query_text = q.strip()[:100]
    body_id = allowed_int(body)
    query = select(FundingProject).where(
        tuple_(FundingProject.applicant_id, FundingProject.unit_id).in_(scope.pairs)
    )
    if body:
        query = query.where(FundingProject.applicant_id == (body_id if body_id in scope.bodies else -1))
    if query_text:
        query = query.where(FundingProject.title.icontains(query_text, autoescape=True))
    count = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = list(db.scalars(query.order_by(FundingProject.title, FundingProject.id).limit(100)))
    return page(request, user, scope, rows=rows, count=count, query_text=query_text, body_id=body_id)


@app.get(ROOT + "/neu")
def funding_new(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope = access(db, user)
    if not scope.capture:
        raise HTTPException(403)
    return page(request, user, scope, new=True, fields={})


@app.post(ROOT + "/neu", dependencies=[Depends(check_csrf)])
async def funding_create(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope = access(db, user)
    if not scope.capture:
        raise HTTPException(403)
    form = await request.form()
    title = bounded(form, "title", 200)
    body = allowed_int(form.get("body"))
    unit = allowed_int(form.get("unit"))
    fields = dict(title=title, body=body, unit=unit)
    if not 1 <= len(title) <= 200 or body not in scope.capture or scope.unit_body.get(unit) != body:
        return page(request, user, scope, status=422, new=True, fields=fields,
                    error="Titel und eine zuständige Einheit derselben Körperschaft auswählen (Titel: maximal 200 Zeichen).")
    project = FundingProject(title=title, applicant_id=body, unit_id=unit)
    db.add(project)
    db.flush()
    audit(db, project, user, "created")
    db.commit()
    return redirect(f"{ROOT}/{project.id}")


@app.get(ROOT + "/{project_id}")
def funding_detail(project_id: UUID, request: Request,
                   user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope = access(db, user)
    return detail(request, user, db, scope, project_for(db, scope, project_id), fields={})


@app.post(ROOT + "/{project_id}/verfahren", dependencies=[Depends(check_csrf)])
async def funding_procedure_create(project_id: UUID, request: Request,
                                   user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope = access(db, user)
    project = project_for(db, scope, project_id)
    if project.applicant_id not in scope.capture:
        raise HTTPException(403)
    form = await request.form()
    fields = {k: bounded(form, k, n) for k, n in (("program", 200), ("authority", 200), ("file_number", 80))}
    if allowed_int(form.get("version")) != project.version:
        return detail(request, user, db, scope, project, status=409, fields=fields, stale=True,
                      error="Das Vorhaben wurde inzwischen geändert. Prüfen Sie den aktuellen Stand, bevor Sie erneut speichern.")
    if not (1 <= len(fields["program"]) <= 200 and 1 <= len(fields["authority"]) <= 200
            and len(fields["file_number"]) <= 80):
        return detail(request, user, db, scope, project, status=422, fields=fields,
                      error="Förderprogramm und Fördergeber sind erforderlich. Bitte die angegebenen Feldlängen einhalten.")
    project.version += 1
    db.add(FundingProcedure(project_id=project.id, **fields))
    audit(db, project, user, "procedure_added")
    try:
        db.commit()
    except StaleDataError:
        db.rollback()
        # Verify the currently authorized object again instead of replaying the POST.
        scope = access(db, user)
        project = project_for(db, scope, project_id)
        return detail(request, user, db, scope, project, status=409, fields=fields, stale=True,
                      error="Das Vorhaben wurde inzwischen geändert. Prüfen Sie den aktuellen Stand, bevor Sie erneut speichern.")
    flash(request, "Förderverfahren intern erfasst. Es wurde nichts eingereicht.")
    return redirect(f"{ROOT}/{project.id}")
