"""Native task boundaries, review, concurrent writes and the shared workplace."""
import secrets
from datetime import datetime
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm.exc import StaleDataError
from app import tasks as ts, task_capture, task_overview
from app.db import User, SessionLocal, get_settings
from app.task_models import Task, TaskActivity, TaskAttachment, TaskCheck, TaskComment, TaskParticipant, TaskDependency, TaskSeries, TaskReminder, TaskOccurrence, TaskExternal, TaskRule, TaskRuleRun
from conftest import login, csrf_of, settings


@pytest.fixture
def task_people(db):
    old = get_settings(db)
    settings(module_tasks='1')
    from app.security import hash_password
    key = secrets.token_hex(5)
    people = [User(name=name, email=f'task-{i}-{key}@example.org', permissions='tasks' if i < 3 else '',
                   password_hash=hash_password('task-passwort-123'), active=True)
              for i, name in enumerate(['Anna Eins', 'Bert Zwei', 'Anna Drei', 'Unbeteiligt'])]
    db.add_all(people); db.commit()
    yield people
    db.rollback()
    ids = list(db.scalars(select(Task.id).where(Task.creator_id.in_([u.id for u in people]))))
    for attachment in db.scalars(select(TaskAttachment).where(TaskAttachment.task_id.in_(ids))):
        if not attachment.is_reference and attachment.storage_key:
            ts.attachment_path(attachment).unlink(missing_ok=True)
    for model in (TaskRuleRun, TaskExternal, TaskOccurrence, TaskDependency, TaskReminder, TaskAttachment, TaskComment, TaskCheck, TaskParticipant, TaskActivity):
        if model is TaskDependency:
            db.query(model).filter((model.task_id.in_(ids)) | (model.blocker_id.in_(ids))).delete(synchronize_session=False)
        else:
            db.query(model).filter(model.task_id.in_(ids)).delete(synchronize_session=False)
    db.query(Task).filter(Task.id.in_(ids)).delete(synchronize_session=False)
    db.query(TaskSeries).filter(TaskSeries.creator_id.in_([u.id for u in people])).delete(synchronize_session=False)
    db.query(TaskRule).filter(TaskRule.creator_id.in_([u.id for u in people])).delete(synchronize_session=False)
    db.commit()
    for person in people: db.delete(person)
    db.commit()
    settings(module_tasks=old.get('module_tasks', '1'))


def make(db, people, **values):
    row = ts.create(db, people[0], dict(title='Präsentation vorbereiten', assignee_id=str(people[1].id), **values))
    db.commit()
    return row


def client_for(person):
    c = login(person.email, 'task-passwort-123')
    return c, csrf_of(c.get('/tasks').text)


def test_native_rights_validation_and_review(db, task_people):
    a, b, follower, stranger = task_people
    row = make(db, task_people, requires_review='1')
    with pytest.raises(HTTPException): ts.get(db, stranger, row.id)
    with pytest.raises(HTTPException): ts.create(db, stranger, {'title': 'No'})
    db.add(TaskParticipant(task_id=row.id, user_id=follower.id)); db.commit()
    assert ts.get(db, follower, row.id)
    with pytest.raises(HTTPException): ts.transition(db, follower, row, 'done')
    ts.transition(db, b, row, 'in_progress'); db.commit()
    ts.transition(db, b, row, 'done'); db.commit()
    assert row.status == 'review' and row.completed_at is None
    with pytest.raises(HTTPException): ts.transition(db, b, row, 'done')
    with pytest.raises(ts.Invalid): ts.transition(db, a, row, 'in_progress')
    ts.transition(db, a, row, 'in_progress', 'Bitte Zahlen ergänzen.'); db.commit()
    ts.transition(db, b, row, 'done'); db.commit()
    ts.transition(db, a, row, 'done'); db.commit()
    assert row.completed_by == a.id and row.completed_at
    assert db.scalar(select(TaskComment).where(TaskComment.task_id == row.id)).body == 'Bitte Zahlen ergänzen.'
    ts.transition(db, a, row, 'open'); db.commit()
    with pytest.raises(ts.Invalid): ts.update(db, a, row, {**ts.form_values(row), 'priority': 'wild'})
    b.active = False; db.commit()
    with pytest.raises(ts.Invalid): ts.values(db, ts.form_values(row), a)
    b.active = True; db.commit()


