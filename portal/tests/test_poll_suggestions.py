"""Participant proposals are private until approved; publishing never invents votes."""
import json
from datetime import timedelta
import pytest
from sqlalchemy import select

from app import polls, poll_suggestions as ps
from app.db import Poll, PollOption, PollParticipant, PollSuggestion, SessionLocal, User, utcnow
from app.security import new_link_token, hash_password
from conftest import client, csrf_of, login, settings

ADMIN = ("admin@example.org", "admin-passwort-123")
OTHER = ("proposal-outsider@example.org", "proposal-password")


@pytest.fixture
def scenario(monkeypatch):
    settings(module_polls="1")
    sent = []
    def enqueue(db, address, subject, body, kind, cfg=None, **kwargs):
        if kind.startswith("poll_suggestion"):
            sent.append((address, subject, body, kind))
        return True
    monkeypatch.setattr(polls.notify, "enqueue", enqueue)
    with SessionLocal() as db:
        owner = db.scalar(select(User).where(User.email == ADMIN[0]))
        outsider = User(email=OTHER[0], name="Proposal outsider", password_hash=hash_password(OTHER[1]),
                        permissions="polls", must_change_password=False)
        db.add(outsider)
        db.flush()
        poll = Poll(owner_id=owner.id, title="Vorschlagstest", public_token=new_link_token(),
                    published_at=utcnow(), closed=False, allow_suggestions=True,
                    approve_suggestions=True, suggestion_notify_owner=True,
                    suggestion_notify_audience="answered", suggestion_notify_proposer=True)
        db.add(poll)
        db.flush()
        old = PollOption(poll_id=poll.id, starts_at=utcnow()+timedelta(days=4), note="Bisheriger Termin")
        db.add(old)
        db.flush()
        proposer = PollParticipant(poll_id=poll.id, name="Vorschlagende Person", email="proposer@example.org",
                                   edit_token=new_link_token(), answers_json=json.dumps({str(old.id):"yes"}), answered_at=utcnow())
        answered = PollParticipant(poll_id=poll.id, name="Abgestimmt", email="answered@example.org",
                                   edit_token=new_link_token(), answers_json=json.dumps({str(old.id):"maybe"}), answered_at=utcnow())
        waiting = PollParticipant(poll_id=poll.id, name="Eingeladen", email="waiting@example.org", edit_token=new_link_token())
        db.add_all([proposer, answered, waiting])
        db.commit()
        value = dict(id=poll.id, old=old.id, proposer=proposer.id, personal="/t/p/"+proposer.edit_token,
                     other="/t/p/"+answered.edit_token, public="/t/"+poll.public_token, waiting=waiting.id,
                     outsider=outsider.id, owner=owner.id, sent=sent)
    yield value
    with SessionLocal() as db:
        db.delete(db.get(Poll, value["id"]))
        db.delete(db.get(User, value["outsider"]))
        db.commit()


def proposal_data(**kwargs):
    day = (utcnow()+timedelta(days=20)).date().isoformat()
    return dict(date=day, start="10:00", end="", note="Zusätzlicher Vorschlag", **kwargs)


def post_proposal(c, path, data):
    page = c.get(path)
    assert page.status_code == 200
    return c.post(path+"/suggest", data={"csrf":csrf_of(page.text), **data})


def decision(c, scenario, proposal_id, action):
    path = "/polls/"+str(scenario["id"])
    token = csrf_of(c.get(path+"?tab=conduct").text)
    return c.post(path+"/suggestions/"+str(proposal_id), data={"csrf":token, "action":action})


def test_moderated_visibility_notifications_and_ballot_preservation(scenario):
    c = client()
    result = post_proposal(c, scenario["personal"], proposal_data())
    assert result.status_code == 303
    assert scenario["sent"] == []
    own = c.get(scenario["personal"])
    assert "Wartet auf Freigabe" in own.text
    assert "Zusätzlicher Vorschlag" in own.text
    other = client().get(scenario["other"])
    assert "Zusätzlicher Vorschlag" not in other.text
    with SessionLocal() as db:
        poll = db.get(Poll, scenario["id"])
        pending = ps.pending(db, poll)
        assert len(pending) == 1 and len(poll.options) == 1
        pid = pending[0].id
    assert post_proposal(c, scenario["personal"], proposal_data()).status_code == 409
    admin = login(*ADMIN)
    assert "Zusätzlicher Vorschlag" in admin.get(f"/polls/{scenario['id']}?tab=conduct").text
    outsider = login(*OTHER)
    page = outsider.get("/umfragen")
    unauthorized = outsider.post(f"/polls/{scenario['id']}/suggestions/{pid}",
                                 data={"csrf":csrf_of(page.text),"action":"approve"})
    assert unauthorized.status_code in (403,404)
    assert scenario["sent"] == []
    assert decision(admin, scenario, pid, "approve").status_code == 303
    assert {x[0] for x in scenario["sent"]} == {ADMIN[0],"proposer@example.org","answered@example.org"}
    assert len(scenario["sent"]) == 3
    assert all("10:00" in x[2] for x in scenario["sent"])
    assert decision(admin, scenario, pid, "approve").status_code == 303
    assert len(scenario["sent"]) == 3
    other = client().get(scenario["other"])
    assert "Zusätzlicher Vorschlag" in other.text
    assert "Noch nicht bewertet" in other.text
    with SessionLocal() as db:
        poll = db.get(Poll, scenario["id"])
        p = db.get(PollParticipant, scenario["proposer"])
        row = db.get(PollSuggestion, pid)
        assert row.status == "approved" and row.option_id is not None
        assert p.answers == {str(scenario["old"]):"yes"}
        assert polls.tally(poll)[row.option_id]["no"] == 0
        assert polls.tally(poll)[row.option_id]["yes"] == 0
        assert row.decided_by == scenario["owner"]
        # A stale ballot cannot invent a negative vote on the newly published option.
        answers, error = polls.read_answers(poll, {"shown_options":str(scenario["old"]),
                          "o_"+str(scenario["old"]):"yes"}, p)
        assert not error and str(row.option_id) not in answers
        # A stale editor cannot erase the newly approved option.
        wanted = polls.parse_options(json.dumps([polls.option_input(poll.options[0])]))
        preserved = ps.preserve_concurrent_options(db,poll,wanted,str(scenario["old"]))
        assert len(preserved) == 2


