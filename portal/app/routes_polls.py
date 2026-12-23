"""Seiten der Terminumfragen: anlegen, auswerten, teilen, festlegen und öffentlich abstimmen."""

import json
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import poll_lifecycle as lifecycle, access, planning, polls as pl, poll_suggestions as ps, shares as sh, shortlinks as sl, worker
from .db import LOCAL_TZ, Group, Meeting, Poll, PollDistribution, PollParticipant, User, to_local, utcnow
from .main import (
    app, check_csrf, current_user, home_for, ensure_guest_token, flash, get_db, rate_limit, redirect, render, require,
    session_user, unique_room,
)
from .planning import parse_emails
from . import survey_validation as sv, survey_editor_drafts as sd
from .security import new_link_token, room_slug

poll_user = require("polls")
COOKIE = "jsm_poll_"


def _poll(db: Session, poll_id: int, user: User, need: int) -> tuple[Poll, int]:
    """Terminumfrage mit Zugriffsprüfung. need: sh.VIEW, sh.INVITE, sh.EDIT oder sh.OWNER."""
    poll = db.get(Poll, poll_id)
    level = sh.access_level(db, "poll", poll, user)
    if level == 0:
        raise HTTPException(404, "Terminumfrage nicht gefunden.")
    if level < need:
        raise HTTPException(403, "Für diese Aktion reicht Ihre Freigabe für die Terminumfrage nicht aus.")
    if need > sh.VIEW:
        lifecycle.mutable(poll)
    return poll, level


def _parse_local(value: str) -> datetime | None:
    try:
        local = datetime.fromisoformat(value) if value else None
    except ValueError:
        return None
    return local.replace(tzinfo=LOCAL_TZ).astimezone(timezone.utc).replace(tzinfo=None) if local else None


def _apply_settings(poll: Poll, data) -> None:
    flag = lambda key: data.get(key) == "1"  # noqa: E731
    poll.title = " ".join(str(data.get("title", "")).split())[:255] or poll.title or "Terminumfrage"
    poll.description = str(data.get("description", "")).replace("\r\n", "\n").strip()[:5000]
    poll.location = " ".join(str(data.get("location", "")).split())[:255]
    duration = str(data.get("duration", "60"))
    poll.duration_minutes = int(duration) if duration.isdigit() and 5 <= int(duration) <= 1440 else 60
    poll.expires_at = _parse_local(str(data.get("expires_at", "")))
    poll.allow_maybe = flag("allow_maybe")
    poll.hidden = flag("hidden")
    poll.single_choice = flag("single_choice")
    limit = str(data.get("max_per_option", "")).strip()
    poll.max_per_option = int(limit) if limit.isdigit() and int(limit) > 0 else None
    poll.require_email = flag("require_email")
    poll.notify_votes = flag("notify_votes")
    if flag("suggestion_settings"):
        poll.allow_suggestions = flag("allow_suggestions")
        poll.approve_suggestions = flag("approve_suggestions")
        poll.suggestion_notify_owner = flag("suggestion_notify_owner")
        poll.suggestion_notify_proposer = flag("suggestion_notify_proposer")
        audience = str(data.get("suggestion_notify_audience", "none"))
        poll.suggestion_notify_audience = audience if audience in ps.AUDIENCES else "none"


def _form_ctx(poll: Poll | None) -> dict:
    options = [pl.option_input(o) for o in poll.options] if poll else []
    expires = to_local(poll.expires_at).strftime("%Y-%m-%dT%H:%M") if poll and poll.expires_at else ""
    return {"poll": poll, "options_data": options, "expires": expires, "durations": planning.DURATIONS}


def _poll_error(request,user,poll,data,rows,errors):
    ctx=_form_ctx(poll)
    ctx.update(options_data=rows,expires=data.get("expires_at",""),draft=data,editor_errors=errors)
    response=render(request,"poll_edit.html",user,**ctx)
    response.status_code=422
    return response


# --- Verwaltung ----------------------------------------------------------------------

@app.get("/polls")
def polls_list(request: Request, all: str = "", state: str = "active", user: User = Depends(current_user), db: Session = Depends(get_db)):
    from .routes_surveys import survey_list
    return survey_list(request, q=request.query_params.get('q', ''), kind=request.query_params.get('kind', 'poll'),
                       state=state, scope='portal' if user.is_admin and all == '1' else request.query_params.get('scope', 'all'),
                       user=user, db=db)


@app.get("/polls/new")
def poll_new(request: Request, user: User = Depends(poll_user)):
    return render(request, "poll_edit.html", user, **_form_ctx(None))