def test_forms_csrf_error_preservation_seen_and_disabled_module(db, task_people):
    row = make(db, task_people)
    a, b, _, outsider = task_people
    c, csrf = client_for(a)
    assert c.get(f'/aufgaben/{row.id}').status_code == 200
    db.refresh(row); assert row.seen_at is None
    assert c.post(f'/aufgaben/{row.id}/aktion', data={'action': 'status', 'status': 'done'}).status_code == 400
    d, token = client_for(b)
    html = d.get(f'/aufgaben/{row.id}').text
    db.refresh(row); assert row.seen_at is not None and 'Loslegen' in html
    stranger, _ = client_for(outsider)
    assert stranger.get(f'/aufgaben/{row.id}').status_code == 404
    bad = c.post('/aufgaben/neu', data={'csrf': csrf, 'title': 'Eingabe bleibt erhalten', 'assignee_id': 'nobody'})
    assert bad.status_code == 422 and 'Eingabe bleibt erhalten' in bad.text
    settings(module_tasks='0')
    assert d.get(f'/aufgaben/{row.id}').status_code == 404
    html = d.get('/tasks?source=native').text
    assert row.title not in html and 'value="native"' not in html and '/aufgaben/vorschau' not in html


def test_parser_dates_people_and_no_silent_ambiguity(task_people, monkeypatch):
    from zoneinfo import ZoneInfo
    from app import db as db_module
    monkeypatch.setattr(ts, "LOCAL_TZ", ZoneInfo("Europe/Berlin"))
    monkeypatch.setattr(db_module, "LOCAL_TZ", ZoneInfo("Europe/Berlin"))
    now = datetime(2026, 12, 31, 12)
    values, notices, _ = task_capture.parse('Plan bis morgen 14:30 @Bert #Marketing !hoch', task_people, task_people[0].id, now=now)
    assert values == dict(title='Plan', due_date='2027-01-01', due_time='14:30', assignee_id=str(task_people[1].id), priority='high', tags='Marketing')
    assert not notices
    values, notices, _ = task_capture.parse('Plan @Anna bis 31.02.2027', task_people, task_people[0].id, now=now)
    assert notices and not values['assignee_id'] and '31.02.2027' in values['title']
    assert task_capture.parse('Ganz normaler Text', [], 1, now=now)[0]['title'] == 'Ganz normaler Text'
    with pytest.raises(ts.Invalid): ts.local_date('2026-03-29T02:30')
    with pytest.raises(ts.Invalid): ts.local_date('2026-10-25T02:30')
    assert ts.local_date('2026-03-29T03:30') == datetime(2026, 3, 29, 1, 30)


@pytest.mark.parametrize(("raw", "title", "expected_date"), [
    ('Plan @Bert @"Anna Eins"', 'Plan @Bert @"Anna Eins"', ""),
    ('Plan @Bert @Unbekannt bis 18.12.2026 #Planung', 'Plan @Bert @Unbekannt', "2026-12-18"),
    ('Plan @"Gruppe Montag" @Bert bis Freitag', 'Plan @"Gruppe Montag" @Bert', "2026-12-11"),
    ('Plan @Bert @Bert', 'Plan @Bert @Bert', ""),
    ('Plan @"Gruppe Montag 15 Uhr" @Bert', 'Plan @"Gruppe Montag 15 Uhr" @Bert', ""),
])
def test_capture_never_selects_the_first_of_multiple_mentions(task_people, raw, title, expected_date):
    proposed, notices, _ = task_capture.parse(raw, task_people, task_people[0].id, now=datetime(2026, 12, 7, 12))
    assert proposed["assignee_id"] == ""
    assert proposed["title"] == title
    assert proposed["due_date"] == expected_date
    assert any("mehrere Namensangaben" in notice for notice in notices)


def test_quick_capture_requires_explicit_person_after_multiple_mentions(db, task_people):
    a, b, _, _ = task_people
    client, token = client_for(a)
    response = client.post("/aufgaben/vorschau", data={
        "csrf": token, "capture": 'Plan @Bert @"Anna Eins"',
    })
    assert response.status_code == 200 and "mehrere Namensangaben" in response.text
    assert 'name="title" value="Plan @Bert @&#34;Anna Eins&#34;"' in response.text
    assert " selected" not in re_capture_select(response.text)
    assert not db.scalar(select(Task.id).where(Task.creator_id == a.id))
    form = {"csrf": token, "inline_capture": "1", "title": "Plan", "assignee_id": ""}
    invalid = client.post("/aufgaben/neu", data=form)
    assert invalid.status_code == 422
    assert not db.scalar(select(Task.id).where(Task.creator_id == a.id))
    saved = client.post("/aufgaben/neu", data={**form, "assignee_id": str(b.id)})
    assert saved.status_code == 303
    created = db.scalar(select(Task).where(Task.creator_id == a.id))
    assert created is not None and created.assignee_id == b.id


