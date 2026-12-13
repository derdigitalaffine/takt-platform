"""Authenticated, opt-in and municipality-scoped funding workspace."""
import json
import re
from datetime import date, datetime
from hashlib import sha256
from urllib.parse import urlencode, urlsplit
from uuid import UUID, uuid4

from fastapi import Depends, HTTPException, Request
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import func, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from starlette.datastructures import QueryParams

from . import funding
from .config import settings
from .db import LOCAL_TZ, User
from .funding_models import (
    FundingDeadlineComparison, FundingDeadlineComparisonWithdrawal, FundingDeadlineCorrection,
    FundingDeadlineConfirmation, FundingDeadlineConfirmationWithdrawal, FundingDeadlineDraft, FundingDeadlineReview,
    FundingEvidenceDraft,
    FundingEvent, FundingObligation, FundingObligationSourceRevision, FundingObligationSourceWithdrawal,
    FundingProcedure, FundingProject,
)
from .main import app, check_csrf, current_user, enabled_modules, flash, get_db, redirect, render

from .routes_dms import _send, read_stored_dms_file

ROOT = "/foerdercockpit"
LIST_PAGE_SIZE = 50
DRAFT_TYPES = {"application": "Antrag", "notice": "Bescheid",
               "amendment": "Änderungsbescheid", "receipt": "Eingangsnachweis"}
DEADLINE_SOURCE_TYPES = frozenset({"notice", "amendment"})
OBLIGATION_KINDS = {"evidence": "Nachweis", "notice": "Mitteilung", "other": "Sonstige Auflage"}
OBLIGATION_FORM_MAX_AGE = 3600
DATE_WITHDRAW_REASONS = {"wrong_date": "Falsches Datum festgehalten",
                         "wrong_evidence": "Beleg oder Fundstelle falsch zugeordnet",
                         "needs_review": "Fachliche Prüfung erneut erforderlich"}
