"""Duty-profile editing, role delegation and privacy through real portal routes."""
import json
import re

from sqlalchemy import select

from app import profiles
from app.db import Organization, User
from app.org_models import OrgAudit, OrgMembership
from app.organization import STAFF_PROFILE_ROLE
from conftest import client as anonymous, csrf_of, login
from test_native_tasks import task_people
from test_organization import ADMIN, client, grant, post, units


def url(person):
    return f'/admin/staff-profile/{person.id}'


def form(page, **fields):
    return {'csrf': csrf_of(page.text),
            'revision': re.search('name="revision" value="([^"]+)"', page.text)[1],
            **fields}


def member(db, person, organization, primary=True):
    db.add(OrgMembership(user_id=person.id, org_id=organization.id, is_primary=primary))
    db.commit()


def test_admin_allowed_fields_private_preserved_and_atomic(db, task_people, units):
    target = task_people[0]
    target.profile_data_enc = profiles.store({
        'work_phone': '555 0100', 'job_title': 'Vorher',
        'birthdate': '1984-05-06', 'home_street': 'Privatstraße',
        'birthday_visibility': 'age', 'prefill_enabled': True, 'room': 'Nur Selbstauskunft',
    })
    db.commit()
    admin = login(*ADMIN)
    index = admin.get('/admin/users', params={'q': target.email})
    assert f'href="{url(target)}"' in index.text
    page = admin.get(url(target))
    assert page.status_code == 200 and 'no-store' in page.headers['cache-control']
    assert '555 0100' in page.text and 'Vorher' in page.text
    assert 'Privatstraße' not in page.text and '1984-05-06' not in page.text
    assert 'Nur Selbstauskunft' not in page.text and 'name="room"' not in page.text
    assert admin.post(url(target), data=form(page, work_phone='123', work_country='DEU')).status_code == 422
    db.refresh(target)
    assert profiles.read(target)['work_phone'] == '555 0100'
    assert admin.post(url(target), data=form(page, work_phone='555 0200', job_title='Neu',
        work_country='de', birthday_visibility='hidden', prefill_enabled='0',
        home_street='Manipulation', birthdate='1990-01-02', room='100',
        is_admin='1', email='new@example.test')).status_code == 303
    db.refresh(target)
    data = profiles.read(target)
    assert (data['work_phone'], data['job_title'], data['work_country']) == ('555 0200', 'Neu', 'DE')
    assert (data['home_street'], data['birthdate'], data['room']) == (
        'Privatstraße', '1984-05-06', 'Nur Selbstauskunft')
    assert data['birthday_visibility'] == 'age' and data['prefill_enabled']
    assert not target.is_admin and target.email != 'new@example.test'
    audit = db.scalar(select(OrgAudit).where(OrgAudit.action == 'staff_profile_edit', OrgAudit.org_id.is_(None))
                      .order_by(OrgAudit.id.desc()))
    assert json.loads(audit.detail) == {
        'user': target.id, 'fields': ['job_title', 'work_country', 'work_phone']}
    assert admin.post(url(target), data=form(page, work_phone='stale')).status_code == 409
    updated = admin.get(url(target))
    assert admin.post(url(target), data=form(updated, work_phone='')).status_code == 303
    db.refresh(target)
    assert 'work_phone' not in profiles.read(target)
    assert profiles.read(target)['birthdate'] == '1984-05-06'


def test_scoped_profile_uses_primary_not_secondary_and_revocation(db, task_people, units):
    target, manager, collaborator = task_people[:3]
    _, department, team, other = units
    member(db, target, team)
    member(db, collaborator, other)
    member(db, collaborator, team, primary=False)
    admin = login(*ADMIN)
    assert 'Dienstliche Profile bearbeiten' in admin.get(f'/admin/organization?unit={department.id}').text
    response = post(admin, db, 'role', org_id=department.id,
                    target=f'user:{manager.id}', role=STAFF_PROFILE_ROLE)
    assert response.status_code == 303
    c = client(manager)
    assert c.get(url(target)).status_code == 403  # no subtree selected
    assert post(admin, db, 'role', org_id=department.id, target=f'user:{manager.id}',
                role=STAFF_PROFILE_ROLE, include_children='1').status_code == 303
    db.add(OrgAudit(actor_id=target.id, org_id=team.id, action='membership_remove',
                    detail='synthetischer vorheriger Vorgang'))
    db.commit()
    admin_org = admin.get(f'/admin/organization?unit={team.id}')
    assert 'Letzte Änderungen dieser Einheit' in admin_org.text
    assert 'Zuordnung entfernt' in admin_org.text
    org_page = c.get(f'/admin/organization?unit={team.id}')
    assert 'Letzte Änderungen dieser Einheit' not in org_page.text
    assert 'Zuordnung entfernt' not in org_page.text
    assert f'href="{url(target)}"' in org_page.text
    assert f'href="{url(collaborator)}"' not in org_page.text
    picker_meta = re.search(r'<script[^>]*id="takt-person-picker-meta"[^>]*>([^<]+)', org_page.text)
    assert picker_meta is None or json.loads(picker_meta[1])['people'] == {}

    assert c.get('/admin/users').status_code == 403
    page = c.get(url(target))
    assert page.status_code == 200
    assert c.get(url(collaborator)).status_code == 403
    assert c.get(url(manager)).status_code == 403
    assert anonymous().get(url(target)).status_code in (303, 401, 403)
    assert c.post(url(target), data={'work_phone': '555 0200'}).status_code in (400, 403)
    assert c.post(url(target), data=form(page, work_phone='555 0200')).status_code == 303
    audit = db.scalar(select(OrgAudit).where(OrgAudit.action == 'staff_profile_edit',
                                             OrgAudit.org_id == team.id))
    assert audit.actor_id == manager.id
    from app.organization import grants
    staff_grant = next(g for g in grants(db, manager) if g.role == STAFF_PROFILE_ROLE)
    revised = c.get(url(target))
    assert post(admin, db, 'role_remove', org_id=department.id,
                grant=staff_grant.id).status_code == 303
    assert c.get(url(target)).status_code == 403
    assert c.post(url(target), data=form(revised, work_phone='denied')).status_code == 403
    db.refresh(target)
    assert profiles.read(target)['work_phone'] == '555 0200'


def test_delegate_cannot_grant_or_edit_privileged_peer_or_other_body(db, task_people, units):
    target, manager, peer = task_people[:3]
    root, department, team, _ = units
    member(db, target, team)
    member(db, peer, team)
    grant(db, root, manager, STAFF_PROFILE_ROLE)
    grant(db, team, peer, 'lead')
    c = client(manager)
    assert c.get(url(peer)).status_code == 403
    assert c.get(url(target)).status_code == 200
    target.permissions = 'org_roles'
    db.commit()
    assert c.get(url(target)).status_code == 403
    assert post(client(target), db, 'role', org_id=team.id,
                target=f'user:{target.id}', role=STAFF_PROFILE_ROLE).status_code == 403
    target.permissions = ''
    subordinate_body = Organization(name='Fiktive Gemeinde B', kind='og', parent_id=department.id)
    db.add(subordinate_body)
    db.flush()
    db.scalar(select(OrgMembership).where(OrgMembership.user_id == target.id)).org_id = subordinate_body.id
    db.commit()
    assert c.get(url(target)).status_code == 403
    assert c.get(f'/admin/organization?unit={subordinate_body.id}').status_code == 403