def re_capture_select(html):
    return html.split('id="capture-person"', 1)[1].split("</select>", 1)[0]


@pytest.mark.parametrize(("raw", "title", "expected_time"), [
    ("Termin am Montag um 14:30 zusammenfassen bis Freitag 10:00",
     "Termin am Montag um 14:30 zusammenfassen", "10:00"),
    ("Termin am Montag um 14:30 zusammenfassen bis Freitag",
     "Termin am Montag um 14:30 zusammenfassen", ""),
    ("Sitzung um 14:30 dokumentieren bis Freitag um 10 Uhr",
     "Sitzung um 14:30 dokumentieren", "10:00"),
    ("Folie für heute vorbereiten bis 11.12.2026",
     "Folie für heute vorbereiten", ""),
])
def test_capture_prefers_explicit_deadline_and_leaves_title_dates_and_times(raw, title, expected_time):
    proposed, notices, _ = task_capture.parse(raw, [], 1, now=datetime(2026, 12, 7, 12))
    assert proposed["title"] == title
    assert (proposed["due_date"], proposed["due_time"]) == ("2026-12-11", expected_time)
    assert not notices


def test_capture_keeps_two_explicit_deadlines_in_the_text_for_manual_choice():
    raw = "Plan prüfen bis Donnerstag 10 Uhr oder bis Freitag 14 Uhr"
    proposed, notices, _ = task_capture.parse(raw, [], 1, now=datetime(2026, 12, 7, 12))
    assert proposed["title"] == raw
    assert not proposed["due_date"] and not proposed["due_time"]
    assert any("mehrere Fristen" in notice for notice in notices)


@pytest.mark.parametrize("now, expected", [
    (datetime(2026, 12, 31, 12), "2028-02-29"),
    (datetime(2028, 2, 29, 12), "2028-02-29"),
    (datetime(2096, 3, 1, 12), "2104-02-29"),
])
def test_capture_resolves_yearless_leap_day_to_the_next_calendar_occurrence(now, expected):
    proposed, notices, _ = task_capture.parse("Bestand prüfen bis 29.02. 09 Uhr", [], 1, now=now)
    assert proposed["title"] == "Bestand prüfen"
    assert (proposed["due_date"], proposed["due_time"]) == (expected, "09:00")
    assert not notices


def test_capture_does_not_roll_an_explicit_invalid_leap_day_into_another_year():
    proposed, notices, _ = task_capture.parse("Bestand prüfen bis 29.02.2027", [], 1, now=datetime(2026, 12, 31, 12))
    assert not proposed["due_date"] and "29.02.2027" in proposed["title"] and notices


@pytest.mark.parametrize("date_token, day, reason", [
    ("29.03.2026", "2026-03-29", "Diese Uhrzeit wird beim Zeitwechsel übersprungen."),
    ("25.10.2026", "2026-10-25", "Diese Uhrzeit kommt beim Zeitwechsel zweimal vor."),
])
def test_capture_warns_before_saving_at_timezone_gaps_and_folds(db, task_people, monkeypatch, date_token, day, reason):
    from zoneinfo import ZoneInfo
    monkeypatch.setattr(ts, "LOCAL_TZ", ZoneInfo("Europe/Berlin"))
    author = task_people[0]
    client, csrf = client_for(author)
    raw = f"Bestand prüfen bis {date_token} 02:30"
    preview = client.post("/aufgaben/vorschau", data={"csrf": csrf, "capture": raw})
    assert preview.status_code == 200 and "Bitte korrigieren Sie die Uhrzeit" in preview.text
    assert reason in preview.text
    assert raw in preview.text and 'name="due_time" value="02:30"' in preview.text
    fields = {"csrf": csrf, "inline_capture": "1", "original": raw, "title": "Bestand prüfen",
              "assignee_id": author.id, "due_date": day, "due_time": "02:30"}
    rejected = client.post("/aufgaben/neu", data=fields)
    assert rejected.status_code == 422 and raw in rejected.text and reason in rejected.text
    assert db.scalar(select(Task).where(Task.creator_id == author.id)) is None
    assert client.post("/aufgaben/neu", data={**fields, "due_time": "03:30"}).status_code == 303
    item = db.scalar(select(Task).where(Task.creator_id == author.id))
    assert item.due_at == ts.local_date(day + "T03:30") and item.due_has_time