@app.post("/polls/new", dependencies=[Depends(check_csrf)])
async def poll_create(request: Request, user: User = Depends(poll_user), db: Session = Depends(get_db)):
    data = await request.form()
    rows,errors=sv.poll_errors(data)
    if errors:
        return _poll_error(request,user,None,data,rows,errors)
    options=pl.parse_options(json.dumps(rows))
    poll = Poll(owner_id=user.id, title="", closed=True, published_at=None)
    _apply_settings(poll, data)
    db.add(poll)
    pl.set_options(db, poll, options)
    sd.clear(db,user,"poll:new")
    db.commit()
    flash(request, f"Entwurf mit {len(options)} Vorschlägen angelegt. Veröffentlichen Sie ihn, sobald alles bereit ist.")
    return redirect(f"/polls/{poll.id}?tab=share#einladen")


@app.get("/polls/{poll_id}")
def poll_detail(request: Request, poll_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    poll, level = _poll(db, poll_id, user, sh.VIEW)
    tab = request.query_params.get('tab', 'share' if not poll.published_at else 'results')
    tab = tab if tab in ('share','conduct','results','settings') else 'results'
    if (poll.archived_at and tab not in ('results','settings')) or (level < sh.INVITE and tab != 'results'):
        tab = 'results'
    counts = pl.tally(poll)
    users = db.scalars(select(User).where(User.active.is_(True)).order_by(User.name)).all()
    groups = db.scalars(select(Group).order_by(Group.name)).all()
    public = pl.public_link(poll) if poll.public_token else ""
    answered_n = sum(1 for p in poll.participants if p.answered_at) or 1
    ranking = []
    for o in sorted(poll.options, key=lambda o: (-counts[o.id]["yes"], -counts[o.id]["maybe"], o.starts_at))[:3]:
        c = counts[o.id]
        ranking.append({"option": o, **c, "missing": max(answered_n - c["yes"] - c["maybe"] - c["no"], 0),
                        "yes_pct": round(100 * c["yes"] / answered_n), "maybe_pct": round(100 * c["maybe"] / answered_n)})
    may_moderate = level >= sh.EDIT and lifecycle.owner(poll, user) and not poll.archived_at
    suggestions = ps.pending(db, poll) if may_moderate else []
    suggestion_history = [s for s in ps.history(db, poll) if s.status != "pending"] if may_moderate and tab == "conduct" else []
    return render(request, "poll.html", user, tab=tab, poll=poll, suggestions=suggestions, suggestion_history=suggestion_history,
                  can_approve_suggestions=may_moderate and ps.available(poll) and poll.allow_suggestions,
                  may_moderate_suggestions=may_moderate, counts=counts, best=pl.best(poll, counts), ranking=ranking,
                  parts=pl.option_parts, answers=pl.ANSWERS, is_open=pl.is_open(poll), can_open_participation=bool(poll.options) and not (poll.expires_at and poll.expires_at < utcnow()), participation_expired=bool(poll.expires_at and poll.expires_at < utcnow()), participation_ready=bool(poll.options), public_url=public,
                  personal_link=pl.personal_link, users=users, groups=groups, errors=sl.QR_ERRORS,
                  answered=[p for p in poll.participants if p.answered_at],
                  waiting=[p for p in poll.participants if not p.answered_at and not p.retired_at],
                  shortlink_url=("/shortlinks?new=" + quote(public) + "&title=" + quote(poll.title)
                                 + "&next=" + quote(f"/polls/{poll.id}") + "#neu") if public else "",
                  level=sh.VIEW if poll.archived_at else level, lifecycle_owner=lifecycle.owner(poll,user), removable=lifecycle.removable(db,"poll",poll), share_levels=sh.LEVELS["poll"])


@app.get("/polls/{poll_id}/edit")
def poll_edit(request: Request, poll_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return render(request, "poll_edit.html", user, **_form_ctx(_poll(db, poll_id, user, sh.EDIT)[0]))


@app.post("/polls/{poll_id}/edit", dependencies=[Depends(check_csrf)])
async def poll_update(request: Request, poll_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    poll, level = _poll(db, poll_id, user, sh.EDIT)
    data = await request.form()
    ps.lock(db, poll)
    lifecycle.mutable(poll)
    rows,errors=sv.poll_errors(data)
    if errors:
        return _poll_error(request,user,poll,data,rows,errors)
    options=pl.parse_options(json.dumps(rows))
    options=ps.preserve_concurrent_options(db, poll, options, data.get("options_snapshot"))
    if len(options) > pl.MAX_OPTIONS:
        return _poll_error(request,user,poll,data,rows,["Inzwischen wurden neue Teilnehmervorschläge freigegeben. Bitte reduzieren Sie die Zahl der Termine."])
    _apply_settings(poll, data)
    pl.set_options(db, poll, options)
    sd.clear(db,user,f"poll:{poll.id}")
    db.commit()
    flash(request, "Terminumfrage gespeichert. Antworten zu unveränderten Vorschlägen bleiben erhalten.")
    return redirect(f"/polls/{poll.id}")


@app.post("/polls/{poll_id}/state", dependencies=[Depends(check_csrf)])
def poll_state(request: Request, poll_id: int, action: str = Form(...), user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    poll, level = _poll(db, poll_id, user, sh.EDIT if action in ("close", "reopen") else sh.INVITE)
    if action in ("reopen", "publish"):
        lifecycle.require_owner(poll,user)
        if poll.expires_at and poll.expires_at < utcnow():
            raise HTTPException(409, "Bitte zunächst die abgelaufene Frist ändern.")
        from .survey_commands import state
        n = state(db,user,"poll",poll,action)
        flash(request,"Terminumfrage veröffentlicht und geöffnet." + (f" {n} Einladungen zum Versand vorgemerkt." if n else ""))
    elif action == "close":
        from .survey_commands import state
        state(db,user,"poll",poll,action)
        flash(request, "Abstimmung beendet. Die Ergebnisse bleiben sichtbar.")

    elif action in ("renew", "enable_link") and not poll.published_at:
        raise HTTPException(409, "Bitte den Entwurf zuerst veröffentlichen.")
    elif action == "renew":
        poll.public_token = new_link_token()
        flash(request, "Neuer Link erzeugt. Der bisherige funktioniert nicht mehr.")
    elif action == "disable_link":
        poll.public_token = None
        flash(request, "Öffentlicher Link abgeschaltet. Persönliche Links gelten weiter.")
    elif action == "enable_link":
        poll.public_token = new_link_token()
        flash(request, "Öffentlicher Link erzeugt.")
    db.commit()
    worker.wake()
    tab = 'share' if request.query_params.get("next")=="share" or action in ('renew', 'disable_link', 'enable_link') else 'results' if action == 'close' else 'conduct'
    return redirect(f"/polls/{poll.id}?tab={tab}" + ("#teilnahme-freigabe" if request.query_params.get("next")=="share" else ""))


@app.post("/polls/{poll_id}/final", dependencies=[Depends(check_csrf)])
def poll_final(request: Request, poll_id: int, option_id: int = Form(...), notify: str = Form(""),
               create_meeting: str = Form(""), only_yes: str = Form(""), user: User = Depends(current_user),
               db: Session = Depends(get_db)):
    """Termin festlegen: Abstimmung schließen, auf Wunsch alle informieren oder eine Besprechung anlegen."""
    poll, level = _poll(db, poll_id, user, sh.EDIT)
    from .survey_commands import choose_final
    opt, _ = choose_final(db,user,poll,option_id)
    label = pl.option_parts(opt)["label"]
    if create_meeting == "1" and user.can("video"):
        starts_at, minutes = pl.option_start_local(opt, poll)
        description = "\n\n".join(x for x in (poll.description, f"Ort: {poll.location}" if poll.location else "") if x)
        meeting = Meeting(owner_id=user.id, title=poll.title[:200], room=unique_room(db, room_slug(poll.title)),
                          starts_at=starts_at, duration_minutes=minutes, description=description or None,
                          ics_sequence=0)
        ensure_guest_token(meeting)
        db.add(meeting)
        db.flush()
        planning.ensure_uid(meeting)
        added = planning.add_invitees(db, meeting, pl.participant_emails(poll, only_yes == "1"))
        count, mail_ready = planning.send(db, meeting, added, "invite", user, copy_to_organizer=True)
        poll.meeting_id = meeting.id
        lifecycle.mark_used(poll)
        db.commit()
        access.sync(db)
        worker.wake()
        flash(request, f"Termin festgelegt: {label}. Besprechung angelegt"
              + (f", {count} Einladung(en) mit Kalendereintrag werden verschickt." if mail_ready else
                 " – Mailversand ist nicht eingerichtet, es gingen keine Einladungen raus."))
        return redirect(f"/meetings/{meeting.id}")
    sent = pl.announce_final(db, poll, user) if notify == "1" else 0
    lifecycle.mark_used(poll)
    db.commit()
    worker.wake()
    flash(request, f"Termin festgelegt: {label}." + (f" {sent} Teilnehmende werden per Mail informiert." if sent else ""))
    return redirect(f"/polls/{poll.id}")


@app.post("/polls/{poll_id}/invite", dependencies=[Depends(check_csrf)])
async def poll_invite(request: Request, poll_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    poll, level = _poll(db, poll_id, user, sh.INVITE)
    data = await request.form()
    emails, bad = parse_emails(str(data.get("emails", "")))
    if bad:
        flash(request, "Ungültige E-Mail-Adresse: " + ", ".join(bad), "error")
        return redirect(f"/polls/{poll.id}#teilen")
    user_ids = [int(v) for v in data.getlist("users") if str(v).isdigit()]
    group_ids = [int(v) for v in data.getlist("groups") if str(v).isdigit()]
    mode = str(data.get("invite_mode", "personal"))
    if mode not in ("personal", "distribution"):
        raise HTTPException(422, "Unbekannte Einladungsart.")
    ps.lock(db, poll)
    lifecycle.mutable(poll)
    try:
        if mode == "distribution":
            targets = pl.invitation_targets(db, user_ids, group_ids, emails)
            added, skipped = pl.invite_distributions(db, poll, user, targets)
        else:
            added, skipped = pl.invite(db, poll, user, user_ids, group_ids, emails)
    except ValueError as exc:
        db.rollback()
        flash(request, str(exc), "error")
        return redirect(f"/polls/{poll.id}?tab=share#einladen")
    if added:
        lifecycle.mark_used(poll)
    db.commit()
    worker.wake()
    if mode == "distribution" and (added or skipped):
        flash(request, f"{added} Verteilerziel(e) hinzugefügt, {skipped} bereits vorhanden. " +
              ("Öffentliche Einladungen bei eingerichtetem Mailversand vorgemerkt." if pl.is_open(poll)
               else "Versand nach Freischaltung der Teilnahme."))
    elif added or skipped:
        if pl.is_open(poll):
            flash(request, f"{added} Person(en) hinzugefügt" + (f", {skipped} waren schon dabei" if skipped else "") + ". Persönliche Einladungen werden bei eingerichtetem Mailversand verschickt.")
        else:
            flash(request, f"{added} Person(en) vorgemerkt" + (f", {skipped} waren schon dabei" if skipped else "") + ". Jetzt Teilnahme freischalten; erst dann werden die Einladungen zum Versand vorgemerkt.")
    else:
        flash(request, "Bitte Personen, Gruppen oder E-Mail-Adressen auswählen.", "error")
    return redirect(f"/polls/{poll.id}?tab=share#" + ("verteiler" if mode == "distribution" else
                    "teilnehmende" if pl.is_open(poll) else "teilnahme-freigabe"))


@app.post("/polls/{poll_id}/participants/{pid}/to-distribution", dependencies=[Depends(check_csrf)])
def poll_convert_distribution(request: Request, poll_id: int, pid: int, email: str = Form(...),
                              user: User = Depends(current_user), db: Session = Depends(get_db)):
    poll, _ = _poll(db, poll_id, user, sh.EDIT)
    ps.lock(db, poll)
    lifecycle.mutable(poll)
    person = db.get(PollParticipant, pid, populate_existing=True)
    if person is None or person.poll_id != poll.id:
        raise HTTPException(404)
    try:
        pl.convert_to_distribution(db, poll, person, email, user)
        lifecycle.mark_used(poll)
        db.commit()
    except ValueError as exc:
        db.rollback()
        flash(request, str(exc), "error")
        return redirect(f"/polls/{poll.id}?tab=share#teilnehmende")
    worker.wake()
    flash(request, "Verteiler eingerichtet. Der alte persönliche Link wurde zurückgezogen. Vorhandene Antworten und Vorschläge bleiben erhalten; frühere Überschreibungen können nicht automatisch wiederhergestellt werden.")
    return redirect(f"/polls/{poll.id}?tab=share#verteiler")


@app.post("/polls/{poll_id}/distributions/{target_id}/{action}", dependencies=[Depends(check_csrf)])
def poll_distribution_action(request: Request, poll_id: int, target_id: int, action: str,
                             user: User = Depends(current_user), db: Session = Depends(get_db)):
    if action not in ("resend", "delete"):
        raise HTTPException(404)
    poll, _ = _poll(db, poll_id, user, sh.EDIT if action == "delete" else sh.INVITE)
    ps.lock(db, poll)
    lifecycle.mutable(poll)
    target = db.get(PollDistribution, target_id, populate_existing=True)
    if target is None or target.poll_id != poll.id:
        raise HTTPException(404)
    if action == "delete":
        db.delete(target)
        message = "Verteileradresse entfernt. Bereits abgegebene Antworten bleiben erhalten."
    else:
        try:
            sent = pl.resend_distribution(db, poll, target, user)
            message = "Öffentliche Einladung zum Versand vorgemerkt." if sent else "Mailversand ist nicht eingerichtet."
        except ValueError as exc:
            db.rollback()
            flash(request, str(exc), "error")
            return redirect(f"/polls/{poll.id}?tab=share#verteiler")
    db.commit()
    worker.wake()
    flash(request, message)
    return redirect(f"/polls/{poll.id}?tab=share#verteiler")


@app.post("/polls/{poll_id}/remind", dependencies=[Depends(check_csrf)])
def poll_remind(request: Request, poll_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    poll, level = _poll(db, poll_id, user, sh.INVITE)
    count = pl.remind(db, poll, user)
    db.commit()
    worker.wake()
    flash(request, f"Erinnerung an {count} Person(en) wird verschickt." if count else
          "Teilnahme ist nicht geöffnet." if not pl.is_open(poll) else "Niemand mehr offen (oder Mailversand nicht eingerichtet).")
    return redirect(f"/polls/{poll.id}?tab=share#teilnehmende")


@app.post("/polls/{poll_id}/participants/{pid}/delete", dependencies=[Depends(check_csrf)])
def poll_participant_delete(request: Request, poll_id: int, pid: int, user: User = Depends(current_user),
                            db: Session = Depends(get_db)):
    poll, level = _poll(db, poll_id, user, sh.EDIT)
    p = db.get(PollParticipant, pid)
    if p is None or p.poll_id != poll.id:
        raise HTTPException(404)
    db.delete(p)
    db.commit()
    flash(request, f"{p.name or p.email} entfernt. Der persönliche Link funktioniert nicht mehr.")
    return redirect(f"/polls/{poll.id}?tab=share#teilnehmende")


@app.get("/polls/{poll_id}/export.csv")
def poll_export(poll_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    poll, level = _poll(db, poll_id, user, sh.VIEW)
    name = room_slug(poll.title) or "terminumfrage"
    return Response(pl.to_csv(poll), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})


@app.get("/polls/{poll_id}/export.pdf")
def poll_export_pdf(poll_id: int, user: User = Depends(current_user),
                    db: Session = Depends(get_db)):
    """Only the same managers who may export the complete results as CSV."""
    poll, _ = _poll(db, poll_id, user, sh.VIEW)
    from . import survey_pdf
    name = room_slug(poll.title) or "terminumfrage"
    return Response(
        survey_pdf.poll_report(db, poll), media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{name}.pdf"',
                 "Cache-Control": "private, no-store",
                 "X-Content-Type-Options": "nosniff"})



@app.get("/polls/{poll_id}/qr.{fmt}")
def poll_qr(poll_id: int, fmt: str, size: int = 10, dark: str = "#000000", light: str = "#ffffff",
            error: str = "m", border: int = 2, download: str = "", user: User = Depends(current_user),
            db: Session = Depends(get_db)):
    poll, level = _poll(db, poll_id, user, sh.INVITE)
    if not poll.public_token:
        raise HTTPException(404)
    opts = sl.qr_options(fmt, size, dark, light, error, border)
    data, media = sl.qr_image(pl.public_link(poll), opts)
    headers = {"Cache-Control": "private, max-age=60"}
    if download:
        headers["Content-Disposition"] = f'attachment; filename="qr-terminumfrage-{poll.id}.{opts["fmt"]}"'
    return Response(data, media_type=media, headers=headers)


@app.post("/polls/{poll_id}/copy", dependencies=[Depends(check_csrf)])
def poll_copy(request: Request, poll_id: int, user: User = Depends(poll_user), db: Session = Depends(get_db)):
    poll, _ = _poll(db, poll_id, user, sh.VIEW)
    clone = Poll(owner_id=user.id, title=(poll.title + " (Kopie)")[:255], description=poll.description,
                 location=poll.location, duration_minutes=poll.duration_minutes, allow_maybe=poll.allow_maybe,
                 hidden=poll.hidden, single_choice=poll.single_choice, max_per_option=poll.max_per_option,
                 require_email=poll.require_email, notify_votes=poll.notify_votes, closed=True, published_at=None,
                 allow_suggestions=poll.allow_suggestions, approve_suggestions=poll.approve_suggestions,
                 suggestion_notify_owner=poll.suggestion_notify_owner, suggestion_notify_proposer=poll.suggestion_notify_proposer,
                 suggestion_notify_audience=poll.suggestion_notify_audience)
    db.add(clone)
    pl.set_options(db, clone, [{"starts_at": o.starts_at, "ends_at": o.ends_at, "all_day": o.all_day,
                                "note": o.note} for o in poll.options])
    db.commit()
    flash(request, "Kopie angelegt (ohne Teilnehmende). Passen Sie die Termine an.")
    return redirect(f"/polls/{clone.id}/edit")


@app.post("/polls/{poll_id}/delete", dependencies=[Depends(check_csrf)])
def poll_delete(request: Request, poll_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    poll, level = _poll(db, poll_id, user, sh.VIEW)
    result = lifecycle.remove(db,"poll",poll,user)
    db.commit()
    flash(request, "Ungenutzter Entwurf für 30 Tage im Papierkorb." if result == "deleted" else "Terminumfrage geschlossen und archiviert. Antworten bleiben erhalten.")
    return redirect("/polls" if user.can("polls") else home_for(user))


@app.post("/polls/{poll_id}/shares", dependencies=[Depends(check_csrf)])
async def poll_share_add(request: Request, poll_id: int, user: User = Depends(current_user),
                         db: Session = Depends(get_db)):
    """Im Portal für Personen oder Gruppen freigeben (nur Besitzer:in bzw. Admin)."""
    poll, _ = _poll(db, poll_id, user, sh.OWNER)
    added, level = sh.add(db, "poll", poll, await request.form())
    if added:
        lifecycle.mark_used(poll)
    db.commit()
    flash(request, f"Freigabe für {added} Eintrag/Einträge gespeichert: {sh.LEVELS['poll'][level][0]}." if added else
          "Bitte Personen oder Gruppen auswählen.", "ok" if added else "error")
    return redirect(f"/polls/{poll.id}?tab=share#freigaben")


@app.post("/polls/{poll_id}/shares/{share_id}", dependencies=[Depends(check_csrf)])
def poll_share_update(request: Request, poll_id: int, share_id: int, action: str = Form("save"), level: int = Form(1),
                      user: User = Depends(current_user), db: Session = Depends(get_db)):
    poll, _ = _poll(db, poll_id, user, sh.OWNER)
    message = sh.update(db, "poll", poll, share_id, action, level)
    if message is None:
        raise HTTPException(404)
    db.commit()
    flash(request, message)
    return redirect(f"/polls/{poll.id}?tab=share#freigaben")


# --- Abstimmen (öffentlich) ----------------------------------------------------------------

def _vote_page(request: Request, db: Session, poll: Poll, participant: PollParticipant | None, action: str,
               error: str = "", status: int = 200, suggestion_values=None, *, resume=None,
               account_exists=False, guest_mode=False):
    counts = pl.tally(poll)
    others = [p for p in poll.participants if p.answered_at and (participant is None or p.id != participant.id)]
    member = None if guest_mode else session_user(request, db)
    page = render(request, "poll_vote.html", None, poll=poll, participant=participant, action=action,
                  others=[] if poll.hidden else others, counts=counts, best=pl.best(poll, counts),
                  parts=pl.option_parts, answers=pl.ANSWERS, is_open=pl.is_open(poll),
                  full=pl.full_options(poll, participant), error=error, member=member,
                  own_suggestions=ps.history(db, poll, participant) if participant else [],
                  can_suggest=ps.available(poll) and poll.allow_suggestions,
                  suggestion_values=suggestion_values or {},
                  personal_url=pl.personal_link(participant) if participant else "",
                  public_path=f"/t/{poll.public_token}" if poll.public_token else "",
                  public_url=pl.public_link(poll) if poll.public_token else "", resume_path=f"/t/p/{resume.edit_token}" if resume else "",
                  account_exists=account_exists, guest_mode=guest_mode,
                  answered_count=sum(1 for p in poll.participants if p.answered_at))
    page.status_code = status
    page.headers["Cache-Control"] = "private, no-store"
    page.headers["Referrer-Policy"] = "no-referrer"
    return page


def _closed_page(request: Request, poll: Poll | None):
    page = render(request, "poll_vote.html", None, poll=poll, missing=True)
    page.status_code = 404
    return page


def _poll_by_token(db: Session, token: str) -> Poll | None:
    return db.scalar(select(Poll).where(Poll.public_token == token, Poll.published_at.is_not(None))) if len(token) > 10 else None


def _participant_by_token(db: Session, token: str) -> PollParticipant | None:
    return db.scalar(select(PollParticipant).where(PollParticipant.edit_token == token, PollParticipant.retired_at.is_(None))) if len(token) > 10 else None


@app.get("/t/p/{token}")
def poll_personal(request: Request, token: str, db: Session = Depends(get_db)):
    p = _participant_by_token(db, token)
    if p is None or not p.poll.published_at:
        return _closed_page(request, None)
    return _vote_page(request, db, p.poll, p, f"/t/p/{token}")


@app.get("/t/p/{token}/termin.ics")
def poll_personal_calendar(token: str, db: Session = Depends(get_db)):
    """The personal participation link also survives after the poll is closed."""
    person = _participant_by_token(db, token)
    if person is None or not person.answered_at or not person.poll.published_at or not person.poll.final_option:
        raise HTTPException(404)
    return Response(
        pl.final_calendar(person.poll, person.poll.final_option),
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="termin.ics"',
                 "Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"})


def _member_participant(db: Session, poll: Poll, member: User | None) -> PollParticipant | None:
    if member is None:
        return None
    return db.scalar(select(PollParticipant).where(
        PollParticipant.poll_id == poll.id, PollParticipant.user_id == member.id, PollParticipant.retired_at.is_(None)
    ).order_by(PollParticipant.answered_at.desc(), PollParticipant.id.desc()))


def _public_vote_page(request, db, poll, action, error="", status=200, *, guest_mode=False, suggestion_values=None):
    """The shareable URL is never itself an edit link, even on a shared device."""
    member = None if guest_mode else session_user(request, db)
    mine = _member_participant(db, poll, member)
    receipt = None
    # A guest receipt can offer explicit recovery, but cannot select the form's owner.
    # Do not expose a previous portal account's receipt to a different or signed-out user.
    if member is None and not guest_mode:
        own = _participant_by_token(db, request.cookies.get(COOKIE + str(poll.id), ""))
        if own is not None and own.poll_id == poll.id and own.user_id is None:
            receipt = own
    return _vote_page(request, db, poll, None, action, error, status,
                      suggestion_values=suggestion_values, resume=mine or receipt,
                      account_exists=mine is not None, guest_mode=guest_mode)


@app.get("/t/{token}")
def poll_public(request: Request, token: str, db: Session = Depends(get_db)):
    poll = _poll_by_token(db, token)
    if poll is None:
        return _closed_page(request, None)
    return _public_vote_page(request, db, poll, f"/t/{token}", guest_mode=request.query_params.get("gast") == "1")


async def _save_vote(request: Request, db: Session, poll: Poll, p: PollParticipant | None, action: str):
    rate_limit(request, "poll-vote", limit=40)
    data = await request.form()
    ps.lock(db, poll)
    if p is not None:
        p = db.get(PollParticipant, p.id, populate_existing=True)
        if p is None or p.retired_at:
            return _closed_page(request, None)
    guest_mode = p is None and data.get("as_guest") == "1"
    def ballot_page(message, status):
        if p is None:
            return _public_vote_page(request, db, poll, action, message, status, guest_mode=guest_mode)
        return _vote_page(request, db, poll, p, action, message, status)
    if not pl.is_open(poll):
        return ballot_page("Die Abstimmung ist beendet.", 409)
    if data.get("website"):  # Honigtopf gegen Spam-Bots
        return redirect(action)
    member = None if guest_mode else session_user(request, db)
    if p is None and _member_participant(db, poll, member) is not None:
        # A stale public form (including a double submit) must not overwrite an account's answer.
        return ballot_page("Für dieses Portal-Konto gibt es bereits eine Teilnahme. Öffnen Sie diese bewusst oder nehmen Sie separat als Gast teil.", 409)
    name = pl.clean_name(str(data.get("name", "")))
    email = str(data.get("email", "")).strip().lower()[:255]
    if not name:
        return ballot_page("Bitte geben Sie Ihren Namen an.", 422)
    if email and not planning.EMAIL_RE.match(email):
        return ballot_page("Die E-Mail-Adresse ist ungültig.", 422)
    if poll.require_email and not email and not (p and p.email):
        return ballot_page("Bitte geben Sie Ihre E-Mail-Adresse an.", 422)
    if p is not None and p.answered_at and (name != p.name or (email and email != p.email)) and data.get("correct_identity") != "1":
        return ballot_page("Name oder E-Mail wurden geändert. Bitte korrigieren Sie Ihre eigene Teilnahme ausdrücklich; für eine andere Person verwenden Sie den öffentlichen Link.", 409)
    answers, error = pl.read_answers(poll, data, p)
    if error:
        return ballot_page(error, 422)
    changed = p is not None and p.answered_at is not None
    if p is None:
        p = PollParticipant(edit_token=new_link_token(), user_id=member.id if member else None)
        poll.participants.append(p)
    p.name = name
    if email or not p.email:
        p.email = email
    p.answers_json = json.dumps(answers)
    p.comment = str(data.get("comment", "")).replace("\r\n", "\n").strip()[:1000]
    p.answered_at = utcnow()
    db.flush()
    pl.notify_vote(db, poll, p, changed)
    lifecycle.mark_used(poll)
    db.commit()
    worker.wake()
    # The receipt page displays its own link. Never put bearer links into
    # a session flash that can be consumed on the next (possibly public) page.
    flash(request, "Danke! Ihre Antwort ist gespeichert. Auf Ihrer persönlichen Teilnahmeseite können Sie sie später ändern.")
    response = redirect(f"/t/p/{p.edit_token}")
    response.set_cookie(COOKIE + str(poll.id), p.edit_token, max_age=180 * 86400, httponly=True, samesite="lax",
                        secure=request.url.scheme == "https")
    return response


@app.post("/t/p/{token}", dependencies=[Depends(check_csrf)])
async def poll_personal_save(request: Request, token: str, db: Session = Depends(get_db)):
    p = _participant_by_token(db, token)
    if p is None or not p.poll.published_at:
        return _closed_page(request, None)
    return await _save_vote(request, db, p.poll, p, f"/t/p/{token}")


async def _save_suggestion(request, db, poll, participant, action):
    rate_limit(request, "poll-suggestion", limit=15)
    data = await request.form()
    if data.get("website"):
        return redirect(action)
    values = {k: str(data.get(k, ""))[:255] for k in ("date","start","end","note","name","email")}
    original = participant
    guest_mode = participant is None and data.get("as_guest") == "1"
    try:
        ps.lock(db, poll)
        if not ps.available(poll) or not poll.allow_suggestions:
            raise HTTPException(409, "Für diese Umfrage können keine Termine vorgeschlagen werden.")
        if participant is None:
            member = None if guest_mode else session_user(request, db)
            if _member_participant(db, poll, member) is not None:
                raise HTTPException(409, "Für dieses Portal-Konto gibt es bereits eine Teilnahme. Öffnen Sie diese bewusst oder nehmen Sie separat als Gast teil.")
            name = pl.clean_name(values["name"])
            email = values["email"].strip().lower()[:255]
            if not name:
                raise HTTPException(422, "Bitte geben Sie Ihren Namen an.")
            if email and not planning.EMAIL_RE.match(email):
                raise HTTPException(422, "Die E-Mail-Adresse ist ungültig.")
            if poll.require_email and not email:
                raise HTTPException(422, "Bitte geben Sie Ihre E-Mail-Adresse an.")
            participant = PollParticipant(poll_id=poll.id, name=name, email=email,
                                          edit_token=new_link_token(), user_id=member.id if member else None)
            db.add(participant)
            db.flush()
            db.expire(poll, ["participants"])
        proposal = ps.submit(db, poll, participant, data, locked=True)
        pending = proposal.status == "pending"
        private = f"/t/p/{participant.edit_token}"
        lifecycle.mark_used(poll)
        db.commit()
    except HTTPException as exc:
        db.rollback()
        if original is None:
            return _public_vote_page(request, db, poll, action, str(exc.detail), exc.status_code,
                                     guest_mode=guest_mode, suggestion_values=values)
        return _vote_page(request, db, poll, original, action, str(exc.detail), exc.status_code,
                          suggestion_values=values)
    worker.wake()
    flash(request, "Terminvorschlag eingereicht. Er wird nach Freigabe sichtbar." if pending
          else "Ihr Terminvorschlag wurde hinzugefügt. Sie können nun auch dafür abstimmen.")
    response = redirect(private + "#eigene-vorschlaege")
    response.set_cookie(COOKIE + str(poll.id), participant.edit_token, max_age=180 * 86400,
                        httponly=True, samesite="lax", secure=request.url.scheme == "https")
    return response


@app.post("/t/p/{token}/suggest", dependencies=[Depends(check_csrf)])
async def poll_suggest(request: Request, token: str, db: Session = Depends(get_db)):
    p = _participant_by_token(db, token)
    if p is None or not p.poll.published_at:
        return _closed_page(request, None)
    return await _save_suggestion(request, db, p.poll, p, f"/t/p/{token}")


@app.post("/t/{token}/suggest", dependencies=[Depends(check_csrf)])
async def poll_public_suggest(request: Request, token: str, db: Session = Depends(get_db)):
    poll = _poll_by_token(db, token)
    if poll is None:
        return _closed_page(request, None)
    return await _save_suggestion(request, db, poll, None, f"/t/{token}")


@app.post("/polls/{poll_id}/suggestions/{proposal_id}", dependencies=[Depends(check_csrf)])
def poll_suggestion_decide(request: Request, poll_id: int, proposal_id: int, action: str = Form(...),
                           user: User = Depends(current_user), db: Session = Depends(get_db)):
    poll, _ = _poll(db, poll_id, user, sh.EDIT)
    lifecycle.require_owner(poll, user)
    try:
        ps.decide(db, poll, proposal_id, user, action)
        db.commit()
    except HTTPException as exc:
        db.rollback()
        flash(request, str(exc.detail), "error")
        return redirect(f"/polls/{poll_id}?tab=conduct#terminvorschlaege")
    worker.wake()
    flash(request, "Terminvorschlag freigegeben." if action == "approve" else "Terminvorschlag abgelehnt.")
    return redirect(f"/polls/{poll_id}?tab=conduct#terminvorschlaege")


@app.post("/t/{token}", dependencies=[Depends(check_csrf)])
async def poll_public_save(request: Request, token: str, db: Session = Depends(get_db)):
    poll = _poll_by_token(db, token)
    if poll is None:
        return _closed_page(request, None)
    return await _save_vote(request, db, poll, None, f"/t/{token}")


@app.post("/umfragen/papierkorb/{item_id}/restore", dependencies=[Depends(check_csrf)])
def poll_trash_restore(request: Request, item_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
    from .db import TrashItem
    from . import trash
    item = db.get(TrashItem,item_id)
    if item is None or item.kind not in lifecycle.MODELS or item.expires_at <= utcnow():
        raise HTTPException(404,"Dieser Papierkorbeintrag ist nicht mehr verfügbar.")
    if not user.is_admin and lifecycle.trash_owner(item) != user.id:
        raise HTTPException(403)
    kind = item.kind
    error = trash.restore(db,item,user.name)
    if error:
        raise HTTPException(409,error)
    db.commit()
    flash(request,"Entwurf wiederhergestellt. Er bleibt geschlossen, bis Sie ihn ausdrücklich starten.")
    return redirect("/polls" if kind == "poll" else "/votes")


@app.post("/polls/{poll_id}/unarchive", dependencies=[Depends(check_csrf)])
def poll_unarchive(request: Request,poll_id: int,user: User=Depends(current_user),db: Session=Depends(get_db)):
    poll,_ = _poll(db,poll_id,user,sh.VIEW)
    lifecycle.require_owner(poll,user)
    poll.archived_at = None
    poll.closed = True
    db.commit()
    flash(request,"Aus dem Archiv zurückgeholt. Die Abstimmung bleibt geschlossen.")
    return redirect(f"/polls/{poll.id}")
