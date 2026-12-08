"""Readiness and responsibility determine work, rather than merely missing decisions."""
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from test_circulations import actors  # noqa: F401
from test_native_tasks import task_people  # noqa: F401
from app import task_overview as work, workflow, circulations, resources


def test_sources_share_priority_but_pool_and_blocked_never_become_personal_work(monkeypatch):
    now = datetime(2026, 1, 20, 12)
    user = NS(id=1)
    response = NS(id=7, form_id=2, ref_no='AN-7', form=NS(title='Formular'))
    def task(id, assignee, due):
        return NS(id=id, response=response, assignee_id=assignee, assignee=NS(name='Vertretene Person'),
                  group=NS(name='Personal'), kind='task', name=f'Schritt {id}', due_at=due)
    monkeypatch.setattr(workflow, 'my_tasks', lambda db, user: [task(1, 1, now+timedelta(days=2)), task(2, None, now-timedelta(days=4)), task(3, 2, now-timedelta(days=1))])
    monkeypatch.setattr(workflow, 'waiting_requests', lambda db, user: [NS(title='Unterlagen', response=response, due_at=now-timedelta(days=8))])
    def circulation(id, ready):
        return dict(row=NS(id=id), title=f'Umlauf {id}', recipient_id=id, due=now-timedelta(days=3), ready=ready,
                    action='Freigabe erforderlich', done=0, required=1, proxy=False, stopped=not ready, recipient_name='Empfänger')
    monkeypatch.setattr(circulations, 'pending_tasks', lambda db, user: [circulation(8, True), circulation(9, False)])
    booking = NS(ref='B-1', resource=NS(name='Raum'), name='Buchender')
    monkeypatch.setattr(resources, 'booking_tasks', lambda db, user: [dict(booking=booking, label='Übergabe', href='/resources/bookings/1', due=now, note='', icon='fa-key')])
    monkeypatch.setattr(resources, 'when_text', lambda booking: 'heute')
    view = work.collect(None, user, {'applications', 'circulations', 'resources'}, now=now)
    assert view['count'] == 4 and view['overdue'] == 2
    assert [item['title'] for item in view['ready']][:2] == ['Umlauf 8', 'Schritt 3']
    assert view['group_count'] == 1 and view['pool'][0]['claim_url'].endswith('/task/2')
    assert view['waiting_count'] == 2 and all(not item['late'] for item in view['waiting'])
    proxy = work.filtered(view, 'proxy')
    assert [item['title'] for item in proxy['ready']] == ['Schritt 3']
    assert not proxy['pool'] and not proxy['waiting']
    grouped = work.filtered(view, 'group', 'application')
    assert not grouped['ready'] and len(grouped['pool']) == 1


def test_disabled_sources_are_not_read(monkeypatch):
    def forbidden(*args): raise AssertionError('Disabled module was accessed')
    monkeypatch.setattr(workflow, 'my_tasks', forbidden)
    monkeypatch.setattr(circulations, 'pending_tasks', forbidden)
    monkeypatch.setattr(resources, 'booking_tasks', forbidden)
    view = work.collect(None, NS(id=1), set())
    assert not view['available'] and view['count'] == view['waiting_count'] == view['group_count'] == 0
    assert work.filtered(view, 'invalid', 'invalid')['scope'] == 'all'


def test_actual_resource_viewer_has_no_management_task_and_future_deadline_is_not_late(db, actors):
    from app.db import Resource, ResourceBooking, ResourceShare, Absence, utcnow
    import secrets
    token = secrets.token_hex(6)
    now = utcnow()
    resource = Resource(name='Privater Aufgabenraum', slug='tasks-' + token, owner_id=actors[0].id, public=False)
    db.add(resource); db.flush()
    booking = ResourceBooking(resource_id=resource.id, ref='TASK-' + token, token=token, status='requested',
                              starts_at=now+timedelta(days=5), ends_at=now+timedelta(days=6), name='Kunde', email='task@example.org')
    share = ResourceShare(resource_id=resource.id, user_id=actors[1].id, level=2)
    db.add_all([booking, share]); db.commit()
    try:
        assert work.collect(db, actors[3], {'resources'}, now=now)['count'] == 0
        assert work.collect(db, actors[1], {'resources'}, now=now)['count'] == 0
        share.level = 3; db.commit()
        view = work.collect(db, actors[1], {'resources'}, now=now)
        assert view['count'] == 1 and view['overdue'] == 0 and not view['ready'][0]['late']
        assert view['ready'][0]['href'] == f'/resources/bookings/{booking.id}'
        from app import absence
        share.level = 2
        resource.manager_user_id = actors[0].id
        db.add(Absence(user_id=actors[0].id, substitute_id=actors[1].id, created_by=actors[0].id,
                       starts_on=absence.today(), ends_on=absence.today(), status='confirmed'))
        db.commit()
        proxy = work.collect(db, actors[1], {'resources'}, now=now)
        assert proxy['ready'][0]['scope'] == 'proxy'
        assert len(work.filtered(proxy, 'proxy')['ready']) == 1
        assert not work.filtered(proxy, 'personal')['ready']
    finally:
        db.delete(share); db.delete(booking); db.delete(resource); db.commit()