def test_markdown_mentions_and_checklist_rights(db, task_people):
    row = make(db, task_people)
    html = str(ts.markdown('<script>alert(1)</script> [x](javascript:alert(1)) **okay**'))
    assert '<script>' not in html and 'href="javascript:' not in html and '<strong>okay</strong>' in html
    with pytest.raises(ts.Invalid): ts.comment(db, task_people[0], row, f'Hallo @[{task_people[3].id}]')
    ts.comment(db, task_people[0], row, f'Hallo @[{task_people[1].id}]'); db.commit()
    db.add(TaskCheck(task_id=row.id, title='Zahlen prüfen')); db.commit()
    with pytest.raises(ts.Invalid): ts.transition(db, task_people[1], row, 'done')


def test_stale_versions_do_not_overwrite(db, task_people):
    row = make(db, task_people)
    with SessionLocal() as second:
        old = second.get(Task, row.id)
        ts.transition(db, task_people[1], row, 'in_progress'); db.commit()
        old.title = 'Veraltetes Update'
        with pytest.raises(StaleDataError): second.commit()
    db.refresh(row)
    with pytest.raises(ts.Invalid): ts.check_version(row, {'version': row.version - 1})
    assert row.title == 'Präsentation vorbereiten'


def test_common_workplace_delegation_and_view_consistency(db, task_people):
    row = make(db, task_people, due_date='2026-01-01', priority='urgent', tags='Planung')
    owner = task_overview.collect(db, task_people[0], {'tasks'})
    assigned = task_overview.collect(db, task_people[1], {'tasks'})
    assert owner['count'] == 0 and len(owner['delegated']) == 1
    assert assigned['count'] == assigned['overdue'] == 1
    c, csrf = client_for(task_people[1])
    for mode in ['list', 'calendar', 'timeline']:
        r = c.get(f'/tasks?view={mode}&tag=Planung&date=2026-01-01')
        assert r.status_code == 200 and row.title in r.text and f'/aufgaben/{row.id}' in r.text
    assert 'tag=Planung' in c.get('/tasks').text


def test_attachments_traversal_spoofing_foreign_access_and_removal(db, task_people):
    row = make(db, task_people)
    c, token = client_for(task_people[0])
    r = c.post(f'/aufgaben/{row.id}/dateien', data={'csrf': token, 'version': row.version},
               files={'files': ('../../evil.html', b'<script>alert(1)</script>', 'image/png')})
    assert r.status_code == 303
    db.refresh(row)
    file = db.scalar(select(TaskAttachment).where(TaskAttachment.task_id == row.id))
    assert file.name == 'evil.html' and file.mime == 'application/octet-stream'
    r = c.get(f'/aufgaben/{row.id}/dateien/{file.id}?preview=true')
    assert r.status_code == 200 and r.headers['content-type'] == 'application/octet-stream'
    assert r.headers['content-disposition'].startswith('attachment') and r.headers['x-content-type-options'] == 'nosniff'
    outsider, _ = client_for(task_people[3])
    assert outsider.get(f'/aufgaben/{row.id}/dateien/{file.id}').status_code == 404
    another = ts.create(db, task_people[0], {'title': 'Andere Aufgabe'})
    db.commit()
    assert c.get(f'/aufgaben/{another.id}/dateien/{file.id}').status_code == 404
    assert c.post(f'/aufgaben/{row.id}/dateien/{file.id}/entfernen', data={'csrf':token,'version':row.version}).status_code == 303
    assert not ts.attachment_path(file).exists()


def test_dependencies_reject_cycle_unblock_once_and_hide_foreign_title(db, task_people):
    a = make(db, task_people)
    b = ts.create(db, task_people[0], {'title': 'Folgeschritt', 'assignee_id': task_people[1].id}); db.commit()
    ts.add_dependency(db, task_people[0], b, a.id); db.commit()
    with pytest.raises(ts.Invalid): ts.add_dependency(db, task_people[0], a, b.id)
    with pytest.raises(ts.Invalid): ts.transition(db, task_people[1], b, 'in_progress')
    view = task_overview.collect(db, task_people[1], {'tasks'})
    assert view['count'] == 1 and view['waiting_count'] == 1
    ts.transition(db, task_people[1], a, 'done'); db.commit()
    ts.transition(db, task_people[1], a, 'done'); db.commit()
    assert not ts.blockers(db,b)
    assert len(list(db.scalars(select(TaskActivity).where(TaskActivity.task_id == b.id, TaskActivity.kind == 'unblocked')))) == 1


