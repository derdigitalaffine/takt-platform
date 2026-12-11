"""Authenticated, opt-in and municipality-scoped funding workspace."""
import json
from datetime import datetime
from hashlib import sha256
from urllib.parse import urlencode
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from . import funding
from .db import LOCAL_TZ, User
from .funding_models import FundingEvent, FundingProcedure, FundingProject
from .main import app, check_csrf, current_user, enabled_modules, flash, get_db, redirect, render

ROOT = "/foerdercockpit"
LIST_PAGE_SIZE = 50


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
    assignment_ids = {x for x in (project.lead_id, project.deputy_id) if x is not None}
    assignees = funding.assignment_people(db, project, assignment_ids)
    review_current = any(e.action == "project_reviewed" and e.reviewed_version == project.version for e, _ in events)
    return page(request, user, scope, project=project, procedures=procedures, events=events, assignees=assignees,
                review_current=review_current,
                procedure_names={p.id: p.program for p in procedures}, status_labels=funding.PROCEDURE_STATUSES,
                **values)


def audit(db, project, user, action, **changes):
    db.add(FundingEvent(project_id=project.id, actor_id=user.id, action=action, **changes))


@app.post(ROOT + "/{project_id}/pruefung", dependencies=[Depends(check_csrf)])
async def funding_review(project_id: UUID, request: Request,
                         user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope = access(db, user)
    project = project_for(db, scope, project_id)
    if project.applicant_id not in scope.review:
        raise HTTPException(403)
    form = await request.form()
    if str(form.get("version", "")) != str(project.version):
        return detail(request, user, db, scope, project, status=409,
                      error="Der Vorhabenstand wurde geändert. Bitte erneut prüfen.")
    existing = db.scalar(select(FundingEvent.id).where(
        FundingEvent.project_id == project.id,
        FundingEvent.action == "project_reviewed",
        FundingEvent.reviewed_version == project.version,
    ).limit(1))
    if existing is None:
        project.version += 1
        audit(db, project, user, "project_reviewed", reviewed_version=project.version)
        try:
            db.commit()
        except StaleDataError:
            db.rollback()
            current = project_for(db, scope, project_id)
            return detail(request, user, db, scope, current, status=409,
                          error="Der Vorhabenstand wurde geändert. Bitte erneut prüfen.")
    return redirect(ROOT + "/" + project.id)


def editable_project(db, user, project_id):
    scope = access(db, user)
    project = project_for(db, scope, project_id)
    if project.applicant_id not in scope.capture:
        raise HTTPException(403)
    return scope, project


def unit_change_page(request, user, db, scope, project, selected, status=200, error=None):
    if scope.unit_body.get(selected) != project.applicant_id:
        selected = project.unit_id
    return detail(request, user, db, scope, project, status=status, fields={},
                  edit_unit=True, unit_choice=selected, unit_stale=status == 409, error=error)


@app.get(ROOT + "/{project_id}/zustaendigkeit")
def funding_unit_edit(project_id: UUID, request: Request,
                      user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope, project = editable_project(db, user, project_id)
    return unit_change_page(request, user, db, scope, project, project.unit_id)


@app.post(ROOT + "/{project_id}/zustaendigkeit", dependencies=[Depends(check_csrf)])
async def funding_unit_update(project_id: UUID, request: Request,
                              user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope, project = editable_project(db, user, project_id)
    form = await request.form()
    unit_id = allowed_int(form.get("unit"))
    conflict = "Das Vorhaben wurde inzwischen geändert. Prüfen Sie die aktuelle Zuständigkeit vor dem Speichern."
    if allowed_int(form.get("version")) != project.version:
        return unit_change_page(request, user, db, scope, project, unit_id, 409, conflict)
    if scope.unit_body.get(unit_id) != project.applicant_id:
        return unit_change_page(request, user, db, scope, project, unit_id, 422,
                                "Wählen Sie eine aktive Einheit derselben Körperschaft.")
    link = f"{ROOT}/{project.id}"
    if unit_id == project.unit_id:
        flash(request, "Die zuständige Einheit bleibt unverändert.")
        return redirect(link)
    previous = project.unit_id
    project.unit_id = unit_id
    audit(db, project, user, "unit_changed", previous_unit_id=previous, next_unit_id=unit_id)
    for field in ("lead", "deputy"):
        attr = field + "_id"
        if getattr(project, attr) is not None:
            audit(db, project, user, field + "_changed", previous_assignee_id=getattr(project, attr))
            setattr(project, attr, None)
    try:
        db.commit()
    except StaleDataError:
        db.rollback()
        scope, project = editable_project(db, user, project_id)
        return unit_change_page(request, user, db, scope, project, unit_id, 409, conflict)
    flash(request, "Die zuständige Einheit wurde geändert. Die Körperschaft bleibt gleich.")
    return redirect(link)


def assignment_page(request, user, db, scope, project, *, choices=None, error=None, status=200):
    people = funding.assignment_people(db, project)
    if choices is None:
        choices = {"lead": project.lead_id, "deputy": project.deputy_id}
    return detail(request, user, db, scope, project, status=status, fields={},
                  edit_assignment=True, assignment_options=people, assignment_choices=choices, error=error)


@app.get(ROOT + "/{project_id}/personen")
def funding_assignment_edit(project_id: UUID, request: Request,
                            user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope, project = editable_project(db, user, project_id)
    return assignment_page(request, user, db, scope, project)


@app.post(ROOT + "/{project_id}/personen", dependencies=[Depends(check_csrf)])
async def funding_assignment_update(project_id: UUID, request: Request,
                                    user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope, project = editable_project(db, user, project_id)
    form = await request.form()
    fields = ("lead", "deputy")
    choices = {k: allowed_int(form.get(k)) for k in fields}
    available = funding.assignment_people(db, project, {v for v in choices.values() if v is not None})
    if allowed_int(form.get("version")) != project.version:
        return assignment_page(request, user, db, scope, project, status=409,
                               error="Zuständigkeit oder Vorhaben wurde inzwischen geändert. Prüfen Sie den gespeicherten Stand.")
    if (any(len(form.getlist(k)) != 1 or (form[k] != "" and choices[k] not in available) for k in fields)
            or (choices["deputy"] is not None and (choices["lead"] is None or choices["lead"] == choices["deputy"]))):
        return assignment_page(request, user, db, scope, project, status=422, choices=choices,
                               error="Wählen Sie berechtigte Personen der zuständigen Einheit. Eine Vertretung braucht eine andere Person als Federführung.")
    changed = False
    for field, selected in choices.items():
        attr = field + "_id"
        previous = getattr(project, attr)
        if selected != previous:
            setattr(project, attr, selected)
            audit(db, project, user, field + "_changed",
                  previous_assignee_id=previous, next_assignee_id=selected)
            changed = True
    if changed:
        try:
            db.commit()
        except StaleDataError:
            db.rollback()
            scope, project = editable_project(db, user, project_id)
            return assignment_page(request, user, db, scope, project, status=409,
                                   error="Zuständigkeit oder Vorhaben wurde inzwischen geändert. Prüfen Sie den gespeicherten Stand.")
    flash(request, "Personelle Zuständigkeit gespeichert." if changed else "Personelle Zuständigkeit unverändert.")
    return redirect(f"{ROOT}/{project.id}")


def allowed_int(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal() or len(value) > 18:
        return None
    return int(value)


def bounded(form, key, max_length):
    value = form.get(key, "")
    return value.strip()[:max_length + 1] if isinstance(value, str) else ""


@app.get(ROOT)
def funding_list(request: Request, q: str = "", body: str = "", seite: str = "",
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
    total_pages = max(1, (count + LIST_PAGE_SIZE - 1) // LIST_PAGE_SIZE)
    current_page = min(allowed_int(seite) or 1, total_pages)
    offset = (current_page - 1) * LIST_PAGE_SIZE
    rows = list(db.scalars(query.order_by(FundingProject.title, FundingProject.id).offset(offset).limit(LIST_PAGE_SIZE)))
    filters = {k: v for k, v in (("q", query_text), ("body", body_id if body_id in scope.bodies else None)) if v}
    def page_url(target):
        return ROOT + "?" + urlencode({**filters, "seite": target})
    return page(request, user, scope, rows=rows, count=count, query_text=query_text, body_id=body_id,
                current_page=current_page, total_pages=total_pages,
                prev_url=page_url(current_page - 1) if current_page > 1 else None,
                next_url=page_url(current_page + 1) if current_page < total_pages else None)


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


def _procedure_duplicate_confirmation(db, project, fields):
    """Warn only about similar records a user may already read in this project."""
    def normalized(value):
        return " ".join((value or "").split()).casefold()

    program, authority, reference = (normalized(fields[key]) for key in ("program", "authority", "file_number"))
    existing = db.execute(select(FundingProcedure.program, FundingProcedure.authority,
                                 FundingProcedure.file_number).where(FundingProcedure.project_id == project.id))
    for other_program, other_authority, other_reference in existing:
        if (program, authority) != (normalized(other_program), normalized(other_authority)):
            continue
        other_reference = normalized(other_reference)
        if reference and other_reference and reference != other_reference:
            continue
        # The confirmation applies to the submitted fields and current project version only.
        payload = json.dumps([project.id, project.version, fields], sort_keys=True, ensure_ascii=False)
        return sha256(payload.encode()).hexdigest()
    return None


@app.post(ROOT + "/{project_id}/verfahren", dependencies=[Depends(check_csrf)])
async def funding_procedure_create(project_id: UUID, request: Request,
                                   user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope, project = editable_project(db, user, project_id)
    form = await request.form()
    fields = {k: bounded(form, k, n) for k, n in (("program", 200), ("authority", 200), ("file_number", 80))}
    if allowed_int(form.get("version")) != project.version:
        return detail(request, user, db, scope, project, status=409, fields=fields, stale=True,
                      error="Das Vorhaben wurde inzwischen geändert. Prüfen Sie den aktuellen Stand, bevor Sie erneut speichern.")
    if not (1 <= len(fields["program"]) <= 200 and 1 <= len(fields["authority"]) <= 200
            and len(fields["file_number"]) <= 80):
        return detail(request, user, db, scope, project, status=422, fields=fields,
                      error="Förderprogramm und Fördergeber sind erforderlich. Bitte die angegebenen Feldlängen einhalten.")
    confirmation = _procedure_duplicate_confirmation(db, project, fields)
    if confirmation and form.getlist("duplicate_confirmation") != [confirmation]:
        return detail(request, user, db, scope, project, status=409, fields=fields,
                      duplicate_confirmation=confirmation)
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

def procedure_in_project(db, project, procedure_id):
    row = db.get(FundingProcedure, procedure_id.hex)
    if row is None or row.project_id != project.id:
        raise HTTPException(404)
    return row


def source_page(request, user, db, scope, project, procedure, *, fields=None, error=None, status=200):
    if fields is None:
        fields = {"url": procedure.program_source_url or "",
                  "checked": procedure.program_source_checked.isoformat() if procedure.program_source_checked else ""}
    return detail(request, user, db, scope, project, status=status, fields={}, edit_source=procedure,
                  source_fields=fields, source_stale=status == 409, error=error)


@app.get(ROOT + "/{project_id}/verfahren/{procedure_id}/quelle")
def funding_source_edit(project_id: UUID, procedure_id: UUID, request: Request,
                        user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope, project = editable_project(db, user, project_id)
    return source_page(request, user, db, scope, project, procedure_in_project(db, project, procedure_id))


@app.post(ROOT + "/{project_id}/verfahren/{procedure_id}/quelle", dependencies=[Depends(check_csrf)])
async def funding_source_update(project_id: UUID, procedure_id: UUID, request: Request,
                                 user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope, project = editable_project(db, user, project_id)
    procedure = procedure_in_project(db, project, procedure_id)
    form = await request.form()
    fields = {"url": bounded(form, "url", 1000), "checked": bounded(form, "checked", 10)}
    if any(len(form.getlist(key)) != 1 for key in fields):
        return source_page(request, user, db, scope, project, procedure, fields=fields,
                           error="Programmquelle und Prüfdatum eindeutig übermitteln.", status=422)
    conflict = "Das Vorhaben wurde inzwischen geändert. Prüfen Sie die aktuelle Programmquelle vor dem Speichern."
    if allowed_int(form.get("version")) != project.version:
        return source_page(request, user, db, scope, project, procedure, fields=fields, error=conflict, status=409)
    try:
        url, checked = funding.program_source(**fields, today=datetime.now(LOCAL_TZ).date())
    except ValueError as exc:
        return source_page(request, user, db, scope, project, procedure, fields=fields, error=str(exc), status=422)
    link = f"{ROOT}/{project.id}#procedure-{procedure.id}"
    if (url, checked) != (procedure.program_source_url, procedure.program_source_checked):
        project.version += 1
        procedure.program_source_url = url
        procedure.program_source_checked = checked
        audit(db, project, user, "program_source_changed")
        try:
            db.commit()
        except StaleDataError:
            db.rollback()
            scope, project = editable_project(db, user, project_id)
            procedure = procedure_in_project(db, project, procedure_id)
            return source_page(request, user, db, scope, project, procedure, fields=fields, error=conflict, status=409)
        flash(request, "Programmquelle intern gespeichert. TAKT hat den Link nicht aufgerufen.")
    return redirect(link)

def procedure_status_page(request, user, db, scope, project, procedure, *, choice=None, error=None, status=200):
    return detail(request, user, db, scope, project, status=status, fields={}, edit_status=procedure,
                  status_choice=procedure.status if choice is None else choice, status_stale=status == 409, error=error)


@app.get(ROOT + "/{project_id}/verfahren/{procedure_id}/status")
def funding_status_edit(project_id: UUID, procedure_id: UUID, request: Request,
                        user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope, project = editable_project(db, user, project_id)
    return procedure_status_page(request, user, db, scope, project, procedure_in_project(db, project, procedure_id))


@app.post(ROOT + "/{project_id}/verfahren/{procedure_id}/status", dependencies=[Depends(check_csrf)])
async def funding_status_update(project_id: UUID, procedure_id: UUID, request: Request,
                                user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope, project = editable_project(db, user, project_id)
    procedure = procedure_in_project(db, project, procedure_id)
    form = await request.form()
    choices = form.getlist("procedure_status")
    if len(choices) != 1 or not isinstance(choices[0], str) or choices[0] not in funding.PROCEDURE_STATUSES:
        return procedure_status_page(request, user, db, scope, project, procedure,
                                     status=422, error="Wählen Sie einen gültigen internen Status.")
    choice = choices[0]
    conflict = "Das Vorhaben wurde inzwischen geändert. Prüfen Sie den aktuell gespeicherten Status."
    versions = form.getlist("version")
    if len(versions) != 1 or allowed_int(versions[0]) != project.version:
        return procedure_status_page(request, user, db, scope, project, procedure,
                                     status=409, choice=choice, error=conflict)
    if choice != procedure.status:
        previous = procedure.status
        procedure.status = choice
        project.version += 1
        audit(db, project, user, "procedure_status_changed", procedure_id=procedure.id,
              previous_status=previous, next_status=choice)
        try:
            db.commit()
        except StaleDataError:
            db.rollback()
            scope, project = editable_project(db, user, project_id)
            procedure = procedure_in_project(db, project, procedure_id)
            return procedure_status_page(request, user, db, scope, project, procedure,
                                         status=409, choice=choice, error=conflict)
        flash(request, "Interner Status gespeichert. Es wurde nichts an den Fördergeber übermittelt.")
    return redirect(f"{ROOT}/{project.id}#procedure-{procedure.id}")
