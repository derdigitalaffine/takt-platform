"""Public participation and results reuse one uncached snapshot."""

import json
from uuid import uuid4

from app import votes
from app.db import Vote, VoteBallot, VoteQuestion, VoteVoter
from conftest import client, settings


def test_live_results_and_editable_ballot_share_a_snapshot(db, monkeypatch):
    settings(module_polls="1", module_votes="1")
    vote = Vote(owner_id=1, title="Synthetische Abstimmung", status="open", results="live",
                secrecy="open", allow_change=True, access="codes", public_token=uuid4().hex)
    db.add(vote)
    db.flush()
    question = VoteQuestion(vote_id=vote.id, title="Beispiel", kind="single",
                            options_json='[{"id":"a","label":"A"},{"id":"b","label":"B"}]')
    voter = VoteVoter(vote_id=vote.id, name="Testperson", token=uuid4().hex, confirmed=True, voted=True)
    db.add_all([question, voter])
    db.flush()
    ballot = VoteBallot(id=uuid4().hex, vote_id=vote.id, voter_id=voter.id,
                        receipt=uuid4().hex, answers_json=json.dumps({str(question.id): ["a"]}))
    db.add(ballot)
    db.commit()

    counts = {"ballots": 0, "existing_ballot": 0}
    for name in counts:
        original = getattr(votes, name)
        def counted(*args, original=original, name=name):
            counts[name] += 1
            return original(*args)
        monkeypatch.setattr(votes, name, counted)

    visitor = client()
    public = visitor.get(f"/v/{vote.public_token}")
    assert public.status_code == 200 and "Zugangscode prüfen" in public.text
    assert "/static/vote-ballot.js" not in public.text
    assert counts == {"ballots": 1, "existing_ballot": 0}
    report = visitor.get(f"/v/{vote.public_token}/results.json")
    assert report.status_code == 200 and report.json()["turnout"]["ballots"] == 1
    assert report.json()["results"][0]["items"][0]["value"] == 1
    assert counts == {"ballots": 2, "existing_ballot": 0}

    personal = visitor.get(f"/v/p/{voter.token}")
    assert personal.status_code == 200 and 'value="a" checked' in personal.text
    assert personal.headers["Cache-Control"] == "no-store"
    assert personal.headers["Referrer-Policy"] == "no-referrer"
    assert "/static/vote-ballot.js" in personal.text
    assert counts == {"ballots": 3, "existing_ballot": 1}


def test_frozen_results_count_without_loading_ballot_contents(db, monkeypatch):
    vote = Vote(owner_id=1, title="Abgeschlossene Testabstimmung", status="closed", secrecy="anonymous",
                public_token=uuid4().hex)
    db.add(vote)
    db.flush()
    db.add(VoteBallot(id=uuid4().hex, vote_id=vote.id, receipt=uuid4().hex, answers_json="{}"))
    db.flush()
    frozen = [{"title": "Beispiel"}]
    monkeypatch.setattr(votes, "frozen", lambda current: frozen)
    def unexpected(*args):
        raise AssertionError("The frozen result must not load stored ballots")
    monkeypatch.setattr(votes, "ballots", unexpected)
    assert votes.result_snapshot(db, vote) == (frozen, 1)
    assert votes.result_snapshot(db, vote, with_count=False) == (frozen, 0)
    db.rollback()