def test_quick_capture_confirms_inline_and_keeps_ambiguous_input(db,task_people):
    c,token=client_for(task_people[0])
    response=c.post('/aufgaben/vorschau',data={'csrf':token,'capture':'Plan bis morgen @Anna #Planung !hoch'})
    assert response.status_code==200 and 'Meine Aufgaben' in response.text
    assert 'Kurz prüfen, dann loslegen' in response.text and 'mehrdeutig' in response.text
    assert 'name="inline_capture" value="1"' in response.text and 'name="title" value="Plan @Anna"' in response.text
    assert not db.scalar(select(Task))
    bad=c.post('/aufgaben/neu',data={'csrf':token,'inline_capture':'1','title':'Eingabe behalten','assignee_id':'','original':'Original'})
    assert bad.status_code==422 and 'Kurz prüfen, dann loslegen' in bad.text and 'Eingabe behalten' in bad.text


def test_delegation_keeps_completed_work_and_archive_is_findable(db,task_people):
    row=make(db,task_people)
    ts.transition(db,task_people[1],row,'done');db.commit()
    view=task_overview.collect(db,task_people[0],{'tasks'})
    assert row.title in [item['title'] for item in task_overview.filtered(view,perspective='delegated')['ready']]
    row.archived_at=ts.utcnow();db.commit()
    view=task_overview.collect(db,task_people[0],{'tasks'})
    assert not view['ready'] and not view['delegated'] and len(view['archive'])==1
    c,token=client_for(task_people[0])
    assert row.title in c.get('/tasks?perspective=archive').text


def test_dependency_diamond_only_unblocks_after_both_branches(db,task_people):
    first=make(db,task_people)
    branches=[ts.create(db,task_people[0],{'title':f'Zweig {i}','assignee_id':task_people[1].id}) for i in [1,2]]
    last=ts.create(db,task_people[0],{'title':'Gemeinsamer Abschluss','assignee_id':task_people[1].id});db.commit()
    for branch in branches:
        ts.add_dependency(db,task_people[0],branch,first.id)
        ts.add_dependency(db,task_people[0],last,branch.id)
    db.commit()
    ts.transition(db,task_people[1],first,'done');db.commit()
    ts.transition(db,task_people[1],branches[0],'done');db.commit()
    assert len(ts.blockers(db,last))==1
    ts.transition(db,task_people[1],branches[1],'done');db.commit()
    assert not ts.blockers(db,last)


def test_board_choices_offer_only_possible_next_steps(db,task_people):
    row=make(db,task_people,requires_review='1')
    choices=ts.status_choices(task_people[1],row)
    assert choices['done']=='Zur Freigabe einreichen' and 'cancelled' not in choices and 'review' not in choices
    assert 'done' not in ts.status_choices(task_people[1],row,unfinished=True)
    assert 'in_progress' not in ts.status_choices(task_people[1],row,blocked=True)
    ts.transition(db,task_people[1],row,'done');db.commit()
    assert not ts.status_choices(task_people[1],row)
    assert 'done' in ts.status_choices(task_people[0],row)


def test_batched_blockers_preserve_visibility_and_query_count(db, task_people):
    from sqlalchemy import event
    a, b, _, outsider = task_people
    tasks = [Task(title=f"Visible {i}", creator_id=a.id, assignee_id=b.id) for i in range(12)]
    hidden = Task(title="Hidden dependency", creator_id=outsider.id, assignee_id=outsider.id)
    completed = Task(title="Completed dependency", creator_id=a.id, assignee_id=b.id, status="done")
    db.add_all(tasks + [hidden, completed])
    db.flush()
    db.add_all([TaskDependency(task_id=row.id, blocker_id=hidden.id) for row in tasks])
    db.add(TaskDependency(task_id=tasks[0].id, blocker_id=completed.id))
    db.commit()
    ids = [row.id for row in tasks]
    # The helper makes no queries for an empty selection and uses one query
    # per batch even with hundreds of task IDs.
    queries = []
    connection = db.connection()
    def track(conn, cursor, statement, parameters, context, executemany):
        if "task_dependencies" in statement.lower():
            queries.append(statement)
    event.listen(connection, "before_cursor_execute", track)
    try:
        assert ts.blockers_by_task(db, []) == {}
        assert not queries
        result = ts.blockers_by_task(db, ids + list(range(-600, 0)))
        assert len(queries) == 2
        assert set(result) == set(ids)
        assert all([x.id for x in result[k]] == [hidden.id] for k in ids)
        queries.clear()
        view = task_overview.collect(db, b, {"tasks"})
        assert len(queries) == 1
        visible = [item for item in view["waiting"] if item.get("native_id") in ids]
        assert len(visible) == len(ids)
        assert all(item["blocked"] and item["dependencies"] == [] for item in visible)
    finally:
        event.remove(connection, "before_cursor_execute", track)