def test_rejection_never_notifies_and_closed_or_disabled_disallows_new_proposals(scenario):
    c = client()
    assert post_proposal(c, scenario["personal"], proposal_data()).status_code == 303
    with SessionLocal() as db:
        pid = ps.pending(db, db.get(Poll, scenario["id"]))[0].id
    assert decision(login(*ADMIN), scenario, pid, "reject").status_code == 303
    assert scenario["sent"] == []
    assert "Abgelehnt" in c.get(scenario["personal"]).text
    assert "Zusätzlicher Vorschlag" not in client().get(scenario["other"]).text
    with SessionLocal() as db:
        poll = db.get(Poll, scenario["id"])
        assert len(poll.options) == 1
        assert db.get(PollSuggestion,pid).status == "rejected"
        poll.allow_suggestions = False
        db.commit()
    assert post_proposal(c, scenario["personal"], proposal_data()).status_code == 409
    with SessionLocal() as db:
        poll = db.get(Poll, scenario["id"])
        poll.allow_suggestions = True
        poll.closed = True
        db.commit()
    assert post_proposal(c, scenario["personal"], proposal_data()).status_code == 409
    assert not scenario["sent"]


def test_direct_public_proposal_without_vote_and_audience_all(scenario):
    with SessionLocal() as db:
        poll = db.get(Poll, scenario["id"])
        poll.approve_suggestions = False
        poll.suggestion_notify_owner = False
        poll.suggestion_notify_audience = "all"
        db.commit()
    guest = client()
    result = post_proposal(guest, scenario["public"], proposal_data(name="Neuer Gast", email="new-guest@example.org"))
    assert result.status_code == 303
    assert result.headers["location"].startswith("/t/p/")
    assert {x[0] for x in scenario["sent"]} == {"proposer@example.org","answered@example.org","waiting@example.org"}
    page = guest.get(result.headers["location"].split("#")[0])
    assert "Freigegeben" in page.text
    with SessionLocal() as db:
        poll = db.get(Poll, scenario["id"])
        assert len(poll.options) == 2
        row = db.scalar(select(PollSuggestion).where(PollSuggestion.poll_id==poll.id))
        person = db.get(PollParticipant,row.participant_id)
        assert person.answered_at is None and person.answers == {}
        assert row.status == "approved" and row.decided_by is None


def test_invalid_dates_and_feature_settings(scenario):
    c = client()
    invalid = proposal_data()
    invalid.update(start="11:00",end="10:00")
    assert post_proposal(c, scenario["personal"], invalid).status_code == 422
    invalid.update(date="2000-01-01",start="",end="")
    assert post_proposal(c, scenario["personal"], invalid).status_code == 422
    admin = login(*ADMIN)
    edit = admin.get(f"/polls/{scenario['id']}/edit")
    assert edit.status_code == 200 and 'name="suggestion_notify_proposer"' in edit.text
    with SessionLocal() as db:
        poll = db.get(Poll, scenario["id"])
        options = json.dumps([polls.option_input(o) for o in poll.options])
    result = admin.post(f"/polls/{scenario['id']}/edit",data={"csrf":csrf_of(edit.text),"title":"Vorschlagstest",
                        "options_json":options,"suggestion_settings":"1","allow_suggestions":"1",
                        "suggestion_notify_audience":"all","options_snapshot":str(scenario["old"])})
    assert result.status_code == 303
    with SessionLocal() as db:
        poll = db.get(Poll,scenario["id"])
        assert poll.allow_suggestions and not poll.approve_suggestions
        assert poll.suggestion_notify_audience == "all" and not poll.suggestion_notify_owner