def test_required_dashboard_work_survives_hidden_tiles_and_waiting_is_collapsed(db, actors):
    import json
    from app.db import CirculationRecipient, get_settings, utcnow
    from test_circulations import make
    from conftest import login, settings
    old = get_settings(db)
    settings(module_applications='0', module_resources='0', module_circulations='1')
    try:
        actors[1].dashboard_json = json.dumps({'hidden': ['tasks', 'circulations']})
        db.commit()
        now = utcnow()
        row, _, _ = make(db, actors, title='EmployeeWorkFocus', due_on=(now+timedelta(days=2)).isoformat())
        blocked, version, recipient = make(db, actors, title='BlockedWorkFocus', mode='approval', sequential=True,
                                           due_on=(now+timedelta(days=1)).isoformat())
        version_data = json.loads(version.content_json)
        version_data['due_on'] = (now-timedelta(days=2)).isoformat()
        version.content_json = json.dumps(version_data)
        recipient.position = 2
        db.add(CirculationRecipient(version_id=version.id, user_id=actors[2].id, name=actors[2].name,
                                   email=actors[2].email, position=1))
        db.commit()
        c = login(actors[1].email, 'passwort-test-123')
        html = c.get('/').text
        focus = html[html.index('id="dash-act-title"'):html.index('id="dash-today-title"')]
        assert 'EmployeeWorkFocus' in focus and f'/umlaeufe/{row.id}' in focus
        assert 'BlockedWorkFocus' not in focus
        tasks = c.get('/tasks').text
        assert '<details class="card task-results mb-3" id="waiting">' in tasks
        assert 'BlockedWorkFocus' in tasks and 'überfällig seit' not in tasks
        assert work.collect(db, actors[1], {'circulations'}, now=now)['overdue'] == 0
    finally:
        db.rollback()
        settings(**{key: old.get(key, '') for key in ('module_applications', 'module_resources', 'module_circulations')})

def test_deadline_windows_use_local_days_and_preserve_order():
    from app.db import LOCAL_TZ
    from datetime import timezone
    current = datetime(2026, 12, 8, 21, 0, tzinfo=LOCAL_TZ)
    def utc(day):
        return day.astimezone(timezone.utc).replace(tzinfo=None)
    def item(name, local_due):
        due = utc(local_due) if local_due else None
        return dict(title=name, due=due, late=bool(due and due < utc(current)))
    rows = [item('heute schon abgelaufen', current-timedelta(hours=2)),
            item('heute offen', current+timedelta(hours=1)),
            item('morgen', current+timedelta(hours=4)),
            item('am siebten Tag', current+timedelta(days=7)),
            item('am achten Tag', current+timedelta(days=8)),
            item('ohne Datum', None)]
    assert [(g['key'], [r['title'] for r in g['items']]) for g in work.deadline_groups(rows, utc(current))] == [
        ('overdue', ['heute schon abgelaufen']), ('today', ['heute offen']),
        ('week', ['morgen', 'am siebten Tag']), ('later', ['am achten Tag']), ('undated', ['ohne Datum'])]
    assert work.deadline_groups([], utc(current)) == []


def test_next_steps_hide_unavailable_predecessors_and_keep_review_queue_personal(db, task_people):
    from app import tasks
    from app.db import utcnow
    from app.task_models import TaskCheck
    from test_native_tasks import client_for
    owner, worker, colleague, _ = task_people

    def add(title, assignee, **options):
        return tasks.create(db, owner, dict(title=title, assignee_id=assignee.id, **options))

    private = add('Nicht sichtbarer Vorgänger', colleague)
    visible = add('Sichtbarer Vorgänger', worker)
    blocked = add('Blockierte Arbeit', worker)
    tasks.add_dependency(db, owner, blocked, private.id)
    tasks.add_dependency(db, owner, blocked, visible.id)
    checklist = add('Nachweise prüfen', worker)
    tasks.add_initial_checks(db, owner, checklist, ['Erster Nachweis', 'Zweiter Nachweis'])
    waiting_review = add('Freigabe angefordert', worker, requires_review='1')
    tasks.transition(db, worker, waiting_review, 'done')
    db.commit()

    overview = work.collect(db, worker, {'tasks'}, now=utcnow())
    waiting = next(item for item in overview['waiting'] if item['native_id'] == blocked.id)
    assert waiting['blocked'] and waiting['dependencies'] == [{'id': visible.id, 'title': visible.title}]
    assert 'done' not in waiting['status_choices']
    check = next(item for item in overview['ready'] if item['native_id'] == checklist.id)
    assert (check['check_done'], check['check_total']) == (0, 2)
    assert 'done' not in check['status_choices']
    worker_client, _ = client_for(worker)
    html = worker_client.get('/tasks?view=list').text
    assert private.title not in html and f'/aufgaben/{private.id}?' not in html
    assert f'/aufgaben/{visible.id}?back=' in html and '#checks-title' in html
    assert '0 von 2 erledigt' in html
    assert 'Freigaben prüfen (1)' not in html
    assert work.filtered(overview, perspective='review')['result_count'] == 0

    owner_overview = work.filtered(work.collect(db, owner, {'tasks'}), perspective='review')
    assert [item['native_id'] for item in owner_overview['ready']] == [waiting_review.id]

    db.query(TaskCheck).filter(TaskCheck.task_id == checklist.id).update({TaskCheck.done: True})
    db.commit()
    check = next(item for item in work.collect(db, worker, {'tasks'})['ready'] if item['native_id'] == checklist.id)
    assert (check['check_done'], check['check_total']) == (2, 2)
    assert 'done' in check['status_choices']
