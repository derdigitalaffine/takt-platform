"""Moderated participant date proposals. All writes serialize on the poll row."""
import json
from datetime import datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select, update, func
from . import polls, mailtpl, notify, poll_lifecycle
from .config import settings
from .db import Poll, PollOption, PollParticipant, PollSuggestion, get_settings, to_local, utcnow

MAX_PER_PARTICIPANT = 10
MAX_PENDING = 100
AUDIENCES = {"none", "answered", "all"}


def lock(db, poll):
    # SQLite uses a database writer lock, not SELECT FOR UPDATE. Acquire it
    # before reading policy, options or suggestion status, and refresh stale ORM data.
    db.execute(update(Poll).where(Poll.id == poll.id).values(updated_at=Poll.updated_at),
               execution_options={"synchronize_session": False})
    db.refresh(poll)
    db.expire(poll, ["options", "participants", "distributions"])


def available(poll):
    return polls.is_open(poll) and not poll.final_option_id


def validate(data):
    day = str(data.get("date", ""))
    start = str(data.get("start", ""))
    end = str(data.get("end", ""))
    try:
        # Keep the same supported input format and local-time semantics as the editor.
        if len(day) != 10 or (start and len(start) != 5) or (end and len(end) != 5):
            raise ValueError()
        if end and (not start or end <= start):
            raise ValueError()
        parsed = polls.parse_options(json.dumps([{"date": day, "start": start, "end": end,
                                                  "note": str(data.get("note", ""))[:120]}]))
        if len(parsed) != 1:
            raise ValueError()
        row = parsed[0]
        if (row["starts_at"].date() if row["all_day"] else to_local(row["starts_at"]).date()) < to_local(utcnow()).date():
            raise ValueError()
        if not row["all_day"] and row["starts_at"] < utcnow():
            raise ValueError()
    except (ValueError, OverflowError):
        raise HTTPException(422, "Bitte ein gültiges zukünftiges Datum und passende Uhrzeiten angeben.")
    return row


def key(row, duration):
    start = row["starts_at"] if isinstance(row, dict) else row.starts_at
    end = row["ends_at"] if isinstance(row, dict) else row.ends_at
    all_day = row["all_day"] if isinstance(row, dict) else row.all_day
    return (start, None if all_day else (end or start + timedelta(minutes=duration)), all_day)


def pending(db, poll):
    return list(db.scalars(select(PollSuggestion).where(PollSuggestion.poll_id == poll.id,
                PollSuggestion.status == "pending").order_by(PollSuggestion.created_at, PollSuggestion.id)))


def history(db, poll, participant=None):
    query = select(PollSuggestion).where(PollSuggestion.poll_id == poll.id)
    if participant is not None:
        query = query.where(PollSuggestion.participant_id == participant.id)
    return list(db.scalars(query.order_by(PollSuggestion.created_at.desc(), PollSuggestion.id.desc()).limit(100)))


def announce(db, poll, option, proposer_id, moderated):
    """Only call after a proposal has been accepted, in the same transaction."""
    cfg = get_settings(db)
    label = polls.option_parts(option)["label"]
    extra = {"termin": label}
    sent = set()
    owner = poll.owner
    if poll.suggestion_notify_owner and owner and owner.active and owner.email:
        subject, body = mailtpl.render(db, "poll_suggestion_owner", {
            "name": owner.name, "titel": poll.title, "termin": label,
            "link": settings.portal_base_url.rstrip("/") + f"/polls/{poll.id}?tab=conduct"}, cfg)
        notify.enqueue(db, owner.email, subject, body, "poll_suggestion_owner", cfg, per_hour=20)
        sent.add(owner.email.casefold())
    audience = poll.suggestion_notify_audience
    for person in poll.participants:
        if not person.email:
            continue
        if person.id == proposer_id:
            if not (moderated and poll.suggestion_notify_proposer):
                continue
        elif audience == "none" or (audience == "answered" and not person.answered_at):
            continue
        if person.email.casefold() in sent:
            continue
        if polls._mail(db, poll, person, "poll_suggestion_participant", None, cfg, extra, per_hour=20):
            sent.add(person.email.casefold())


