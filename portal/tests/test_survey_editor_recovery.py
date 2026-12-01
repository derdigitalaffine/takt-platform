import json
from datetime import datetime
from urllib.parse import urlsplit
from sqlalchemy import select
from app import polls as pl,survey_validation as sv
from app.db import Poll,Vote,SurveyEditorDraft,SessionLocal,User
from conftest import login,csrf_of,settings

ADMIN=("admin@example.org","admin-passwort-123")

def test_validation_rejects_bad_row_instead_of_dropping_other_rows():
    good={"date":"2030-05-10","start":"10:00","end":"","note":"Behalten"}
    bad={"date":"2030-05-11","start":"15:00","end":"13:00","note":"Korrigieren"}
    rows,errors=sv.poll_rows(json.dumps([good,bad]))
    assert rows==[good,bad] and any("Termin 2" in e for e in errors)
    assert sv.poll_rows(json.dumps([good,good]))[1]

def test_poll_duration_consistent_in_display_calendar_and_meeting():
    poll=Poll(title="ViKo",duration_minutes=90)
    from app.db import PollOption
    from app import ics
    from icalendar import Calendar
    row=PollOption(starts_at=datetime(2030,5,10,8),all_day=False)
    poll.options.append(row)
    assert pl.option_parts(row)["time"]=="10:00–11:30"
    assert pl.option_start_local(row,poll)==(row.starts_at,90)
    event=next(e for e in Calendar.from_ical(pl.final_calendar(poll,row)).walk() if e.name=="VEVENT")
    assert (event.decoded("DTEND")-event.decoded("DTSTART")).total_seconds()==5400
    row.ends_at=datetime(2030,5,10,8,45)
    assert pl.option_parts(row)["time"]=="10:00–10:45"
    assert pl.option_start_local(row,poll)[1]==45

def test_invalid_poll_post_preserves_input_and_private_draft():
    settings(module_polls="1")
    c=login(*ADMIN)
    page=c.get("/polls/new");csrf=csrf_of(page.text)
    draft_url="/umfragen/editor-entwurf/poll:new"
    options=[{"date":"2030-05-10","start":"10:00","end":"","note":"Erster"},{"date":"2030-05-11","start":"14:00","end":"12:00","note":"Zweiter"}]
    fields={"title":["Recovery poll"],"duration":["90"],"options_json":[json.dumps(options)],"hidden":["1"]}
    assert c.post(draft_url,data={"csrf":csrf,"operation":"save","payload":json.dumps(fields)}).status_code==200
    assert c.get(draft_url).json()["fields"]==fields
    with SessionLocal() as db:
        user=db.scalar(select(User).where(User.email==ADMIN[0]))
        snapshot=db.get(SurveyEditorDraft,(user.id,"poll:new"))
        assert "Recovery poll" not in snapshot.payload_enc
    values={"csrf":csrf,"title":"Recovery poll","duration":"90","options_json":json.dumps(options),"hidden":"1","description":"Wert behalten"}
    response=c.post("/polls/new",data=values,follow_redirects=False)
    assert response.status_code==422
    assert "Recovery poll" in response.text and "Wert behalten" in response.text and "Zweiter" in response.text
    assert "Termin 2" in response.text
    assert c.get(draft_url).json()["fields"]==fields
    options[1]["end"]=""
    response=c.post("/polls/new",data={**values,"options_json":json.dumps(options)},follow_redirects=False)
    assert response.status_code==303
    pid=int(urlsplit(response.headers["location"]).path.rsplit("/",1)[1])
    try:
        assert c.get(draft_url).json() is None
        with SessionLocal() as db:
            poll=db.get(Poll,pid)
            assert poll.duration_minutes==90 and len(poll.options)==2 and not poll.published_at
    finally:
        with SessionLocal() as db:db.delete(db.get(Poll,pid));db.commit()

def test_invalid_text_vote_keeps_all_form_values():
    settings(module_polls="1")
    c=login(*ADMIN)
    page=c.get("/votes/new?simple=1")
    csrf=csrf_of(page.text)
    questions=[{"title":"Ziel?","kind":"single","options":[{"label":"A"},{"label":"B"}]},{"title":"","kind":"single","options":[{"label":"C"},{"label":"D"}]}]
    response=c.post("/votes/new",data={"csrf":csrf,"simple":"1","title":"Recovery vote","description":"Bitte behalten","ends_at":"2030-05-01T10:00","chart":"column","secrecy":"open","access":"invite","allow_change":"1","results":"live","questions_json":json.dumps(questions)},follow_redirects=False)
    assert response.status_code==422 and "Recovery vote" in response.text and "Bitte behalten" in response.text
    assert "2030-05-01T10:00" in response.text and "Frage 2 braucht einen Text" in response.text
    assert 'id="v-chart-col" value="column" checked' in response.text