OBLIGATION_WITHDRAW_REASONS = {key: DATE_WITHDRAW_REASONS[key] for key in ("wrong_evidence", "needs_review")}
DMS_FILE_PATH = re.compile(r"/dms/r/([1-9][0-9]{0,17})/files/([1-9][0-9]{0,17})")
DMS_DIGEST = re.compile(r"[0-9a-f]{64}")
EVIDENCE_PATH = ROOT + "/{project_id}/verfahren/{procedure_id}/belege"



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
    evidence = visible_evidence(db, user, procedures)
    deadlines = visible_deadline_drafts(db, evidence)
    checked_deadlines = checked_deadline_ids(db, deadlines)
    confirmed_deadlines = set(db.scalars(select(FundingDeadlineConfirmation.deadline_id).where(
        FundingDeadlineConfirmation.deadline_id.in_(checked_deadlines)
    ))) if checked_deadlines else set()
    withdrawn_dates = dict(db.execute(select(
        FundingDeadlineConfirmationWithdrawal.deadline_id, FundingDeadlineConfirmationWithdrawal.reason
    ).where(FundingDeadlineConfirmationWithdrawal.deadline_id.in_(confirmed_deadlines))).all()
    ) if confirmed_deadlines else {}
    corrections = visible_deadline_corrections(db, deadlines)
    comparison_choices = {pid: comparable_deadlines(pairs, deadlines, checked_deadlines, excluded=corrections)
                          for pid, pairs in evidence.items()}
    current_confirmations = confirmed_deadlines - withdrawn_dates.keys() - corrections.keys()
    obligations = visible_obligations(db, current_confirmations)
    visible_obligation_ids = [obligation.id for rows in obligations.values() for obligation in rows]
    revisions_by_obligation = {}
    if visible_obligation_ids:
        for row in db.scalars(select(FundingObligationSourceRevision).where(
            FundingObligationSourceRevision.obligation_id.in_(visible_obligation_ids)
        ).order_by(FundingObligationSourceRevision.number)):
            revisions_by_obligation.setdefault(row.obligation_id, []).append(row)
    source_withdrawals = {}
    if visible_obligation_ids:
        source_withdrawals = {(row.obligation_id, row.number): row.reason for row in db.scalars(
            select(FundingObligationSourceWithdrawal).where(
                FundingObligationSourceWithdrawal.obligation_id.in_(visible_obligation_ids)
            )
        )}
    comparison_history = {}
    obligation_source_links = {}
    for pid, pairs in evidence.items():
        choices = comparable_deadlines(pairs, deadlines, checked_deadlines)
        history = saved_deadline_comparisons(db, choices)
        comparison_history[pid] = history
        items = [obligation for row, _, _ in choices for obligation in obligations.get(row.id, ())]
        revisions = [revision for item in items for revision in revisions_by_obligation.get(item.id, ())]
        exact = {(before.id, after.id): (before, after, query, withdrawn)
                 for before, after, query, withdrawn in saved_deadline_comparisons(
                     db, choices, exact_pairs=[(r.before_id, r.after_id) for r in revisions]
                 )} if revisions else {}
        for item in items:
            tail = item.deadline_id
            links = []
            chain = revisions_by_obligation.get(item.id, ())
            seen = {tail}
            for number, revision in enumerate(chain, 1):
                pair = exact.get((tail, revision.after_id))
                if (revision.number != number or revision.before_id != tail or not pair or pair[3]
                        or revision.after_id in seen or revision.after_id in corrections
                        or revision.after_id in withdrawn_dates):
                    break
                tail = revision.after_id
                seen.add(tail)
                reason = source_withdrawals.get((item.id, number))
                links.append((number, pair[2], pair[1].citation, reason))
                if reason:
                    break
            # Never offer a branch or fall back after an inaccessible or retracted revision.
            if len(links) == len(chain) and (not links or not links[-1][3]):
                links.extend((None, query, after.citation, None) for before, after, query, withdrawn in history
                             if before.id == tail and not withdrawn and after.id not in corrections
                             and after.id not in withdrawn_dates
                             and after.id not in seen)
            obligation_source_links[item.id] = links
    obligation_forms = {
        item.id: obligation_signer().dumps([user.id, project.id, project.version, source.procedure_id,
                                          source.id, item.id, uuid4().hex])
        for pairs in evidence.values() for source, _ in pairs for item in deadlines.get(source.id, ())
        if item.id in current_confirmations and project.applicant_id in scope.capture
    }
    return page(request, user, scope, project=project, procedures=procedures, events=events, assignees=assignees,
                obligations=obligations, obligation_forms=obligation_forms, obligation_kinds=OBLIGATION_KINDS,
                obligation_source_links=obligation_source_links,
                obligation_withdraw_reasons=OBLIGATION_WITHDRAW_REASONS,
                review_current=review_current,
                procedure_names={p.id: p.program for p in procedures}, status_labels=funding.PROCEDURE_STATUSES,
                evidence=evidence, evidence_kinds=DRAFT_TYPES,
                deadline_sources=DEADLINE_SOURCE_TYPES, deadlines=deadlines,
                checked_deadlines=checked_deadlines, deadline_reviewer=user.id, comparison_choices=comparison_choices,
                comparison_history=comparison_history, corrections=corrections,
                confirmed_deadlines=confirmed_deadlines, withdrawn_dates=withdrawn_dates,
                date_withdraw_reasons=DATE_WITHDRAW_REASONS,
                corrected_from={after.id: before for before, after in corrections.items()},
                evidence_enabled="dms" in enabled_modules(),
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

def evidence_file(db, user, row):
    file, path = read_stored_dms_file(db, user, row.record_id, row.file_id)
    if not DMS_DIGEST.fullmatch(row.source_digest) or (file.sha256, file.file) != (row.source_digest, row.source_key):
        raise HTTPException(404)
    return file, path


def visible_evidence(db, user, procedures):
    if not procedures or "dms" not in enabled_modules():
        return {}
    rows = db.scalars(select(FundingEvidenceDraft).where(
        FundingEvidenceDraft.procedure_id.in_([p.id for p in procedures])
    ).order_by(FundingEvidenceDraft.id))
    visible = {}
    for row in rows:
        try:
            file, _ = evidence_file(db, user, row)
        except HTTPException as exc:
            if exc.status_code not in (403, 404):
                raise
            continue
        visible.setdefault(row.procedure_id, []).append((row, file.name))
    return visible


def _evidence_target(value, origin):
    parts = urlsplit(value)
    if parts.query or parts.fragment or (parts.scheme, parts.netloc) not in (
        ("", ""), (origin.scheme, origin.netloc),
    ):
        raise ValueError
    match = DMS_FILE_PATH.fullmatch(parts.path)
    if not match:
        raise ValueError
    return tuple(map(int, match.groups()))


def _draft_date(value):
    if not value:
        return None
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError
    return date.fromisoformat(value)


@app.post(EVIDENCE_PATH, dependencies=[Depends(check_csrf)])
async def funding_evidence_create(project_id: UUID, procedure_id: UUID, request: Request,
                                  user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope, project = editable_project(db, user, project_id)
    procedure = procedure_in_project(db, project, procedure_id)
    form = await request.form()
    keys = ("version", "file_link", "kind", "citation", "issued", "received")
    context = {k: bounded(form, k, n)[:n] for k, n in (
        ("kind", 24), ("citation", 160), ("issued", 10), ("received", 10)
    )}
    # Do not echo an unverified URL or a file reference without current permission.
    def invalid(status, message):
        return detail(request, user, db, scope, project, status=status,
                      fields={}, evidence_retry=procedure.id, evidence_fields=context, evidence_error=message)

    if any(len(form.getlist(key)) != 1 or not isinstance(form[key], str) for key in keys):
        return invalid(422, "Belegangaben eindeutig übermitteln.")
    version = allowed_int(form["version"])
    if version != project.version:
        return invalid(409, "Vorhabenstand geändert. Angaben prüfen und erneut speichern.")
    link, kind, citation = (bounded(form, name, size) for name, size in (
        ("file_link", 1024), ("kind", 24), ("citation", 160)))
    if len(link) > 1024 or kind not in DRAFT_TYPES or len(citation) > 160:
        return invalid(422, "Belegart, Dateilink und Fundstelle prüfen.")
    try:
        record_id, file_id = _evidence_target(link, request.url)
        issued_on = _draft_date(bounded(form, "issued", 10))
        received_on = _draft_date(bounded(form, "received", 10))
    except ValueError:
        return invalid(422, "Nur einen internen DMS-Dateilink und gültige Datumsangaben verwenden.")
    try:
        file, _ = read_stored_dms_file(db, user, record_id, file_id)
    except HTTPException as exc:
        if exc.status_code not in (403, 404):
            raise
        return invalid(404, "DMS-Datei nicht verfügbar. Dateilink erneut aus der Ablage kopieren.")
    if not DMS_DIGEST.fullmatch(file.sha256) or not file.file:
        return invalid(422, "Für diese Datei fehlt eine eindeutig gespeicherte Prüfsumme.")

    # Lock/check the existing project without changing its review state or signaling
    # a restricted draft through project version or the visible activity history.
    guard = db.execute(update(FundingProject).where(
        FundingProject.id == project.id, FundingProject.version == version
    ).values(version=version).execution_options(synchronize_session=False))
    if guard.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Vorhabenstand geändert. Bitte neu laden und erneut prüfen.")
    scope = access(db, user)
    if project.applicant_id not in scope.capture or scope.unit_body.get(project.unit_id) != project.applicant_id:
        db.rollback()
        raise HTTPException(404)
    db.add(FundingEvidenceDraft(procedure_id=procedure.id, record_id=record_id, file_id=file_id,
                               source_digest=file.sha256, source_key=file.file, kind=kind, citation=citation,
                               issued_on=issued_on, received_on=received_on, created_by_id=user.id))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Belegentwurf nicht gespeichert. Bitte den aktuellen Stand prüfen.") from None
    flash(request, "Belegentwurf gespeichert. Fristen und Verfahrensstatus bleiben unverändert.")
    return redirect(f"{ROOT}/{project.id}#procedure-{procedure.id}")


@app.get(EVIDENCE_PATH + "/{draft_id}/datei")
def funding_evidence_download(project_id: UUID, procedure_id: UUID, draft_id: UUID,
                              user: User = Depends(current_user), db: Session = Depends(get_db)):
    project = project_for(db, access(db, user), project_id)
    procedure = procedure_in_project(db, project, procedure_id)
    row = db.get(FundingEvidenceDraft, draft_id.hex)
    if row is None or row.procedure_id != procedure.id:
        raise HTTPException(404)
    try:
        file, path = evidence_file(db, user, row)
    except HTTPException as exc:
        if exc.status_code not in (403, 404):
            raise
        raise HTTPException(404) from None
    return _send(path, file.name, file.mime)


def visible_deadline_drafts(db, evidence):
    visible_sources = {draft.id for pairs in evidence.values() for draft, _ in pairs
                       if draft.kind in DEADLINE_SOURCE_TYPES}
    deadlines = {}
    if visible_sources:
        rows = db.scalars(select(FundingDeadlineDraft).where(
            FundingDeadlineDraft.evidence_id.in_(visible_sources)
        ).order_by(FundingDeadlineDraft.due_on, FundingDeadlineDraft.id))
        for row in rows:
            deadlines.setdefault(row.evidence_id, []).append(row)
    return deadlines


def checked_deadline_ids(db, deadlines):
    ids = [row.id for rows in deadlines.values() for row in rows]
    return set(db.scalars(select(FundingDeadlineReview.deadline_id).where(
        FundingDeadlineReview.deadline_id.in_(ids)
    ))) if ids else set()


def visible_deadline_corrections(db, deadlines):
    by_id = {row.id: row for rows in deadlines.values() for row in rows}
    if not by_id:
        return {}
    pairs = db.execute(select(FundingDeadlineCorrection.previous_id, FundingDeadlineCorrection.successor_id)
                       .where(FundingDeadlineCorrection.previous_id.in_(list(by_id)),
                              FundingDeadlineCorrection.successor_id.in_(list(by_id))))
    return {before: by_id[after] for before, after in pairs
            if by_id[before].evidence_id == by_id[after].evidence_id}


def comparable_deadlines(pairs, deadlines, checked, *, excluded=()):
    """Use only the intersection of exact, readable sources and individually checked drafts."""
    choices = [(row, draft, filename) for draft, filename in pairs
               for row in deadlines.get(draft.id, ()) if row.id in checked and row.id not in excluded]
    source_count = len({(draft.record_id, draft.file_id) for _, draft, _ in choices})
    return choices if source_count >= 2 and any(draft.kind == "amendment" for _, draft, _ in choices) else []


def saved_deadline_comparisons(db, choices, *, exact_pairs=None):
    """Filter both sides by the checked, readable drafts of one procedure."""
    by_id = {item.id: item for item, _, _ in choices}
    if not by_id:
        return []
    amendment_ids = {item.id for item, source, _ in choices if source.kind == "amendment"}
    comparison = FundingDeadlineComparison
    withdrawal = FundingDeadlineComparisonWithdrawal
    match = ((withdrawal.before_id == comparison.before_id)
             & (withdrawal.after_id == comparison.after_id))
    query = select(comparison.before_id, comparison.after_id,
                   withdrawal.before_id.is_not(None)).outerjoin(withdrawal, match)
    if exact_pairs is None:
        query = (query.where(comparison.before_id.in_(list(by_id)), comparison.after_id.in_(amendment_ids))
                 .order_by(comparison.confirmed_at.desc(), comparison.before_id, comparison.after_id).limit(10))
    else:
        visible = {(before, after) for before, after in exact_pairs if before in by_id and after in amendment_ids}
        if not visible:
            return []
        query = query.where(tuple_(comparison.before_id, comparison.after_id).in_(visible))
    return [(by_id[before], by_id[after], urlencode({"before": before, "after": after}), withdrawn)
            for before, after, withdrawn in db.execute(query)]


COMPARE_PATH = ROOT + "/{project_id}/verfahren/{procedure_id}/fristvergleich"
WITHDRAW_REASONS = {
    "wrong_pair": "Falsche Abschriften verglichen",
    "wrong_order": "Falsche Reihenfolge gewählt",
    "review_again": "Vergleich muss erneut fachlich geprüft werden",
}


def selected_comparison(db, user, procedure, values):
    before_ids, after_ids = (values.getlist(key) for key in ("before", "after"))
    if ("dms" not in enabled_modules() or len(before_ids) != 1 or len(after_ids) != 1
            or any(not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}", key)
                   for key in before_ids + after_ids)):
        raise HTTPException(404)
    selected = before_ids + after_ids
    rows = db.execute(select(FundingDeadlineDraft, FundingEvidenceDraft)
                      .join(FundingDeadlineReview, FundingDeadlineReview.deadline_id == FundingDeadlineDraft.id)
                      .join(FundingEvidenceDraft, FundingEvidenceDraft.id == FundingDeadlineDraft.evidence_id)
                      .where(FundingDeadlineDraft.id.in_(selected), FundingEvidenceDraft.procedure_id == procedure.id,
                             FundingEvidenceDraft.kind.in_(DEADLINE_SOURCE_TYPES))).all()
    if len(rows) != len(set(selected)):
        raise HTTPException(404)
    by_id = {}
    for item, draft in rows:
        try:
            file, _ = evidence_file(db, user, draft)
        except HTTPException as exc:
            if exc.status_code not in (403, 404):
                raise
            raise HTTPException(404) from None
        by_id[item.id] = (item, draft, file.name)
    before, after = (by_id[key] for key in selected)
    _, old, _ = before
    _, new, _ = after
    valid = new.kind == "amendment" and (old.record_id, old.file_id) != (new.record_id, new.file_id)
    return (before, after) if valid else ()


def corrected_comparison_ids(db, comparison):
    # The caller already checked both exact DMS files and their permissions.
    # Restrict the correction to the same evidence; no other source is exposed.
    if not comparison:
        return set()
    selected = [(item.id, draft.id) for item, draft, _ in comparison]
    return set(db.scalars(select(FundingDeadlineCorrection.previous_id)
                         .join(FundingDeadlineDraft, FundingDeadlineDraft.id == FundingDeadlineCorrection.successor_id)
                         .where(tuple_(FundingDeadlineCorrection.previous_id, FundingDeadlineDraft.evidence_id)
                                .in_(selected))))


def comparison_is_independent(user, comparison):
    return all(item.created_by_id is not None and item.created_by_id != user.id
               for item, _, _ in comparison)


def exact_obligation_comparison(db, user, procedure, values, comparison, *, saved, withdrawal, corrected,
                                writing=False):
    """Match an already recorded pair, or the only possible end of the chain."""
    ids = values.getlist("auflage")
    if (len(ids) != 1 or not isinstance(ids[0], str) or not re.fullmatch(r"[a-f0-9]{32}", ids[0])
            or not saved or withdrawal or corrected):
        raise HTTPException(404)
    obligation = db.get(FundingObligation, ids[0], populate_existing=True)
    if obligation is None:
        raise HTTPException(404)
    anchor = db.get(FundingDeadlineDraft, obligation.deadline_id, populate_existing=True)
    if anchor is None:
        raise HTTPException(404)
    current_obligation_source(db, user, procedure, UUID(anchor.evidence_id), UUID(anchor.id))
    tail = anchor.id
    seen = {tail}
    pair = tuple(part[0].id for part in comparison)
    chain = db.scalars(select(FundingObligationSourceRevision).where(
        FundingObligationSourceRevision.obligation_id == obligation.id
    ).order_by(FundingObligationSourceRevision.number).execution_options(populate_existing=True))
    next_number = 1
    for revision in chain:
        if revision.number != next_number or revision.before_id != tail or revision.after_id in seen:
            raise HTTPException(404)
        key = (revision.before_id, revision.after_id)
        previous = comparison if key == pair else selected_comparison(
            db, user, procedure, QueryParams({"before": key[0], "after": key[1]})
        )
        if (not previous or corrected_comparison_ids(db, previous)
                or db.get(FundingDeadlineComparisonWithdrawal, key, populate_existing=True)
                or db.get(FundingDeadlineConfirmationWithdrawal, key[1], populate_existing=True)):
            raise HTTPException(404)
        if key == pair:
            return obligation, revision, revision.number
        if db.get(FundingObligationSourceWithdrawal, (obligation.id, revision.number), populate_existing=True):
            raise HTTPException(409 if writing else 404)
        next_number += 1
        tail = key[1]
        seen.add(tail)
    if pair[0] != tail or pair[1] in seen:
        if writing and next_number > 1:
            raise HTTPException(409, "Quellenstand geändert. Bitte den letzten festgehaltenen Beleg prüfen.")
        raise HTTPException(404)
    return obligation, None, next_number


@app.get(COMPARE_PATH)
def funding_deadline_compare(project_id: UUID, procedure_id: UUID, request: Request,
                             user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope = access(db, user)
    project = project_for(db, scope, project_id)
    procedure = procedure_in_project(db, project, procedure_id)
    comparison = selected_comparison(db, user, procedure, request.query_params)
    pair = tuple(part[0].id for part in comparison)
    corrected = corrected_comparison_ids(db, comparison)
    saved = db.get(FundingDeadlineComparison, pair) if comparison else None
    withdrawal = db.get(FundingDeadlineComparisonWithdrawal, pair) if saved else None
    independent_review = bool(comparison and project.applicant_id in scope.review
                              and comparison_is_independent(user, comparison))
    obligation = revision = next_number = None
    if "auflage" in request.query_params:
        obligation, revision, next_number = exact_obligation_comparison(
            db, user, procedure, request.query_params, comparison,
            saved=saved, withdrawal=withdrawal, corrected=corrected,
        )
    source_withdrawn = (db.get(FundingObligationSourceWithdrawal, (obligation.id, revision.number))
                        if revision else None)
    can_retract_source = bool(revision and not source_withdrawn and independent_review
                             and latest_obligation_revision(db, obligation.id) == revision.number)
    record_source_allowed = bool(obligation and revision is None and independent_review
                                 and db.get(FundingDeadlineConfirmationWithdrawal, pair[1]) is None)
    response = page(request, user, scope, status=200 if comparison else 422, project=project,
                    comparison_procedure=procedure, comparison=comparison, comparison_saved=bool(saved),
                    comparison_obligation=obligation, comparison_source_recorded=bool(revision),
                    comparison_source_number=next_number, comparison_source_withdrawn=source_withdrawn,
                    comparison_can_retract_source=can_retract_source,
                    obligation_withdraw_reasons=OBLIGATION_WITHDRAW_REASONS,
                    comparison_can_record_source=record_source_allowed,
                    comparison_can_confirm=independent_review and not corrected, comparison_withdrawal=withdrawal,
                    comparison_corrected=corrected,
                    comparison_can_withdraw=bool(independent_review and saved and not withdrawal),
                    withdrawal_reasons=WITHDRAW_REASONS, evidence_kinds=DRAFT_TYPES)
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.post(COMPARE_PATH, dependencies=[Depends(check_csrf)])
async def funding_deadline_comparison_confirm(project_id: UUID, procedure_id: UUID, request: Request,
                                              user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope = access(db, user)
    project = project_for(db, scope, project_id)
    procedure = procedure_in_project(db, project, procedure_id)
    if project.applicant_id not in scope.review:
        raise HTTPException(403)
    form = await request.form()
    versions = form.getlist("version")
    if len(versions) != 1 or versions[0] != str(project.version):
        raise HTTPException(409, "Vorhabenstand geändert. Bitte neu laden und erneut prüfen.")
    # Serialize funding writes without disclosing a protected comparison in
    # the project's general version or timeline.
    guard = db.execute(update(FundingProject).where(
        FundingProject.id == project.id, FundingProject.version == project.version
    ).values(version=project.version).execution_options(synchronize_session=False))
    if guard.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Vorhabenstand geändert. Bitte neu laden und erneut prüfen.")
    scope = access(db, user)
    if project.applicant_id not in scope.review or scope.unit_body.get(project.unit_id) != project.applicant_id:
        raise HTTPException(404)
    comparison = selected_comparison(db, user, procedure, form)
    if not comparison:
        raise HTTPException(422, "Zwei unterschiedliche Belegdateien mit Änderungsbescheid erforderlich.")
    if not comparison_is_independent(user, comparison):
        raise HTTPException(403, "Wer eine Abschrift erfasst hat, darf den Vergleich nicht bestätigen oder zurücknehmen.")
    before, after = (part[0].id for part in comparison)
    saved = db.get(FundingDeadlineComparison, (before, after))
    withdrawal = db.get(FundingDeadlineComparisonWithdrawal, (before, after)) if saved else None
    event = None
    action = form.getlist("comparison_action")
    reason = form.getlist("withdrawal_reason")
    if action == ["withdraw"]:
        if len(reason) != 1 or not isinstance(reason[0], str) or reason[0] not in WITHDRAW_REASONS:
            raise HTTPException(422, "Wählen Sie einen Grund für die Rücknahme.")
        if not saved:
            raise HTTPException(409, "Nur ein bestätigter Vergleich kann zurückgenommen werden.")
        if not withdrawal:
            event = FundingDeadlineComparisonWithdrawal(before_id=before, after_id=after,
                                                        withdrawn_by_id=user.id, reason=reason[0])
    elif action or reason:
        raise HTTPException(422, "Aktion für diesen Vergleich nicht erkannt.")
    elif withdrawal:
        raise HTTPException(409, "Dieser Vergleich wurde bereits zurückgenommen.")
    elif not saved:
        if corrected_comparison_ids(db, comparison):
            db.rollback()
            raise HTTPException(409, "Zu einer Abschrift gibt es eine Korrektur. Wählen Sie nach ihrer Prüfung die neue Abschrift.")
        event = FundingDeadlineComparison(before_id=before, after_id=after, confirmed_by_id=user.id)
    if event is not None:
        db.add(event)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Vergleich nicht gespeichert. Bitte neu laden und erneut prüfen.") from None
    else:
        db.rollback()
    return redirect(f"{ROOT}/{project_id.hex}/verfahren/{procedure_id.hex}/fristvergleich?"
                    + urlencode({"before": before, "after": after}))



def latest_obligation_revision(db, obligation_id):
    return db.scalar(select(func.max(FundingObligationSourceRevision.number)).where(
        FundingObligationSourceRevision.obligation_id == obligation_id
    ))


@app.post(COMPARE_PATH + "/auflagenquelle", dependencies=[Depends(check_csrf)])
async def funding_obligation_source_record(project_id: UUID, procedure_id: UUID, request: Request,
                                           user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope = access(db, user)
    project = project_for(db, scope, project_id)
    procedure_in_project(db, project, procedure_id)
    if project.applicant_id not in scope.review:
        raise HTTPException(403)
    form = await request.form()
    keys = {"version", "before", "after", "auflage", "csrf"}
    withdrawing = form.getlist("action") == ["withdraw"]
    if withdrawing:
        keys.update(("action", "withdrawal_reason"))
    if set(form) != keys or any(len(form.getlist(key)) != 1 or not isinstance(form[key], str) for key in keys):
        raise HTTPException(422, "Genau eine Auflage und einen bestätigten Vergleich angeben.")
    reason = form.get("withdrawal_reason") if withdrawing else None
    if withdrawing and reason not in OBLIGATION_WITHDRAW_REASONS:
        raise HTTPException(422, "Bitte einen Rücknahmegrund wählen.")
    version = project.version
    if form["version"] != str(version):
        raise HTTPException(409, "Vorhabenstand geändert. Bitte neu laden.")
    try:
        # The same guard as comparison withdrawal and transcription correction.
        guard = db.execute(update(FundingProject).where(
            FundingProject.id == project.id, FundingProject.version == version
        ).values(version=version).execution_options(synchronize_session=False))
        if guard.rowcount != 1:
            raise HTTPException(409, "Vorhabenstand geändert. Bitte neu laden.")
        scope = access(db, user)
        project = project_for(db, scope, project_id)
        if project.applicant_id not in scope.review:
            raise HTTPException(404)
        procedure = procedure_in_project(db, project, procedure_id)
        comparison = selected_comparison(db, user, procedure, form)
        if not comparison:
            raise HTTPException(404)
        before, after = (part[0].id for part in comparison)
        saved = db.get(FundingDeadlineComparison, (before, after), populate_existing=True)
        withdrawal = db.get(FundingDeadlineComparisonWithdrawal, (before, after), populate_existing=True)
        obligation, current, next_number = exact_obligation_comparison(
            db, user, procedure, form, comparison, saved=saved, withdrawal=withdrawal,
            corrected=corrected_comparison_ids(db, comparison), writing=True,
        )
        if not comparison_is_independent(user, comparison):
            raise HTTPException(403, "Abschriften nicht selbst als Quellenwechsel bestätigen.")
        if db.get(FundingDeadlineConfirmationWithdrawal, after, populate_existing=True):
            raise HTTPException(409, "Die neue Belegangabe muss erneut geprüft werden.")
        oid = obligation.id
        if withdrawing:
            if current is None or latest_obligation_revision(db, oid) != current.number:
                raise HTTPException(409, "Nur der letzte festgehaltene Quellenwechsel kann zurückgenommen werden.")
            event = db.get(FundingObligationSourceWithdrawal, (oid, current.number), populate_existing=True)
            if event is None:
                db.add(FundingObligationSourceWithdrawal(obligation_id=oid, number=current.number,
                                                         reason=reason, withdrawn_by_id=user.id))
                db.commit()
            elif event.reason != reason:
                raise HTTPException(409, "Der Quellenwechsel ist bereits zurückgenommen.")
            else:
                db.rollback()
        elif current is None:
            db.add(FundingObligationSourceRevision(obligation_id=oid, number=next_number, before_id=before,
                                                   after_id=after, confirmed_by_id=user.id))
            db.commit()
        elif db.get(FundingObligationSourceWithdrawal, (oid, current.number), populate_existing=True):
            raise HTTPException(409, "Der Quellenwechsel ist zurückgenommen. Bitte erneut fachlich prüfen.")
        else:
            db.rollback()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Quellenwechsel nicht gespeichert. Bitte neu laden.") from None
    return redirect(f"{ROOT}/{project_id.hex}/verfahren/{procedure_id.hex}/fristvergleich?"
                    + urlencode({"before": before, "after": after, "auflage": oid}))


def deadline_source(db, user, procedure, draft_id):
    # A missing, foreign, inaccessible or no-longer-identical file is indistinguishable.
    if "dms" not in enabled_modules():
        raise HTTPException(404)
    source = db.get(FundingEvidenceDraft, draft_id.hex, populate_existing=True)
    if source is None or source.procedure_id != procedure.id or source.kind not in DEADLINE_SOURCE_TYPES:
        raise HTTPException(404)
    try:
        evidence_file(db, user, source)
    except HTTPException as exc:
        if exc.status_code not in (403, 404):
            raise
        raise HTTPException(404) from None
    return source


@app.post(EVIDENCE_PATH + "/{draft_id}/frist-entwuerfe", dependencies=[Depends(check_csrf)])
async def funding_deadline_draft_create(project_id: UUID, procedure_id: UUID, draft_id: UUID, request: Request,
                                        user: User = Depends(current_user), db: Session = Depends(get_db)):
    return await create_deadline_draft(project_id, procedure_id, draft_id, request, user, db)


@app.post(EVIDENCE_PATH + "/{draft_id}/frist-entwuerfe/{previous_id}/korrektur",
          dependencies=[Depends(check_csrf)])
async def funding_deadline_correction_create(project_id: UUID, procedure_id: UUID, draft_id: UUID,
                                              previous_id: UUID, request: Request,
                                              user: User = Depends(current_user), db: Session = Depends(get_db)):
    return await create_deadline_draft(project_id, procedure_id, draft_id, request, user, db,
                                       previous_id=previous_id.hex)


def checked_predecessor(db, source, previous_id):
    previous = db.get(FundingDeadlineDraft, previous_id, populate_existing=True)
    if (previous is None or previous.evidence_id != source.id
            or db.get(FundingDeadlineReview, previous_id) is None):
        raise HTTPException(404)
    return previous


async def create_deadline_draft(project_id, procedure_id, draft_id, request, user, db, *, previous_id=None):
    scope, project = editable_project(db, user, project_id)
    procedure = procedure_in_project(db, project, procedure_id)
    source = deadline_source(db, user, procedure, draft_id)
    if previous_id is not None:
        checked_predecessor(db, source, previous_id)
    form = await request.form()
    keys = ("version", "due_on", "citation")

    def invalid(status, message):
        return detail(request, user, db, scope, project, status=status, fields={},
                      deadline_retry=previous_id or source.id, deadline_error=message,
                      deadline_fields={"due_on": bounded(form, "due_on", 10)[:10],
                                       "citation": bounded(form, "citation", 160)[:160]})

    if any(len(form.getlist(key)) != 1 or not isinstance(form[key], str) for key in keys):
        return invalid(422, "Datum und Fundstelle jeweils genau einmal angeben.")
    version = allowed_int(form["version"])
    if version != project.version:
        return invalid(409, "Der Vorhabenstand wurde geändert. Angaben prüfen und erneut speichern.")
    citation = bounded(form, "citation", 160)
    try:
        due_on = _draft_date(bounded(form, "due_on", 10))
        if due_on is None or not 1 <= len(citation) <= 160 or any(ord(c) < 32 for c in citation):
            raise ValueError
    except ValueError:
        return invalid(422, "Ein konkretes Kalenderdatum und seine Fundstelle im Bescheid angeben.")

    # Serialize same-project writes without updating the project's review/version
    # or visible timeline. Nothing outside the DMS-scoped view signals this draft.
    guard = db.execute(update(FundingProject).where(
        FundingProject.id == project.id, FundingProject.version == version
    ).values(version=version).execution_options(synchronize_session=False))
    if guard.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Vorhabenstand geändert. Bitte neu laden und erneut prüfen.")
    scope = access(db, user)
    if project.applicant_id not in scope.capture or scope.unit_body.get(project.unit_id) != project.applicant_id:
        db.rollback()
        raise HTTPException(404)
    source = deadline_source(db, user, procedure, draft_id)
    same_draft = db.scalar(select(FundingDeadlineDraft.id).where(
        FundingDeadlineDraft.evidence_id == source.id,
        FundingDeadlineDraft.due_on == due_on,
        FundingDeadlineDraft.citation == citation,
    ))
    destination = f"{ROOT}/{project.id}#procedure-{procedure.id}"
    if previous_id is not None:
        checked_predecessor(db, source, previous_id)
        existing = db.get(FundingDeadlineCorrection, previous_id, populate_existing=True)
        if existing is not None:
            current_id = existing.successor_id
            db.rollback()
            if same_draft == current_id:
                return redirect(destination)
            return invalid(409, "Zu dieser Abschrift gibt es bereits eine Korrektur. Bitte den aktuellen Stand prüfen.")
        if same_draft is not None:
            db.rollback()
            return invalid(409, "Datum und Fundstelle sind schon erfasst. Eine Korrektur muss eine neue Abschrift sein.")
    elif same_draft is not None:
        db.rollback()
        return redirect(destination)
    new_draft = FundingDeadlineDraft(evidence_id=source.id, due_on=due_on,
                                     citation=citation, created_by_id=user.id)
    try:
        db.add(new_draft)
        if previous_id is not None:
            db.flush()
            db.add(FundingDeadlineCorrection(previous_id=previous_id, successor_id=new_draft.id))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Fristentwurf nicht gespeichert. Bitte den aktuellen Stand prüfen.") from None
    return redirect(destination)



@app.post(EVIDENCE_PATH + "/{draft_id}/frist-entwuerfe/{deadline_id}/pruefung",
          dependencies=[Depends(check_csrf)])
async def funding_deadline_review(project_id: UUID, procedure_id: UUID, draft_id: UUID, deadline_id: UUID,
                                  request: Request, user: User = Depends(current_user),
                                  db: Session = Depends(get_db)):
    scope = access(db, user)
    project = project_for(db, scope, project_id)
    if project.applicant_id not in scope.review:
        raise HTTPException(403)
    procedure = procedure_in_project(db, project, procedure_id)
    deadline_source(db, user, procedure, draft_id)
    reviewable = db.get(FundingDeadlineDraft, deadline_id.hex)
    if reviewable is None or reviewable.evidence_id != draft_id.hex:
        raise HTTPException(404)
    if reviewable.created_by_id is None or reviewable.created_by_id == user.id:
        raise HTTPException(403, "Prüfung erfordert eine andere Person als die Erfassung.")
    form = await request.form()
    versions = form.getlist("version")
    if len(versions) != 1 or str(versions[0]) != str(project.version):
        raise HTTPException(409, "Vorhabenstand geändert. Bitte neu laden und erneut prüfen.")
    # Serialize with evidence drafts and project updates without exposing a
    # review via project version, aggregate counts or the general timeline.
    guard = db.execute(update(FundingProject).where(
        FundingProject.id == project.id, FundingProject.version == project.version
    ).values(version=project.version).execution_options(synchronize_session=False))
    if guard.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Vorhabenstand geändert. Bitte neu laden und erneut prüfen.")
    scope = access(db, user)
    if project.applicant_id not in scope.review or scope.unit_body.get(project.unit_id) != project.applicant_id:
        db.rollback()
        raise HTTPException(404)
    deadline_source(db, user, procedure, draft_id)
    reviewable = db.get(FundingDeadlineDraft, deadline_id.hex, populate_existing=True)
    if reviewable is None or reviewable.evidence_id != draft_id.hex:
        raise HTTPException(404)
    if reviewable.created_by_id is None or reviewable.created_by_id == user.id:
        raise HTTPException(403, "Prüfung erfordert eine andere Person als die Erfassung.")
    if db.get(FundingDeadlineReview, reviewable.id) is None:
        db.add(FundingDeadlineReview(deadline_id=reviewable.id, reviewed_by_id=user.id))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Prüfung nicht gespeichert. Bitte den aktuellen Stand prüfen.") from None
    else:
        db.rollback()
    return redirect(f"{ROOT}/{project.id}#procedure-{procedure.id}")


@app.post(EVIDENCE_PATH + "/{draft_id}/frist-entwuerfe/{deadline_id}/festhalten",
          dependencies=[Depends(check_csrf)])
async def funding_deadline_confirmation_create(project_id: UUID, procedure_id: UUID, draft_id: UUID,
                                               deadline_id: UUID, request: Request,
                                               user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope = access(db, user)
    project = project_for(db, scope, project_id)
    if project.applicant_id not in scope.review:
        raise HTTPException(403)
    procedure = procedure_in_project(db, project, procedure_id)
    # Check the canonical source before the write and decide only after the
    # shared project guard. No date or citation is accepted from the client.
    deadline_source(db, user, procedure, draft_id)
    form = await request.form()
    versions = form.getlist("version")
    if len(versions) != 1 or versions[0] != str(project.version):
        raise HTTPException(409, "Vorhabenstand geändert. Bitte neu laden und erneut prüfen.")
    action = form.getlist("deadline_action")
    reason = form.getlist("date_withdrawal_reason")
    withdrawing = action == ["withdraw"]
    if withdrawing:
        if form.getlist("deadline_confirmation") or len(reason) != 1 or not isinstance(reason[0], str) or reason[0] not in DATE_WITHDRAW_REASONS:
            raise HTTPException(422, "Wählen Sie genau einen Grund für die Rücknahme.")
    elif action or reason or form.getlist("deadline_confirmation") != ["yes"]:
        raise HTTPException(422, "Bestätigen Sie ausdrücklich, dass dieses belegte Datum festgehalten werden soll.")
    guard = db.execute(update(FundingProject).where(
        FundingProject.id == project.id, FundingProject.version == project.version
    ).values(version=project.version).execution_options(synchronize_session=False))
    if guard.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "Vorhabenstand geändert. Bitte neu laden und erneut prüfen.")
    scope = access(db, user)
    if project.applicant_id not in scope.review or scope.unit_body.get(project.unit_id) != project.applicant_id:
        raise HTTPException(404)
    procedure = procedure_in_project(db, project, procedure_id)
    deadline_source(db, user, procedure, draft_id)
    item = db.get(FundingDeadlineDraft, deadline_id.hex, populate_existing=True)
    if item is None or item.evidence_id != draft_id.hex or db.get(FundingDeadlineReview, item.id) is None:
        raise HTTPException(404)
    if item.created_by_id is None or item.created_by_id == user.id:
        raise HTTPException(403, "Bestätigung erfordert eine andere Person als die Erfassung.")
    confirmation = db.get(FundingDeadlineConfirmation, item.id, populate_existing=True)
    withdrawal = db.get(FundingDeadlineConfirmationWithdrawal, item.id, populate_existing=True) if confirmation else None
    event = None
    if withdrawing:
        if confirmation is None:
            raise HTTPException(409, "Nur ein festgehaltenes Datum kann zurückgenommen werden.")
        if withdrawal is None:
            event = FundingDeadlineConfirmationWithdrawal(deadline_id=item.id, withdrawn_by_id=user.id, reason=reason[0])
    else:
        if withdrawal is not None:
            raise HTTPException(409, "Dieses Festhalten wurde zurückgenommen und kann nicht erneut bestätigt werden.")
        if db.get(FundingDeadlineCorrection, item.id, populate_existing=True) is not None:
            raise HTTPException(409, "Die Abschrift wurde korrigiert. Prüfen Sie die neue Abschrift.")
        if confirmation is None:
            event = FundingDeadlineConfirmation(deadline_id=item.id, confirmed_by_id=user.id)
    if event is not None:
        db.add(event)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "Datum nicht gespeichert. Bitte den aktuellen Stand prüfen.") from None
    else:
        db.rollback()
    return redirect(f"{ROOT}/{project_id.hex}#deadline-{deadline_id.hex}")


def obligation_signer():
    return URLSafeTimedSerializer(settings.secret_key, salt="takt-funding-obligation-v1",
                                  signer_kwargs={"digest_method": sha256})


def visible_obligations(db, current_confirmations):
    grouped = {}
    if current_confirmations:
        for row in db.scalars(select(FundingObligation).where(
            FundingObligation.deadline_id.in_(current_confirmations)
        ).order_by(FundingObligation.created_at, FundingObligation.id)):
            grouped.setdefault(row.deadline_id, []).append(row)
    return grouped


def current_obligation_source(db, user, procedure, draft_id, deadline_id):
    source = deadline_source(db, user, procedure, draft_id)
    current = db.scalar(select(FundingDeadlineDraft.id).join(
        FundingDeadlineConfirmation, FundingDeadlineConfirmation.deadline_id == FundingDeadlineDraft.id
    ).where(
        FundingDeadlineDraft.id == deadline_id.hex, FundingDeadlineDraft.evidence_id == source.id,
        ~select(FundingDeadlineCorrection.previous_id).where(
            FundingDeadlineCorrection.previous_id == FundingDeadlineDraft.id).exists(),
        ~select(FundingDeadlineConfirmationWithdrawal.deadline_id).where(
            FundingDeadlineConfirmationWithdrawal.deadline_id == FundingDeadlineDraft.id).exists(),
    ))
    if current is None:
        raise HTTPException(404)


@app.post(EVIDENCE_PATH + "/{draft_id}/frist-entwuerfe/{deadline_id}/auflagen",
          dependencies=[Depends(check_csrf)])
async def funding_obligation_create(project_id: UUID, procedure_id: UUID, draft_id: UUID,
                                    deadline_id: UUID, request: Request,
                                    user: User = Depends(current_user), db: Session = Depends(get_db)):
    scope, project = editable_project(db, user, project_id)
    procedure = procedure_in_project(db, project, procedure_id)
    current_obligation_source(db, user, procedure, draft_id, deadline_id)
    form = await request.form()
    keys = {"version", "kind", "title", "submission", "csrf"}
    if set(form) != keys or any(len(form.getlist(key)) != 1 or not isinstance(form[key], str) for key in keys):
        raise HTTPException(422, "Art und Bezeichnung der Auflage jeweils einmal angeben.")
    version = allowed_int(form["version"])
    if version != project.version:
        raise HTTPException(409, "Vorhabenstand geändert. Bitte neu laden.")
    kind = form["kind"]
    title = bounded(form, "title", 160)
    if kind not in OBLIGATION_KINDS or not 1 <= len(title) <= 160 or any(ord(char) < 32 for char in title):
        raise HTTPException(422, "Gültige Art und Bezeichnung der Auflage angeben.")
    expected = [user.id, project.id, version, procedure.id, draft_id.hex, deadline_id.hex]
    try:
        if len(form["submission"]) > 500:
            raise ValueError
        data = obligation_signer().loads(form["submission"], max_age=OBLIGATION_FORM_MAX_AGE)
        if not isinstance(data, list) or len(data) != 7 or data[:6] != expected:
            raise ValueError
        obligation_id = UUID(data[6]).hex
    except (BadData, ValueError, TypeError, AttributeError):
        raise HTTPException(409, "Formular abgelaufen oder unpassend. Bitte neu laden.") from None

    try:
        # Same guard as source review, correction and withdrawal; no change to
        # project version or project-wide history that could reveal the source.
        guard = db.execute(update(FundingProject).where(
            FundingProject.id == project.id, FundingProject.version == version
        ).values(version=version).execution_options(synchronize_session=False))
        if guard.rowcount != 1:
            raise HTTPException(409, "Vorhabenstand geändert. Bitte neu laden.")
        scope = access(db, user)
        project = project_for(db, scope, project_id)
        if project.applicant_id not in scope.capture:
            raise HTTPException(404)
        procedure = procedure_in_project(db, project, procedure_id)
        current_obligation_source(db, user, procedure, draft_id, deadline_id)
        current = db.get(FundingObligation, obligation_id, populate_existing=True)
        if current is not None:
            if (current.deadline_id, current.created_by_id, current.kind, current.title) != (
                deadline_id.hex, user.id, kind, title
            ):
                raise HTTPException(409, "Das Formular wurde bereits für eine andere Auflage verwendet.")
            db.rollback()
        else:
            db.add(FundingObligation(id=obligation_id, deadline_id=deadline_id.hex,
                                     kind=kind, title=title, created_by_id=user.id))
            db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Auflage nicht gespeichert. Bitte den aktuellen Stand prüfen.") from None
    return redirect(f"{ROOT}/{project_id.hex}#obligation-{obligation_id}")