def publish(db, poll, proposal, actor_id=None):
    if not available(poll):
        raise HTTPException(409, "Die Abstimmung ist nicht mehr offen.")
    if (proposal.starts_at.date() if proposal.all_day else to_local(proposal.starts_at).date()) < to_local(utcnow()).date() or (not proposal.all_day and proposal.starts_at < utcnow()):
        raise HTTPException(409, "Dieser Terminvorschlag liegt bereits in der Vergangenheit.")
    if len(poll.options) >= polls.MAX_OPTIONS:
        raise HTTPException(409, "Die Höchstzahl der Terminvorschläge ist erreicht.")
    k = key(proposal, poll.duration_minutes)
    if any(key(o, poll.duration_minutes) == k for o in poll.options):
        raise HTTPException(409, "Dieser Termin ist bereits vorhanden.")
    option = PollOption(starts_at=proposal.starts_at, ends_at=proposal.ends_at,
                        all_day=proposal.all_day, note=proposal.note)
    poll.options.append(option)
    db.flush()
    proposal.status = "approved"
    proposal.option_id = option.id
    proposal.decided_at = utcnow()
    proposal.decided_by = actor_id
    poll_lifecycle.mark_used(poll)
    announce(db, poll, option, proposal.participant_id, actor_id is not None)
    return option


def submit(db, poll, person, data, *, locked=False):
    if not locked:
        lock(db, poll)
    # The personal link proves participation; deleted participants cannot submit.
    if not available(poll) or not poll.allow_suggestions:
        raise HTTPException(409, "Für diese Umfrage können keine Termine vorgeschlagen werden.")
    current = db.get(PollParticipant, person.id, populate_existing=True) if person is not None else None
    if current is None or current.poll_id != poll.id or current.retired_at:
        raise HTTPException(403, "Bitte zuerst an der Umfrage teilnehmen.")
    row = validate(data)
    k = key(row, poll.duration_minutes)
    if any(key(o, poll.duration_minutes) == k for o in poll.options) or any(
            key(o, poll.duration_minutes) == k for o in pending(db, poll)):
        raise HTTPException(409, "Dieser Termin ist bereits vorhanden oder wurde schon vorgeschlagen.")
    if len(poll.options) >= polls.MAX_OPTIONS or len(pending(db, poll)) >= MAX_PENDING:
        raise HTTPException(409, "Die Höchstzahl der Terminvorschläge ist erreicht.")
    count = db.scalar(select(func.count()).select_from(PollSuggestion).where(
        PollSuggestion.poll_id == poll.id, PollSuggestion.participant_id == person.id))
    if count >= MAX_PER_PARTICIPANT:
        raise HTTPException(409, "Sie haben die Höchstzahl eigener Vorschläge erreicht.")
    proposal = PollSuggestion(poll_id=poll.id, participant_id=person.id, **row)
    db.add(proposal)
    db.flush()
    if not poll.approve_suggestions:
        publish(db, poll, proposal)
    return proposal


def decide(db, poll, proposal_id, actor, action):
    lock(db, poll)
    poll_lifecycle.mutable(poll)
    poll_lifecycle.require_owner(poll, actor)
    proposal = db.get(PollSuggestion, proposal_id, populate_existing=True)
    if proposal is None or proposal.poll_id != poll.id:
        raise HTTPException(404, "Vorschlag nicht gefunden.")
    if proposal.status != "pending":
        raise HTTPException(409, "Dieser Vorschlag wurde bereits bearbeitet.")
    if action == "approve":
        if not poll.allow_suggestions:
            raise HTTPException(409, "Eigene Terminvorschläge sind derzeit deaktiviert.")
        publish(db, poll, proposal, actor.id)
    elif action == "reject":
        proposal.status = "rejected"
        proposal.decided_at = utcnow()
        proposal.decided_by = actor.id
    else:
        raise HTTPException(422, "Unbekannte Aktion.")
    return proposal

def preserve_concurrent_options(db, poll, wanted, snapshot):
    """An old editor or restored draft must not silently erase newly published proposals."""
    shown = {int(v) for v in str(snapshot or "").split(",") if v.isdigit()}
    published_ids = set(db.scalars(select(PollSuggestion.option_id).where(
        PollSuggestion.poll_id == poll.id, PollSuggestion.status == "approved",
        PollSuggestion.option_id.is_not(None))))
    existing_keys = {key(o, poll.duration_minutes): i for i, o in enumerate(wanted)}
    for option in poll.options:
        if option.id not in published_ids or option.id in shown:
            continue
        k = key(option, poll.duration_minutes)
        row = {"starts_at": option.starts_at, "ends_at": option.ends_at,
               "all_day": option.all_day, "note": option.note}
        if k in existing_keys:
            # Keep the actual published row and its option ID even if the stale
            # editor independently added an equivalent date with another end format.
            wanted[existing_keys[k]] = row
        else:
            existing_keys[k] = len(wanted)
            wanted.append(row)
    return wanted
