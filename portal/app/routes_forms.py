"""Seiten des Formularservers: Verwaltung, Baukasten, Teilen, Auswertung und Ausfüllen."""

import hashlib
import hmac
import json
import re
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import Depends, Form as FormField, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from . import applications as apps, fees, formio, forms as fm, payments, shortlinks as sl, worker, ai_provider, ai_knowledge, ai_task_routing, form_ai
from .db import LOCAL_TZ, SessionLocal, Form, FormInvite, FormResponse, FormShare, FormBlock, Group, User, get_settings, to_local, utcnow
from .ai_models import AIProvider
from .config import settings
from .main import (
    app, check_csrf, current_user, enabled_modules, flash, get_db, rate_limit, redirect, render, require, session_user,
)
from .planning import parse_emails
from .security import csrf_token, new_link_token
from . import form_lifecycle as lifecycle, form_fill_drafts as drafts, form_draft_files

forms_user = require("forms")


SAFE_MIME = {"application/pdf", "text/plain", "text/csv", "application/zip", "application/msword",
             "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
             "application/vnd.ms-excel", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
             "application/vnd.oasis.opendocument.text", "application/vnd.oasis.opendocument.spreadsheet"}


def _form(db: Session, form_id: int, user: User, need: int) -> tuple[Form, int]:
    """Formular mit Zugriffsprüfung. need: fm.VIEW, fm.INVITE, fm.EDIT oder fm.OWNER."""
    form = db.get(Form, form_id)
    level = fm.access_level(db, form, user) if form is not None else 0
    if level == 0 or form.deleted_at:
        raise HTTPException(404, "Formular nicht gefunden.")
    if form.archived_at and need >= fm.INVITE:
        raise HTTPException(409, "Archiviertes Formular: Zum Bearbeiten zuerst wiederherstellen.")
    if level < need:
        raise HTTPException(403, "Für diese Aktion reicht Ihre Freigabe für das Formular nicht aus.")
    return form, level


def _parse_local(value: str) -> datetime | None:
    try:
        local = datetime.fromisoformat(value) if value else None
    except ValueError:
        return None
    return local.replace(tzinfo=LOCAL_TZ).astimezone(timezone.utc).replace(tzinfo=None) if local else None


def _ctx(db: Session, form: Form, tab: str, level: int) -> dict:
    """Gemeinsame Angaben für die Kopfzeile mit Reitern."""
    return {"form": form, "tab": tab, "level": level, "levels": fm.LEVELS, "is_open": fm.is_open(form), "public_url": fm.public_link(form),
            "response_count": db.scalar(select(func.count(FormResponse.id)).where(FormResponse.form_id == form.id)),
            "types": fm.TYPES, "uses_blocks": any(i.get("type") == "block" for i in fm.raw_schema(form))}


# --- Übersicht -----------------------------------------------------------------

@app.get("/forms")
def forms_list(request: Request, all: str = "", state: str = "active", user: User = Depends(current_user), db: Session = Depends(get_db)):
    show_all = user.is_admin and all == "1"
    state = state if state in ("active", "archive", "trash") else "active"
    own = []
    if user.can("forms"):
        q = select(Form).options(joinedload(Form.owner)).order_by(Form.updated_at.desc())
        if state == "trash":
            q = q.where(Form.deleted_at.is_not(None))
        elif state == "archive":
            q = q.where(Form.deleted_at.is_(None), Form.archived_at.is_not(None))
        else:
            q = q.where(Form.deleted_at.is_(None), Form.archived_at.is_(None))
        if not show_all:
            q = q.where(Form.owner_id == user.id)
        own = db.scalars(q).all()
    shared = [] if show_all or state == "trash" else [(f, lvl) for f, lvl in fm.shared_with(db, user) if not f.deleted_at and bool(f.archived_at) == (state == "archive")]
    counts = dict(db.execute(select(FormResponse.form_id, func.count(FormResponse.id))
                             .group_by(FormResponse.form_id)).all())
    return render(request, "forms.html", user, forms=own, shared=shared, counts=counts, show_all=show_all,
                  is_open=fm.is_open, levels=fm.LEVELS, state=state, can_manage=lifecycle.can_manage)


@app.post("/forms", dependencies=[Depends(check_csrf)])
def forms_create(request: Request, title: str = FormField(...), kind: str = FormField("survey"),
                 user: User = Depends(forms_user), db: Session = Depends(get_db)):
    application = kind == "application"
    items = fm.template_items()
    if application:   # Anträge brauchen eine Adresse für Bestätigung und Rückfragen
        items[1]["required"] = True
    form = Form(owner_id=user.id, title=" ".join(title.split())[:255] or "Neues Formular",
                schema_json=json.dumps(items, ensure_ascii=False), kind="application" if application else "survey",
                confirm_mail=application, confirm_pdf=application, active=False)
    db.add(form)
    db.commit()
    flash(request, "Online-Antrag angelegt. Legen Sie die Fragen fest und danach im Reiter „Antrag“ Aktenzeichen, "
                   "Zuständigkeit und Katalogeintrag." if application else
          "Formular angelegt. Fügen Sie links Fragen und Überschriften hinzu.")
    return redirect(f"/forms/{form.id}")


@app.get("/forms/inbox")
def forms_inbox(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)):
    invites = [i for i in fm.user_invites(db, user) if i.form is not None]
    answered = fm.completed_form_ids(db, user, invites)
    return _private_draft_page(render(request, "forms_inbox.html", user, invites=invites, answered=answered,
                                      is_open=fm.is_open, link=fm.invite_link, account_drafts=drafts.own_open(db, user)))


# --- Baukasten -------------------------------------------------------------------

