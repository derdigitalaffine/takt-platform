"""Authenticated, read-only seminar lookup through the TAKT Agent HTTP entry point."""
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select

from app import agent_seminars, ai_provider, main
from app.ai_models import AIMessage
from app.db import Seminar, SeminarEnrollment, User, get_settings, set_setting
from app.security import hash_password
from conftest import csrf_of, login, settings


@pytest.fixture
def catalog(db, monkeypatch):
    old = get_settings(db)
    settings(module_ai='1', module_seminars='1')
    password = 'seminar-agent-passwort-123'
    suffix = uuid4().hex[:8]
    users = [
        User(name=name, email=f'{name}-{suffix}@example.org',
             password_hash=hash_password(password), permissions=permissions,
             must_change_password=False, active=True)
        for name, permissions in [('agent', 'ai_chat'), ('ohnechat', ''), ('leitung', 'seminars')]
    ]
    db.add_all(users)
    db.flush()
    label = f'Datenschutz {suffix}'
    rows = [
        Seminar(owner_id=users[2].id, title=label, status=status, channels=channels,
                description='Beschreibung nicht in den Agenten übernehmen')
        for status, channels in [('published', 'internal'), ('published', 'guest,public'),
                                 ('published', 'guest'), ('draft', 'internal')]
    ]
    db.add_all(rows)
    db.commit()

    async def no_provider(*args, **kwargs):
        pytest.fail('Die Seminarsuche darf keinen Modellanbieter ansprechen.')

    monkeypatch.setattr(ai_provider, 'complete', no_provider)
    yield label, rows, users, password

    ids = [r.id for r in rows]
    db.execute(delete(Seminar).where(Seminar.id.in_(ids)))
    db.flush()
    for user in users:
        db.delete(user)
    for key in ('module_ai', 'module_seminars'):
        set_setting(db, key, old[key])
    db.commit()
    main._module_cache['at'] = 0


def plan(client, prompt, with_csrf=True):
    data = {'prompt': prompt}
    if with_csrf:
        data['csrf'] = csrf_of(client.get('/').text)
    return client.post('/agent/plan', data=data)


def test_seminar_lookup_links_only_to_visible_published_catalog(db, catalog):
    title, rows, users, password = catalog
    c = login(users[0].email, password)
    before = [db.scalar(select(func.count()).select_from(model))
              for model in (AIMessage, SeminarEnrollment)]
    reply = plan(c, f'/takt Suche Seminar „{title}“')
    assert reply.status_code == 200
    assert reply.headers['cache-control'] == 'no-store'
    data = reply.json()
    assert data['plan_id'] == '' and data['proposals'] == [] and data['open_url'] == ''
    assert data['results'] == [
        dict(type='seminar', id=r.id, title=f'{title} (#{r.id})', url=f'/seminare/{r.id}')
        for r in rows[:2]
    ]
    assert [c.get(result['url']).status_code for result in data['results']] == [200, 200]
    assert [c.get(f'/seminare/{r.id}').status_code for r in rows[2:]] == [404, 404]
    assert before == [db.scalar(select(func.count()).select_from(model))
                      for model in (AIMessage, SeminarEnrollment)]


def test_seminar_lookup_requires_csrf_and_enabled_modules(catalog):
    title, _, users, password = catalog
    c = login(users[0].email, password)
    prompt = f'/takt Suche Seminar {title}'
    assert plan(c, prompt, with_csrf=False).status_code == 400
    no_chat = login(users[1].email, password)
    assert plan(no_chat, prompt).status_code == 403
    settings(module_seminars='0')
    assert plan(c, prompt).status_code == 403


def test_empty_query_prompts_and_wildcards_are_literals(catalog):
    _, _, users, password = catalog
    c = login(users[0].email, password)
    reply = plan(c, '/takt Suche Seminare').json()
    assert 'Seminartitel' in reply['message']
    assert reply['results'] == []
    reply = plan(c, '/takt Suche Seminar %_').json()
    assert 'Kein sichtbares Seminar' in reply['message']
    assert reply['results'] == []


@pytest.mark.parametrize('prompt', [
    'Erstelle ein Seminar Datenschutz',
    'Melde mich zum Seminar Datenschutz an',
    'Was ist ein Seminar?',
    'Suche meine Seminaranmeldungen',
])
def test_local_search_does_not_claim_other_intents(prompt):
    assert agent_seminars.search_term(prompt) is None