@app.get("/forms/new")
def form_new_proposal(request: Request, agent_plan: str, agent_step: int = 0,
                      user: User = Depends(forms_user), db: Session = Depends(get_db)):
    from . import agent_drafts, agent_forms
    from .routes_agent import _access

    _access(user)
    _, action = agent_drafts.load(request, user, agent_plan, agent_step)
    if action["tool"] != "create_form":
        raise HTTPException(409, "Dieser Vorschlag gehört in einen anderen Programmbereich.")
    agent_forms.validate(db, user, action)
    response = render(
        request, "form_builder.html", user, form=Form(title="Neuer Formularentwurf", description=""),
        types=fm.TYPES, schema=[], subtypes=fm.SUBTYPES, max_file_mb=fm.MAX_FILE_MB,
        agent_new=True, **builder_extras(db, user),
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/forms/{form_id}")
def form_builder(request: Request, form_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.EDIT)
    return _render_builder(request, db, user, form, level)


def _form_ai_default(db):
    legacy = db.scalar(select(AIProvider).where(
        AIProvider.active.is_(True), AIProvider.text_key_enc != "").order_by(AIProvider.id))
    try:
        provider = ai_task_routing.select_provider(db, "form_draft", fallback=legacy)
    except ai_provider.AIProviderError:
        return None
    return provider if _form_ai_ready(provider) else None


def _form_ai_ready(provider):
    return bool(provider and provider.active and provider.text_key_enc and provider.model_id.strip())


def _form_ai_scope(request, user, form, choice, provider):
    # The browser can submit only the exact recipient/model shown in this builder.
    payload = json.dumps([
        "form-ai-provider-v1", user.id, csrf_token(request.session), form.id, choice,
        provider.id, provider.name, provider.base_url, provider.model_id,
        provider.allow_private, provider.text_key_enc,
    ], ensure_ascii=False, separators=(",", ":")).encode()
    return hmac.new(settings.secret_key.encode(), payload, hashlib.sha256).hexdigest()


def _render_builder(request, db, user, form, level, *, proposed=None, **extra):
    ai_allowed = "ai" in enabled_modules() and user.can("ai_chat")
    choices = []
    default = _form_ai_default(db) if ai_allowed else None

    def option(choice, provider):
        return {"id": choice, "name": provider.name, "model": provider.model_id,
                "scope": _form_ai_scope(request, user, form, choice, provider)}

    if default:
        choices.append(option(0, default))
    if ai_allowed:
        for provider in db.scalars(select(AIProvider).where(
            AIProvider.active.is_(True), AIProvider.text_key_enc != "").order_by(AIProvider.name, AIProvider.id)):
            if (_form_ai_ready(provider)
                    and (not default or (provider.id, provider.model_id) != (default.id, default.model_id))):
                choices.append(option(provider.id, provider))
    return render(request, "form_builder.html", user, **_ctx(db, form, "build", level),
                  schema=fm.raw_schema(form) if proposed is None else proposed,
                  subtypes=fm.SUBTYPES, max_file_mb=fm.MAX_FILE_MB,
                  ai_allowed=ai_allowed, ai_providers=choices, ai_has_default=default is not None,
                  ai_knowledge_allowed=(ai_allowed and user.can("ai_knowledge")
                                        and get_settings(db).get("ai_knowledge_enabled") == "1"),
                  **builder_extras(db, user), **extra)


def builder_extras(db, user: User | None = None) -> dict:
    """Zusätzliche Daten für den Baukasten (Reihenfolge als Listen, weil tojson Schlüssel sortiert)."""
    from .db import FormBlock
    from .profiles import options as profile_options
    blocks = {}
    for b in db.scalars(select(FormBlock).order_by(FormBlock.name)):
        try:
            children = json.loads(b.schema_json or "[]")
        except ValueError:
            children = []
        blocks[str(b.id)] = {"id": b.id, "name": b.name, "icon": b.icon, "description": b.description,
                             "items": [{"id": c.get("id"), "type": c.get("type"), "title": c.get("title", ""),
                                        "options": c.get("options", [])} for c in children if isinstance(c, dict)]}
    return {"profile_options": profile_options(), "cond_ops": list(fm.COND_OPS.items()), "widths": list(fm.WIDTHS.items()),
            "hidden_types": fm.HIDDEN_TYPES, "blocks": blocks,
            "block_order": [b["id"] for b in sorted(blocks.values(), key=lambda b: b["name"].lower())],
            "can_blocks": bool(user and user.can("formblocks"))}


_FORM_AI_FAILURES = {
    "timeout": "Das KI-Modell hat nicht rechtzeitig geantwortet. Versuchen Sie es erneut.",
    "truncated": "Das KI-Modell hat den Vorschlag nicht fertiggestellt. Fordern Sie weniger Bausteine auf einmal an.",
    "context_limit": "Der Auftrag und der aktuelle Aufbau sind für das Modell zusammen zu umfangreich. Kürzen Sie den Auftrag oder teilen Sie ihn auf.",
    "blocked": "Der Modellanbieter hat den Entwurf nicht freigegeben. Prüfen Sie den Auftrag oder bearbeiten Sie das Formular ohne KI.",
    "unexpected_tool": "Das KI-Modell hat statt eines Formularentwurfs eine nicht unterstützte Aktion vorgeschlagen. Es wurde keine Aktion ausgeführt.",
    "unavailable": "Der Modellanbieter ist gerade nicht erreichbar. Versuchen Sie es später erneut.",
    "rate_limit": "Das Anfragelimit des Modellanbieters ist erreicht. Versuchen Sie es später erneut.",
    "access": "Der Modellanbieter lehnt den Zugriff ab. Die Administration kann den KI-Zugang prüfen.",
    "not_found": "Das ausgewählte Modell ist beim Anbieter nicht verfügbar. Die Administration kann die Zuweisung prüfen.",
    "request_format": "Der Modellanbieter akzeptiert die Anfrage in diesem Format nicht. Die Administration kann die Modellkonfiguration prüfen.",
}


@app.post("/forms/{form_id:int}/ai-draft", dependencies=[Depends(check_csrf)])
async def form_ai_draft(
    request: Request, form_id: int, prompt: str = FormField(""),
    mode: str = FormField("append"), current_json: str = FormField("[]"),
    form_title: str = FormField(""), form_description: str = FormField(""),
    provider_id: int = FormField(0), provider_scope: str = FormField(""),
    include_knowledge: str = FormField(""),
    user: User = Depends(current_user), db: Session = Depends(get_db),
):
    """Read-only, authorized generation; result must be reviewed and saved in the existing builder."""
    existing_form, _level = _form(db, form_id, user, fm.EDIT)
    if "ai" not in enabled_modules() or not user.can("ai_chat"):
        raise HTTPException(403, "Für den KI-Formularassistenten fehlt die Berechtigung.")
    prompt = prompt.strip()
    if not prompt or len(prompt) > form_ai.MAX_PROMPT or mode not in ("append", "replace"):
        raise HTTPException(400, "Bitte einen Auftrag mit höchstens 6.000 Zeichen und einen gültigen Modus eingeben.")
    if len(current_json) > form_ai.MAX_CURRENT_BYTES:
        raise HTTPException(413, "Der übermittelte Formularentwurf ist zu groß.")
    try:
        current_raw = json.loads(current_json)
    except ValueError:
        raise HTTPException(400, "Der aktuelle Formularentwurf ist kein gültiges JSON.") from None
    if not isinstance(current_raw, list) or len(current_raw) > 500:
        raise HTTPException(400, "Die aktuelle Formularstruktur ist ungültig.")
    current = fm.clean_schema(current_raw)
    if len(current) != len(current_raw):
        raise HTTPException(400, "Ein aktuelles Formularelement konnte nicht gelesen werden.")
    provider = db.get(AIProvider, provider_id) if provider_id else _form_ai_default(db)
    if (not _form_ai_ready(provider) or not re.fullmatch(r"[a-f0-9]{64}", provider_scope)
            or not hmac.compare_digest(provider_scope, _form_ai_scope(request, user, existing_form, provider_id, provider))):
        raise HTTPException(409, "Die KI-Modellauswahl ist nicht mehr aktuell. Es wurde nichts an die KI gesendet. "
                                 "Sichern Sie Ihre Änderungen vor dem Neuladen und prüfen Sie dann das Modell erneut.")
    rate_limit(request, "ki-form-draft", limit=8, window=600, key=str(user.id))
    blocks = []
    for block in db.scalars(select(FormBlock).order_by(FormBlock.name).limit(50)):
        blocks.append({"id": block.id, "name": block.name, "description": block.description[:240] if block.description else ""})
    # Optionales TAKT-Wissen wird ausschließlich nach ausdrücklichem Opt-in und ACL-Prüfung ergänzt.
    sources = (ai_knowledge.retrieve(db, user, prompt, limit=4)
               if include_knowledge == "1" and user.can("ai_knowledge") else [])
    knowledge = ai_knowledge.context_text(sources)
    messages = form_ai.messages(
        prompt, form_title=form_title or existing_form.title,
        form_description=form_description or existing_form.description or "",
        current=current, mode=mode, blocks=blocks, knowledge=knowledge,
    )
    try:
        answer = await ai_provider.complete(provider, messages, max_tokens=4096)
    except (ai_provider.AIProviderError, TimeoutError) as exc:
        message = _FORM_AI_FAILURES.get(ai_provider.failure_kind(exc), "Das KI-Modell hat keinen nutzbaren Formularentwurf geliefert.")
        raise HTTPException(502, message) from None
    try:
        draft = form_ai.parse_result(answer, current, mode, {b["id"] for b in blocks})
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return JSONResponse({**draft, "mode": mode, "model": provider.name,
                         "model_id": provider.model_id, "question_count": len(fm.questions(draft["items"])),
                         "sources": [{"title": s["title"], "url": s["url"]} for s in sources]},
                        headers={"Cache-Control": "no-store"})


@app.post("/forms/{form_id}/schema", dependencies=[Depends(check_csrf)])
def form_save_schema(request: Request, form_id: int, title: str = FormField(""), description: str = FormField(""),
                     items_json: str = FormField("[]"), workflow_ack: str = FormField(""),
                     user: User = Depends(current_user), db: Session = Depends(get_db)):
    from .workflow_schema_review import schema_impact

    form, level = _form(db, form_id, user, fm.EDIT)
    items = fm.clean_schema(items_json)
    rule_errors = fm.form_validation.schema_errors(items)
    if rule_errors:
        labels = {i['id']: i.get('title') or fm.TYPES[i['type']][0] for i in items}
        raise HTTPException(400, ' · '.join(f"{labels[qid]}: {message}" for qid, message in rule_errors.items()))
    values = fm.schema_values(title, description, items)
    values["title"] = values["title"] or form.title
    impact = schema_impact(db, form, items)
    if impact or workflow_ack:
        # The second submit confirms only this account, exact saved baseline,
        # exact edit and exact set of affected process definitions.
        confirmation_data = json.dumps([
            "form-workflow-schema-v1", user.id, form.id, form.updated_at.isoformat(),
            form.schema_json, values["title"], values["description"], values["schema_json"], impact,
        ], ensure_ascii=False, separators=(",", ":")).encode()
        expected = hmac.new(settings.secret_key.encode(), confirmation_data, hashlib.sha256).hexdigest()
        if not (re.fullmatch(r"[a-f0-9]{64}", workflow_ack) and hmac.compare_digest(workflow_ack, expected)):
            response = _render_builder(request, db, user, form, level, proposed=items,
                                       proposed_title=values["title"], proposed_description=values["description"],
                                       workflow_impact=impact, workflow_ack=expected,
                                       workflow_scope_visible=("applications" in enabled_modules()
                                                               and user.can("processes")))
            response.headers["Cache-Control"] = "private, no-store"
            return response
    for key, value in values.items():
        setattr(form, key, value)
    db.commit()
    flash(request, f"Formular gespeichert ({len(fm.questions(items))} Fragen, {len(fm.pages(items))} Seite(n)).")
    return redirect(f"/forms/{form.id}")


@app.get("/forms/{form_id}/preview")
def form_preview(request: Request, form_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.VIEW)
    return _fill_page(request, form, preview=True)


# --- Einstellungen ---------------------------------------------------------------

@app.get("/forms/{form_id}/settings")
def form_settings(request: Request, form_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.EDIT)
    expires = to_local(form.expires_at).strftime("%Y-%m-%dT%H:%M") if form.expires_at else ""
    fee = fees.config(form)
    fee_questions = [{"id": q["id"], "title": q.get("title") or q["type"], "type": q["type"],
                      "options": [o.get("label", "") for o in q.get("options") or []]}
                     for q in fm.questions(fm.schema(form)) if q["type"] in ("radio", "checkbox", "dropdown", "short", "scale")]
    return render(request, "form_settings.html", user, **_ctx(db, form, "settings", level), expires=expires, fee=fee,
                  fee_questions=fee_questions)


@app.post("/forms/{form_id}/settings", dependencies=[Depends(check_csrf)])
async def form_settings_save(request: Request, form_id: int, user: User = Depends(current_user),
                             db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.EDIT)
    data = await request.form()
    flag = lambda key: data.get(key) == "1"  # noqa: E731
    old_internal = form.internal
    form.internal = flag("internal")
    if form.active and not form.published_at:
        form.published_at = utcnow()
    form.active = flag("active")
    if form.active and not form.published_at:
        form.published_at = utcnow()
    form.expires_at = _parse_local(str(data.get("expires_at", "")))
    form.anonymous = flag("anonymous") and not form.internal
    old_days = form.draft_days
    choices = {str(days): days for days in drafts.RETENTION}
    form.draft_days = choices.get(data.get("draft_days"), 0) if not form.anonymous else 0
    if old_days and (old_days != form.draft_days or old_internal != form.internal):
        # Revoking or changing retention must not leave the previous copies behind.
        drafts.invalidate(db, form.id)
    form.multiple = flag("multiple")
    form.confirm_mail = flag("confirm_mail")
    form.review = flag("review")
    form.submit_message = str(data.get("submit_message", "")).replace("\r\n", "\n").strip()[:5000]
    form.notify = flag("notify")
    emails, bad = parse_emails(str(data.get("notify_to", "")))
    form.notify_to = ", ".join(emails)
    form.notify_answers = flag("notify_answers")
    form.notify_csv = flag("notify_csv")
    form.notify_json = flag("notify_json")
    from .form_mail import OPTIONS
    for option in OPTIONS:
        setattr(form, option, flag(option))
    if form.kind == "application":
        form.app_pdf = flag("notify_pdf")
    form.notify_scope = "all" if data.get("notify_scope") == "all" else "single"
    if data.get("fee_json"):
        try:
            form.fee_json = json.dumps(fees.clean(json.loads(str(data.get("fee_json"))), form), ensure_ascii=False)
        except ValueError:
            pass
    db.commit()
    if bad:
        flash(request, "Ungültige Adresse(n) ignoriert: " + ", ".join(bad), "error")
    flash(request, "Einstellungen gespeichert.")
    return redirect(f"/forms/{form.id}/settings")


# --- Teilen ----------------------------------------------------------------------

@app.get("/forms/{form_id}/share")
def form_share(request: Request, form_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.INVITE)
    users = db.scalars(select(User).where(User.active.is_(True)).order_by(User.name)).all()
    groups = db.scalars(select(Group).order_by(Group.name)).all()
    cfg = get_settings(db)
    return render(request, "form_share.html", user, **_ctx(db, form, "share", level), users=users, groups=groups,
                  invite_link=fm.invite_link, errors=sl.QR_ERRORS, mail_ready=bool(cfg.get("smtp_host")),
                  shortlink_url=("/shortlinks?" + "new=" + quote(fm.public_link(form) or "") + "&title="
                                 + quote(form.title) + "&next=" + quote(f"/forms/{form.id}/share") + "#neu")
                  if form.public_token else "")


@app.get("/forms/{form_id}/qr.{fmt}")
def form_qr(form_id: int, fmt: str, size: int = 10, dark: str = "#000000", light: str = "#ffffff",
            error: str = "m", border: int = 2, download: str = "", user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.INVITE)
    if not form.public_token:
        raise HTTPException(404, "Kein öffentlicher Link.")
    opts = sl.qr_options(fmt, size, dark, light, error, border)
    data, media = sl.qr_image(fm.public_link(form), opts)
    headers = {"Cache-Control": "private, max-age=60"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="qr-formular-{form.id}.{opts["fmt"]}"'
    return Response(data, media_type=media, headers=headers)


@app.post("/forms/{form_id}/public", dependencies=[Depends(check_csrf)])
def form_public(request: Request, form_id: int, action: str = FormField(...), user: User = Depends(current_user),
                db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.INVITE)
    if action == "enable" or action == "renew":
        form.public_token = new_link_token()
        form.published_at = form.published_at or utcnow()
        flash(request, "Öffentlicher Link erzeugt." if action == "enable" else
              "Neuer öffentlicher Link erzeugt. Der bisherige funktioniert nicht mehr.")
    elif action == "disable":
        form.public_token = None
        flash(request, "Öffentlicher Link abgeschaltet. Persönliche Einladungslinks gelten weiter.")
    db.commit()
    return redirect(f"/forms/{form.id}/share")


@app.post("/forms/{form_id}/invite", dependencies=[Depends(check_csrf)])
async def form_invite(request: Request, form_id: int, user: User = Depends(current_user),
                      db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.INVITE)
    data = await request.form()
    user_ids = [int(v) for v in data.getlist("users") if str(v).isdigit()]
    group_ids = [int(v) for v in data.getlist("groups") if str(v).isdigit()]
    emails, bad = parse_emails(str(data.get("emails", "")))
    if bad:
        flash(request, "Ungültige E-Mail-Adresse: " + ", ".join(bad), "error")
        return redirect(f"/forms/{form.id}/share")
    added, skipped, mail_ready = fm.invite(db, form, user, user_ids, group_ids, emails)
    if added or skipped:
        form.published_at = form.published_at or utcnow()
    db.commit()
    worker.wake()
    if not added and not skipped:
        flash(request, "Bitte Personen, Gruppen oder E-Mail-Adressen auswählen.", "error")
    else:
        flash(request, f"{added} Person(en) eingeladen" + (f", {skipped} waren schon eingeladen" if skipped else "") + "."
              + ("" if mail_ready else " Mailversand ist nicht eingerichtet: Bitte die persönlichen Links unten "
                                       "selbst weitergeben."))
    return redirect(f"/forms/{form.id}/share#einladungen")


@app.post("/forms/{form_id}/remind", dependencies=[Depends(check_csrf)])
def form_remind(request: Request, form_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.INVITE)
    count = fm.remind(db, form, user)
    db.commit()
    worker.wake()
    flash(request, f"Erinnerung an {count} Person(en) wird verschickt." if count else
          "Keine offenen Einladungen (oder Mailversand nicht eingerichtet).")
    return redirect(f"/forms/{form.id}/share#einladungen")


@app.post("/forms/{form_id}/invites/{invite_id}", dependencies=[Depends(check_csrf)])
def form_invite_action(request: Request, form_id: int, invite_id: int, action: str = FormField(...),
                       user: User = Depends(current_user), db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.INVITE)
    inv = db.get(FormInvite, invite_id)
    if inv is None or inv.form_id != form.id:
        raise HTTPException(404)
    if action == "delete":
        db.delete(inv)
        flash(request, f"Einladung für {inv.email} entfernt. Der persönliche Link funktioniert nicht mehr.")
    elif action == "resend" and not inv.submitted_at:
        fm.remind(db, form, user, [inv])
        flash(request, f"Erinnerung an {inv.email} wird verschickt.")
    db.commit()
    worker.wake()
    return redirect(f"/forms/{form.id}/share#einladungen")


@app.post("/forms/{form_id}/shares", dependencies=[Depends(check_csrf)])
async def form_share_add(request: Request, form_id: int, user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    """Formular im Portal für Personen oder Gruppen freigeben (nur Besitzer:in bzw. Admin)."""
    form, _ = _form(db, form_id, user, fm.OWNER)
    data = await request.form()
    level = int(data.get("level", 1)) if str(data.get("level", "1")).isdigit() else 1
    level = level if level in fm.LEVELS else 1
    added = 0
    for kind, ids in (("user", data.getlist("users")), ("group", data.getlist("groups"))):
        for raw in ids:
            if not str(raw).isdigit():
                continue
            target = int(raw)
            if kind == "user" and target == form.owner_id:
                continue
            existing = next((sh for sh in form.shares if (sh.user_id if kind == "user" else sh.group_id) == target), None)
            if existing:
                existing.level = level
            else:
                form.shares.append(FormShare(user_id=target if kind == "user" else None,
                                             group_id=target if kind == "group" else None, level=level))
            added += 1
    db.commit()
    flash(request, f"Freigabe für {added} Eintrag/Einträge gespeichert: {fm.LEVELS[level][0]}." if added else
          "Bitte Personen oder Gruppen auswählen.", "ok" if added else "error")
    return redirect(f"/forms/{form.id}/share#freigaben")


@app.post("/forms/{form_id}/shares/{share_id}", dependencies=[Depends(check_csrf)])
def form_share_update(request: Request, form_id: int, share_id: int, action: str = FormField("save"),
                      level: int = FormField(1), user: User = Depends(current_user), db: Session = Depends(get_db)):
    form, _ = _form(db, form_id, user, fm.OWNER)
    share = db.get(FormShare, share_id)
    if share is None or share.form_id != form.id:
        raise HTTPException(404)
    if action == "delete":
        db.delete(share)
        flash(request, "Freigabe entfernt.")
    elif level in fm.LEVELS:
        share.level = level
        flash(request, f"Freigabe geändert: {fm.LEVELS[level][0]}.")
    db.commit()
    return redirect(f"/forms/{form.id}/share#freigaben")


# --- Auswertung ------------------------------------------------------------------

@app.get("/forms/{form_id}/results")
def form_results(request: Request, form_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.VIEW)
    responses = list(form.responses)
    items = fm.questions(fm.schema(form))
    geo_bundle = None
    if any(q["type"] == "geo" for q in items):
        from .routes_maps import map_bundle
        geo_bundle = map_bundle(db, request, user, purpose="forms")
    return render(request, "form_results.html", user, **_ctx(db, form, "results", level), responses=responses,
                  items=items, summary=fm.summary(form, responses), display=fm.display, geo_bundle=geo_bundle)


@app.get("/forms/{form_id}/responses/{response_id}")
def form_response_detail(request: Request, form_id: int, response_id: int, user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.VIEW)
    resp = db.get(FormResponse, response_id)
    if resp is None or resp.form_id != form.id:
        raise HTTPException(404)
    ids = [r.id for r in form.responses]
    pos = ids.index(resp.id)
    items = fm.questions(fm.schema(form))
    from .routes_maps import map_bundle
    geo_bundle = map_bundle(db, request, user, purpose="forms") if any(q["type"] == "geo" for q in items) else None
    return render(request, "form_response.html", user, **_ctx(db, form, "results", level), resp=resp,
                  geo_bundle=geo_bundle, geo_features=fm.geo_features, current_answers=fm.export_answers(resp),
                  items=fm.questions(fm.schema(form)), display=fm.display, number=pos + 1,
                  prev_id=ids[pos - 1] if pos > 0 else None, next_id=ids[pos + 1] if pos + 1 < len(ids) else None)


@app.get("/forms/{form_id:int}/responses/{response_id:int}/map/{question_id}")
def response_map(request: Request, form_id: int, response_id: int, question_id: str,
                 user: User = Depends(current_user), db: Session = Depends(get_db)):
    resp = db.get(FormResponse, response_id)
    if resp is None or resp.form_id != form_id:
        raise HTTPException(404)
    form = resp.form
    if not fm.access_level(db, form, user) and not (resp.ref_no and apps.access(db, user, resp)):
        raise HTTPException(404)
    q = next((q for q in fm.export_questions(form, [resp]) if q["id"] == question_id and q["type"] == "geo"), None)
    if q is None:
        raise HTTPException(404)
    from .routes_maps import map_bundle
    return render(request, "form_response_map.html", user, form=form, resp=resp, question=q,
                  geo_features=fm.geo_features(fm.export_answers(resp).get(question_id), q.get("title") or "Ort"),
                  geo_bundle=map_bundle(db, request, user, purpose="forms"))


@app.post("/forms/{form_id}/responses/{response_id}/delete", dependencies=[Depends(check_csrf)])
def form_response_delete(request: Request, form_id: int, response_id: int, user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.OWNER)
    resp = db.get(FormResponse, response_id)
    if resp is None or resp.form_id != form.id:
        raise HTTPException(404)
    db.delete(resp)
    db.commit()
    fm.delete_files(form.id, response_id)
    flash(request, "Antwort gelöscht.")
    return redirect(f"/forms/{form.id}/results#antworten")


@app.post("/forms/{form_id}/responses/delete-all", dependencies=[Depends(check_csrf)])
def form_responses_delete_all(request: Request, form_id: int, user: User = Depends(current_user),
                              db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.OWNER)
    n = len(form.responses)
    for resp in list(form.responses):
        db.delete(resp)
    for inv in form.invites:
        inv.submitted_at = None
    db.commit()
    fm.delete_files(form.id)
    flash(request, f"{n} Antwort(en) gelöscht.")
    return redirect(f"/forms/{form.id}/results")


@app.get("/forms/{form_id}/export.{fmt}")
def form_export(form_id: int, fmt: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    form, level = _form(db, form_id, user, fm.VIEW)
    slug = re.sub(r"[^a-z0-9]+", "-", form.title.lower()).strip("-")[:40] or "formular"
    stamp = to_local(utcnow()).strftime("%Y-%m-%d")
    if fmt == "csv":
        return Response(fm.to_csv(form, list(form.responses)), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{slug}-{stamp}.csv"'})
    if fmt == "json":
        return Response(fm.to_json(form, list(form.responses)), media_type="application/json; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{slug}-{stamp}.json"'})
    if fmt == "pdf" and form.kind == "survey":
        from . import survey_pdf
        return Response(survey_pdf.form_report(db, form), media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{slug}-{stamp}.pdf"',
                                 "Cache-Control": "private, no-store",
                                 "X-Content-Type-Options": "nosniff"})
    raise HTTPException(404)


@app.get("/forms/{form_id}/transfer")
def form_transfer_export(form_id: int, process: str = "", blocks: str = "", responses: str = "",
                         user: User = Depends(current_user), db: Session = Depends(get_db)):
    form, _ = _form(db, form_id, user, fm.VIEW)
    body, ext = formio.export(db, form, process=process == "1", blocks=blocks == "1", responses=responses == "1")
    slug = re.sub(r"[^a-z0-9]+", "-", form.title.lower()).strip("-")[:40] or "formular"
    stamp = to_local(utcnow()).strftime("%Y-%m-%d")
    return Response(body, media_type="application/zip" if ext == "zip" else "application/json",
                    headers={"Content-Disposition": f'attachment; filename="{slug}-{stamp}.{ext}"'})


@app.post("/forms/import", dependencies=[Depends(check_csrf)])
async def form_transfer_import(request: Request, user: User = Depends(forms_user), db: Session = Depends(get_db)):
    data = await request.form()
    upload = data.get("file")
    try:
        if upload is None or not hasattr(upload, "read"):
            raise formio.FormImportError("Bitte eine Exportdatei auswählen.")
        payload, archive = formio.read(await upload.read(formio.MAX_ZIP + 1))
        form, notes = formio.import_form(db, payload, archive, user, with_process=user.can("processes") and "applications" in enabled_modules())
    except formio.FormImportError as exc:
        db.rollback()
        flash(request, str(exc), "error")
        return redirect("/forms")
    db.commit()
    flash(request, "Importiert: " + ", ".join(formio.describe(payload)) + ". Das Formular ist noch geschlossen. "
          + " ".join(notes))
    return redirect(f"/forms/{form.id}")


@app.get("/forms/{form_id}/responses/{response_id}/files/{name}")
def form_file(form_id: int, response_id: int, name: str, user: User = Depends(current_user),
              db: Session = Depends(get_db)):
    resp = db.get(FormResponse, response_id)
    if resp is None or resp.form_id != form_id:
        raise HTTPException(404)
    form = resp.form
    # Zugriff über eine Freigabe des Formulars oder als Zuständige:r eines Online-Antrags
    if fm.access_level(db, form, user) < fm.VIEW and not (resp.ref_no and apps.access(db, user, resp)):
        raise HTTPException(404, "Formular nicht gefunden.")
    entry = next((f for v in resp.answers.values() if isinstance(v, list)
                  for f in v if isinstance(f, dict) and f.get("file") == name), None)
    path = fm.files_dir(form.id, resp.id) / name
    if entry is None or not path.is_file():
        raise HTTPException(404, "Datei nicht gefunden.")
    # Den vom Browser gemeldeten Typ nur für harmlose Formate übernehmen; immer als Download, nie als Seite
    mime = entry.get("type") or ""
    safe = mime in SAFE_MIME or (mime.startswith("image/") and mime != "image/svg+xml")
    return FileResponse(path, filename=entry.get("name") or name, media_type=mime if safe else "application/octet-stream",
                        headers={"Content-Security-Policy": "default-src 'none'; sandbox", "X-Content-Type-Options": "nosniff"})


@app.post("/forms/{form_id}/copy", dependencies=[Depends(check_csrf)])
def form_copy(request: Request, form_id: int, user: User = Depends(forms_user), db: Session = Depends(get_db)):
    form, _ = _form(db, form_id, user, fm.VIEW)
    clone = fm.copy_form(db, form, user)
    db.commit()
    flash(request, "Kopie angelegt (ohne Antworten, Einladungen und öffentlichen Link).")
    return redirect(f"/forms/{clone.id}")


@app.post("/forms/{form_id}/delete", dependencies=[Depends(check_csrf)])
def form_delete(request: Request, form_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    form = db.get(Form, form_id)
    if form is None or not fm.access_level(db, form, user):
        raise HTTPException(404, "Formular nicht gefunden.")
    result = lifecycle.remove(db, form, user)
    db.commit()
    flash(request, "Formular geschlossen und archiviert. Antworten, Dateien und Vorgänge bleiben erhalten." if result == "archive" else "Entwurf in den Papierkorb verschoben. 30 Tage lang wiederherstellbar.")
    return redirect("/forms")


@app.post("/forms/{form_id}/restore", dependencies=[Depends(check_csrf)])
def form_restore(request: Request, form_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    form = db.get(Form, form_id)
    if form is None or not fm.access_level(db, form, user):
        raise HTTPException(404, "Formular nicht gefunden.")
    lifecycle.restore(db, form, user)
    db.commit()
    flash(request, "Formular wiederhergestellt. Es bleibt geschlossen, bis Sie es ausdrücklich öffnen.")
    return redirect("/forms")


# --- Ausfüllen (öffentlich bzw. per persönlichem Link) ------------------------------

def _private_draft_page(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _fill_page(request: Request, form: Form, *, preview: bool = False, action: str = "", invite: FormInvite | None = None,
               values: dict | None = None, errors: dict | None = None, page_index: int = 0, status: int = 200,
               previously_submitted: bool = False, fill_draft=None, draft_problem=False):
    from .form_access import submitting_user
    items = fm.schema(form)
    with SessionLocal() as db:
        member = submitting_user(request, db, form) if form.internal and not preview else session_user(request, db)
        staged_files = form_draft_files.display(db, fill_draft, items)
    allow_saved_draft = not preview and invite is None and action == f"/f/{form.public_token}" and drafts.eligible(form)
    draft_schema = drafts.schema_hash(items) if allow_saved_draft else ""
    values = fm.form_fields.profile_values(items, values, member)
    page_list = fm.pages(items)
    for p in page_list:
        for item in p["items"]:
            if item.get("shuffle") and item.get("options"):
                item["options"] = fm.shuffled(item["options"])
    geo_bundle = None
    if any(i.get("type") in ("geo", "route") for i in items):
        from .routes_maps import map_bundle   # Grundkarten für GPS-Fragen (Kartenlayer „für Formulare“)
        with SessionLocal() as db:
            geo_bundle = map_bundle(db, request, None, purpose="forms")
    legal = []
    if form.kind == "application" and "laws" in enabled_modules():
        from . import laws
        with SessionLocal() as db:
            legal = laws.form_refs(db, form)
    response = render(request, "form_fill.html", member if form.internal and not preview else None,
                      form=form, pages=page_list, preview=preview, action=action,
                      review=form.review and len(fm.questions(items)) >= 3, legal=legal,
                      invite=invite, values=values or {}, errors=errors or {}, page_index=page_index,
                      types=fm.TYPES, other=fm.OTHER, geo_bundle=geo_bundle,
                      previously_submitted=previously_submitted, fill_draft=fill_draft,
                      draft_problem=draft_problem, allow_saved_draft=allow_saved_draft, draft_schema=draft_schema,
                      staged_files=staged_files, draft_file_limit=form_draft_files.LIMIT_MB,
                      autosave_types=drafts.TYPES)
    if not preview and (form.internal or allow_saved_draft):
        _private_draft_page(response)
    response.status_code = status
    return response


def _message(request: Request, form: Form | None, kind: str, status: int = 200, **ctx):
    response = render(request, "form_message.html", None, form=form, kind=kind, **ctx)
    response.status_code = status
    if form and form.kind == "survey" and kind in ("thanks", "done"):
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _values_for_redisplay(items: list[dict], data) -> dict:
    """Eingaben nach einem Fehler wieder anzeigen (ohne Dateien)."""
    values = {}
    for q in fm.questions(items):
        name = f"q_{q['id']}"
        if q["type"] == "checkbox":
            values[q["id"]] = data.getlist(name)
        elif q["type"] == "address":
            values[q["id"]] = {k: data.get(f"{name}__{k}", "") for k in (*fm.ADDRESS_PARTS, "lat", "lon")}
        elif q["type"] == "geo":
            values[q["id"]] = data.get(name, "")
            values[q["id"] + "__pos"] = data.get(name + "__pos", "")
        else:
            values[q["id"]] = data.get(name, "")
        values[q["id"] + "__other"] = data.get(name + "__other", "")
    return values


async def _submit(request: Request, db: Session, form: Form, invite: FormInvite | None, action: str, on_complete=None,
                  fill_draft=None, draft_member=None, draft_locked=False):
    from .form_access import submitting_user
    member = draft_member if draft_locked else submitting_user(request, db, form)
    rate_limit(request, "form-submit", limit=30)
    data = await request.form()
    if data.get("draft_revision") and not fill_draft:
        raise drafts.conflict()
    if data.get("website"):  # Honigtopf gegen Spam-Bots
        return _message(request, form, "thanks")
    items = fm.schema(form)
    if (invite is None and action == f"/f/{form.public_token}" and drafts.eligible(form)
            and data.get("draft_schema") != drafts.schema_hash(items)):
        raise drafts.conflict()
    files = {key: [f for f in data.getlist(key) if hasattr(f, "filename")] for key in data.keys()
             if key.startswith("q_")}
    files.update(form_draft_files.for_submission(db, fill_draft, items, data, files))
    answers, errors, uploads = fm.validate(items, data, files)
    if errors:
        first = next((i for i, p in enumerate(fm.pages(items)) if any(it["id"] in errors for it in p["items"])), 0)
        flash(request, "Bitte prüfen Sie die markierten Angaben.", "error")
        if draft_locked:
            db.rollback()  # Release the draft lock before rendering.
        return _fill_page(request, form, action=action, invite=invite, values=_values_for_redisplay(items, data),
                          errors=errors, page_index=first, status=422, fill_draft=fill_draft)
    if fill_draft:
        # The compare-and-delete is in the same transaction as the response.
        drafts.consume(db, fill_draft, str(data.get("draft_revision", "")))
    resp = FormResponse(form_id=form.id, answers_json="{}")
    if invite is not None:
        resp.source = "invite"
        if not form.anonymous:
            resp.name, resp.email, resp.user_id = (invite.name, invite.email,
                invite.user_id or (member.id if member and member.email.lower() == invite.email.lower() else None))
        invite.submitted_at = utcnow()
    elif member is not None:
        resp.source = "user"
        if not form.anonymous:
            resp.name, resp.email, resp.user_id = member.name, member.email, member.id
    form.published_at = form.published_at or utcnow()
    db.add(resp)
    db.flush()
    submission_path = (resp.form_id, resp.id)
    application = apps.is_application(form)
    completion, payment = None, None
    try:
        if uploads:
            answers.update(await fm.store_uploads(resp, uploads))
        resp.answers_json = json.dumps(answers, ensure_ascii=False)
        db.flush()
        # The general link may complete an account's invitation, except for anonymous surveys.
        if invite is None and action.startswith("/f/") and form.kind == "survey" and not form.anonymous and member:
            for existing in db.scalars(select(FormInvite).where(
                    FormInvite.form_id == form.id,
                    or_(FormInvite.user_id == member.id, FormInvite.email == member.email))):
                if existing.submitted_at is None:
                    existing.submitted_at = utcnow()
        if application:
            if not resp.name:
                resp.name = (invite.name if invite else member.name if member else "") or _guess_name(form, answers)
            apps.on_submit(db, form, resp)
        else:
            fm.notify_new_response(db, form, resp)
            email = (invite.email if invite else member.email if member else "") or fm.respondent_email(form, answers)
            fm.confirm_to_respondent(db, form, resp, email, invite.name if invite else member.name if member else "")
            payment = fees.on_submit(db, form, resp)
            if payment is not None and payment.status == "open":
                payments.request_payment(db, payment)
            completion = on_complete(resp) if on_complete else None
        db.commit()
    except BaseException:
        # Keep the draft and its attachments on rollback; remove only newly written response files.
        if uploads:
            fm.delete_files(*submission_path)
        db.rollback()
        raise
    worker.wake()
    if application:
        payment = fees.payment_of(db, resp)
        return _message(request, form, "thanks", application=resp, track_link=apps.track_link(resp),
                        mail_sent=bool(resp.email) and apps.mail_ready(db), payment=payment,
                        payment_required=resp.status == "payment", money=payments.money)
    if completion is not None:
        return completion
    response = _message(request, form, "thanks", payment=payment, money=payments.money,
                        completed_at=resp.created_at, review_url=action)
    if invite is None and form.kind == "survey" and form.public_token and action == f"/f/{form.public_token}":
        response.set_cookie(_receipt_cookie_name(form), _receipt_cookie_value(form),
                            max_age=180 * 86400, httponly=True, samesite="lax",
                            secure=settings.secure_cookies, path="/f")
    return response


def _receipt_cookie_name(form: Form) -> str:
    return f"form_done_{form.id}"


def _receipt_cookie_value(form: Form) -> str:
    # This receipt contains neither an identity nor an answer identifier. It
    # only remembers that THIS browser submitted using the current public link.
    payload = f"survey-receipt:{form.id}:{form.public_token or ''}".encode()
    return hmac.new(settings.secret_key.encode(), payload, hashlib.sha256).hexdigest()


def _browser_submitted(request: Request, form: Form) -> bool:
    if form.kind != "survey" or not form.public_token:
        return False
    value = request.cookies.get(_receipt_cookie_name(form), "")
    return bool(value) and hmac.compare_digest(value, _receipt_cookie_value(form))


def _account_response(db: Session, form: Form, member: User | None) -> FormResponse | None:
    if form.kind != "survey" or form.anonymous or member is None:
        return None
    return db.scalar(select(FormResponse).where(
        FormResponse.form_id == form.id,
        or_(FormResponse.user_id == member.id,
            (FormResponse.source == "invite") & (FormResponse.email == member.email))
    ).order_by(FormResponse.created_at.desc()))


def _submission_state(request: Request, db: Session, form: Form, invite: FormInvite | None = None):
    member = session_user(request, db)
    previous = _account_response(db, form, member)
    invited_at = invite.submitted_at if invite else None
    # Anonymous or guest participation must never acquire an account-to-answer
    # relation. A browser receipt is merely a convenience, not a unique voter ID.
    device_seen = invite is None and (member is None or form.anonymous) and _browser_submitted(request, form)
    return bool(previous or invited_at or device_seen), (previous.created_at if previous else invited_at), bool(device_seen and not previous)


def _guess_name(form: Form, answers: dict) -> str:
    """Name der antragstellenden Person: Vorname + Nachname (z. B. aus dem Datenblock), sonst die erste kurze
    Textfrage mit „Name“ im Titel."""
    qs = fm.questions(fm.schema(form))
    first = next((answers.get(q["id"]) for q in qs if (q.get("title") or "").strip().lower() == "vorname" and answers.get(q["id"])), "")
    last = next((answers.get(q["id"]) for q in qs if (q.get("title") or "").strip().lower() in ("nachname", "familienname") and answers.get(q["id"])), "")
    if first or last:
        return " ".join(str(x) for x in (first, last) if x)[:255]
    for q in qs:
        if q["type"] == "short" and q.get("subtype", "text") == "text" and "name" in (q.get("title") or "").lower():
            value = answers.get(q["id"])
            if value:
                return str(value)[:255]
    return ""


def _closed_or_none(request: Request, form: Form | None):
    if form is None:
        return _message(request, None, "invalid", 404)
    if not fm.is_open(form):
        return _message(request, form, "closed")
    return None


def _current_draft(request, db, form, member):
    if form.internal:
        return drafts.current(db, form.id, member.id)
    return drafts.guest(db, form.id, request.cookies.get(drafts.guest_cookie(form)))


def _guest_cookie(response, form, raw, expires_at):
    lifetime = max(0, int((expires_at - utcnow()).total_seconds()))
    response.set_cookie(drafts.guest_cookie(form), raw, max_age=lifetime, httponly=True, samesite="strict",
                        secure=settings.secure_cookies, path=f"/f/{form.public_token}")
    return response


def _forget_guest(response, form):
    response.delete_cookie(drafts.guest_cookie(form), path=f"/f/{form.public_token}", httponly=True,
                           samesite="strict", secure=settings.secure_cookies)
    return response


@app.get("/f/{token}")
def form_public_fill(request: Request, token: str, db: Session = Depends(get_db)):
    from .form_access import submitting_user
    form = db.scalar(select(Form).where(Form.public_token == token)) if len(token) > 10 else None
    # Previously completed surveys should retain their confirmation page even
    # after the collection closes, without reopening any submission route.
    if form is None:
        return _message(request, None, "invalid", 404)
    member = submitting_user(request, db, form)
    already, completed_at, device_only = _submission_state(request, db, form)
    if already and (not form.multiple or not fm.is_open(form)):
        return _message(request, form, "done", completed_at=completed_at, device_only=device_only)
    if not fm.is_open(form):
        return _message(request, form, "closed")
    draft = _current_draft(request, db, form, member) if drafts.eligible(form) else None
    values, page, problem = None, 0, False
    if draft:
        items = fm.schema(form)
        if draft.schema_hash == drafts.schema_hash(items):
            try:
                values = drafts.values(draft)
                page = max(0, min(draft.page, len(fm.pages(items)) - 1))
            except ValueError:
                problem = True
        else:
            problem = True
    return _fill_page(request, form, action=f"/f/{token}", previously_submitted=already,
                      values=values, page_index=page, fill_draft=draft, draft_problem=problem)


@app.post("/f/{token}", dependencies=[Depends(check_csrf)])
async def form_public_submit(request: Request, token: str, db: Session = Depends(get_db)):
    from .form_access import submitting_user
    form = db.scalar(select(Form).where(Form.public_token == token)) if len(token) > 10 else None
    blocked = _closed_or_none(request, form)
    if blocked:
        return blocked
    member = submitting_user(request, db, form)
    already, completed_at, device_only = _submission_state(request, db, form)
    if already and not form.multiple:
        return _message(request, form, "done", completed_at=completed_at, device_only=device_only)
    if not drafts.eligible(form):
        return await _submit(request, db, form, None, f"/f/{token}")
    data = await request.form()
    revision = str(data.get("draft_revision", ""))[:64]
    drafts.lock_form(db, form, token, internal=form.internal)
    if form.internal:
        drafts.check_member(db, member)
    current = _current_draft(request, db, form, member)
    if (current.revision if current else "") != revision:
        raise drafts.conflict()
    previous = _account_response(db, form, member)
    if previous is not None and not form.multiple:
        return _message(request, form, "done", completed_at=previous.created_at)
    response = await _submit(request, db, form, None, f"/f/{token}", fill_draft=current,
                             draft_member=member, draft_locked=True)
    if not form.internal and current and response.status_code < 300 and not data.get("website"):
        _forget_guest(response, form)
    return _private_draft_page(response)


def _draft_input(form, data):
    from starlette.datastructures import FormData

    items = fm.schema(form)
    if data.get("draft_schema") != drafts.schema_hash(items):
        raise drafts.conflict()
    keys = set()
    eligible_fields = [q for q in fm.questions(items) if q["type"] in drafts.TYPES]
    for item in eligible_fields:
        field = f"q_{item['id']}"
        keys.add(field)
        if item["type"] == "address":
            keys.update(f"{field}__{part}" for part in (*fm.ADDRESS_PARTS, "lat", "lon"))
        if item["type"] in fm.CHOICE_TYPES:
            keys.add(f"{field}__other")
    allowed = FormData((key, value) for key, value in data.multi_items() if key in keys and isinstance(value, str))
    try:
        page = int(str(data.get("draft_page", "0"))[:8])
    except ValueError:
        page = 0
    return items, max(0, min(page, len(fm.pages(items)) - 1)), _values_for_redisplay(eligible_fields, allowed)


def _ready_guest_page(request, form, *, existing=None, raw=None, error=""):
    from . import links
    # The canonical link is derived from server configuration, not the Host header.
    link = f"{links.base('forms')}/f/{form.public_token}/entwurf#{raw}" if existing and raw else ""
    response = render(request, "form_draft_link.html", None, form=form, active_draft=existing, share_link=link, error=error)
    response.status_code = 404 if error else 200
    return _private_draft_page(response)


@app.get("/f/{token}/entwurf")
def form_guest_draft_landing(request: Request, token: str, link: str = "", db: Session = Depends(get_db)):
    form = db.scalar(select(Form).where(Form.public_token == token)) if len(token) > 10 else None
    if form is None or form.internal or not drafts.eligible(form):
        raise HTTPException(404, "Für dieses Formular sind keine privaten Fortsetzungslinks verfügbar.")
    raw = request.cookies.get(drafts.guest_cookie(form))
    # A received fragment lands on the explicit opening screen even when another draft is active.
    existing = drafts.guest(db, form.id, raw) if link == "1" else None
    return _ready_guest_page(request, form, existing=existing, raw=raw)


@app.post("/f/{token}/entwurf", dependencies=[Depends(check_csrf)])
async def form_draft(request: Request, token: str, db: Session = Depends(get_db)):
    from .form_access import submitting_user
    data = await request.form()
    auto = data.get("draft_action") == "save" and data.get("draft_autosave") == "1"
    if auto:
        rate_limit(request, "form-draft-autosave", limit=180, window=60)
    else:
        rate_limit(request, "form-draft", limit=30)
    form = db.scalar(select(Form).where(Form.public_token == token)) if len(token) > 10 else None
    if form is None or not drafts.eligible(form):
        raise HTTPException(404, "Für dieses Formular sind keine Entwürfe verfügbar.")
    action = data.get("draft_action")
    if action == "resume" and not form.internal:
        raw = data.get("resume_code")
        existing = drafts.guest(db, form.id, raw)
        if not existing:
            return _ready_guest_page(request, form, error="Dieser Fortsetzungslink ist ungültig oder abgelaufen.")
        return _guest_cookie(_private_draft_page(redirect(f"/f/{token}")), form, raw, existing.expires_at)

    member = submitting_user(request, db, form)
    drafts.lock_form(db, form, token, internal=form.internal)
    if form.internal:
        drafts.check_member(db, member)
    revision = str(data.get("draft_revision", ""))[:64]
    current = _current_draft(request, db, form, member)
    if (current.revision if current else "") != revision:
        raise drafts.conflict()
    response = _private_draft_page(redirect(f"/f/{token}"))
    if action == "delete" and current:
        drafts.consume(db, current, revision)
        flash(request, "Der Entwurf wurde gelöscht.")
        if not form.internal:
            _forget_guest(response, form)
    elif action == "rotate" and current and not form.internal:
        expiry = current.expires_at
        raw = drafts.rotate_guest(db, current, revision)
        response = _guest_cookie(_private_draft_page(redirect(f"/f/{token}/entwurf?link=1")), form, raw, expiry)
        flash(request, "Neuer Link erstellt. Der alte Link ist nicht mehr gültig.")
    elif action == "save":
        previous = _account_response(db, form, member)
        if previous is not None and not form.multiple:
            return _message(request, form, "done", completed_at=previous.created_at)
        if not form.internal and _browser_submitted(request, form) and not form.multiple:
            return _message(request, form, "done", device_only=True)
        if data.get("website"):
            return _message(request, form, "thanks")
        items, page, entries = _draft_input(form, data)
        if auto:
            if current is None or current.schema_hash != drafts.schema_hash(items):
                raise drafts.conflict()
            rate_limit(request, "form-draft-autosave-entry", limit=60, window=60, key=str(current.id))
        try:
            # Background saves are for fields and the current page. File changes
            # require a deliberate save (or final submit) and are never inferred.
            file_plan = None if auto else form_draft_files.prepare_save(db, current, items, data)
        except HTTPException as error:
            db.rollback()
            flash(request, str(error.detail), "error")
            return _fill_page(request, form, action=f"/f/{token}", values=entries, page_index=page,
                              status=error.status_code, fill_draft=current)
        if form.internal:
            drafts.save(db, form, member, revision, items, page, entries)
            saved_draft = drafts.current(db, form.id, member.id)
            if not auto:
                flash(request, "Entwurf im Konto gespeichert. Noch nicht eingereicht.")
        else:
            raw = drafts.save_guest(db, form, request.cookies.get(drafts.guest_cookie(form)),
                                    current, revision, items, page, entries)
            db.flush()
            saved_draft = drafts.guest(db, form.id, raw)
            response = _guest_cookie(_private_draft_page(redirect(f"/f/{token}/entwurf?link=1")), form, raw,
                                     saved_draft.expires_at)
            if not auto:
                flash(request, "Entwurf gespeichert. Noch nicht eingereicht.")
        if file_plan is not None:
            form_draft_files.persist(db, saved_draft, file_plan)
        if auto:
            saved_at = to_local(saved_draft.saved_at)
            response = _private_draft_page(JSONResponse({
                "revision": saved_draft.revision, "saved_at": saved_at.isoformat(),
                "saved_label": saved_at.strftime("%d.%m.%Y um %H:%M"),
                "expiry_label": to_local(saved_draft.expires_at).strftime("%d.%m.%Y, %H:%M"),
            }))
            if not form.internal:
                _guest_cookie(response, form, raw, saved_draft.expires_at)
    else:
        raise HTTPException(400, "Unbekannte Entwurfsaktion.")
    db.commit()
    return response


def _invite(db: Session, token: str) -> FormInvite | None:
    return db.scalar(select(FormInvite).where(FormInvite.token == token)) if len(token) > 10 else None


@app.get("/f/i/{token}")
def form_invite_fill(request: Request, token: str, db: Session = Depends(get_db)):
    inv = _invite(db, token)
    form = inv.form if inv else None
    if form is None:
        return _message(request, None, "invalid", 404)
    from .form_access import submitting_user
    submitting_user(request, db, form)
    already, completed_at, _ = _submission_state(request, db, form, inv)
    if already and (not form.multiple or not fm.is_open(form)):
        return _message(request, form, "done", completed_at=completed_at)
    if not fm.is_open(form):
        return _message(request, form, "closed")
    return _fill_page(request, form, action=f"/f/i/{token}", invite=inv,
                      previously_submitted=already)


@app.post("/f/i/{token}", dependencies=[Depends(check_csrf)])
async def form_invite_submit(request: Request, token: str, db: Session = Depends(get_db)):
    inv = _invite(db, token)
    form = inv.form if inv else None
    blocked = _closed_or_none(request, form)
    if blocked:
        return blocked
    from .form_access import submitting_user
    submitting_user(request, db, form)
    already, completed_at, _ = _submission_state(request, db, form, inv)
    if already and not form.multiple:
        return _message(request, form, "done", completed_at=completed_at)
    return await _submit(request, db, form, inv, f"/f/i/{token}")
