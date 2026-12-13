"""Spatial law references must never turn an internal card or attachment public."""
import json
import secrets

import pytest
from sqlalchemy import select

from app import law_maps, laws, maps
from app.db import LawAttachment, LawText, LawVersion, UserMap
from conftest import client, csrf_of, login, settings
from test_circulations import actors


AREA={'type':'Polygon','coordinates':[[[7.76,49.49],[7.78,49.49],[7.78,49.5],[7.76,49.49]]]}


@pytest.fixture
def plan(db, actors):
    settings(module_laws='1',module_maps='1')
    actors[0].permissions+=',laws'
    law=LawText(title='Plan am Bach',slug='plan-'+secrets.token_hex(4),body_md='# Plan\n\n### § 1 Geltungsbereich\nText',published=True)
    db.add(law);db.flush()
    card=UserMap(title='Interne Fachkarte',owner_id=actors[0].id,state_json=json.dumps({'drawings':[{'type':'Feature','geometry':{'type':'Point','coordinates':[7.77,49.49]},'properties':{'name':'INTERNES OBJEKT'}}]}))
    attachment=LawAttachment(law_id=law.id,name='INTERNES PDF',file='private-test.pdf',internal=True)
    db.add_all([card,attachment]);db.commit()
    c=login(actors[0].email,'passwort-test-123')
    yield law,card,attachment,c,actors
    db.query(LawVersion).filter(LawVersion.law_id==law.id).delete()
    db.delete(attachment);db.delete(law);db.delete(card);db.commit()


def payload(law,card,attachment):
    return {'map_id':str(card.id),'attachment_id':str(attachment.id),'geometry':json.dumps(AREA)}


def test_save_view_and_public_isolation(db,plan):
    law,card,attachment,c,_=plan
    page=c.get(f'/laws/{law.id}/map');assert page.status_code==200
    data=payload(law,card,attachment);data['csrf']=csrf_of(page.text)
    assert c.post(f'/laws/{law.id}/map',data=data).status_code==303
    db.refresh(law)
    assert law_maps.state(law)['geometry']==AREA
    public=client().get(f'/karte/recht/{law.id}')
    assert public.status_code==200 and 'Plan am Bach' in public.text
    assert 'INTERNES OBJEKT' not in public.text and 'INTERNES PDF' not in public.text
    assert 'INTERNES OBJEKT' in c.get(f'/karte/recht/{law.id}').text
    assert f'/karte/recht/{law.id}' in client().get(f'/recht/{law.slug}').text
    card.public_token=secrets.token_urlsafe(16);db.commit()
    assert 'INTERNES OBJEKT' in client().get(f'/karte/recht/{law.id}').text
    card.public_token=None;db.commit()
    assert 'INTERNES OBJEKT' not in client().get(f'/karte/recht/{law.id}').text
    law.published=False;db.commit()
    assert client().get(f'/karte/recht/{law.id}').status_code==404
    assert c.get(f'/karte/recht/{law.id}').status_code==200


def test_versions_keep_boundary_and_access(db,plan):
    law,card,attachment,c,_=plan
    law.map_json=json.dumps({'geometry':AREA})
    laws.snapshot(db,law,public=True,valid_until='2026-10-01');db.flush()
    version=db.scalar(select(LawVersion).where(LawVersion.law_id==law.id))
    law.map_json='{}';db.commit()
    assert client().get(f'/karte/recht/{law.id}').status_code==404
    response=client().get(f'/karte/recht/{law.id}?version={version.id}')
    assert response.status_code==200 and f'/fassung/{version.id}' in response.text
    assert f'?version={version.id}' in client().get(f'/recht/{law.slug}/fassung/{version.id}').text
    version.internal=True;db.commit()
    assert client().get(f'/karte/recht/{law.id}?version={version.id}').status_code==404
    assert c.get(f'/karte/recht/{law.id}?version={version.id}').status_code==200



@pytest.mark.parametrize(('place', 'area'), [
    ('Fiktivstadt West', AREA),
    ('Fiktivstadt Ost', {'type': 'Polygon', 'coordinates': [
        [[13.38, 52.51], [13.4, 52.51], [13.4, 52.53], [13.38, 52.51]],
    ]}),
])
def test_plan_panel_keeps_exact_edition_and_legal_dates(db, plan, place, area):
    law, _, _, _, _ = plan
    law.title = f'Originalplan · {place}'
    law.valid_from = '2024-01-15'
    law.version_note = 'Ursprungsfassung'
    law.body_md = '# Originalplan\n\n### § 1 Textliche Festsetzungen\nNur im historischen Text.'
    law.map_json = json.dumps({'geometry': area})
    laws.snapshot(db, law, public=True, valid_until='2026-10-01')
    db.flush()
    version = db.scalar(select(LawVersion).where(LawVersion.law_id == law.id))
    law.valid_from = '2026-10-01'
    law.title = 'Neuer Titel'
    law.version_note = 'Geänderte Fassung'
    law.body_md = '# Neuer Plan\n\n### § 1 Textliche Festsetzungen\nNur im aktuellen Text.'
    db.commit()

    browser = client()
    edition_url = f'/recht/{law.slug}/fassung/{version.id}'
    map_url = f'/karte/recht/{law.id}?version={version.id}'
    at_date = browser.get(f'/recht/{law.slug}?am=2025-11-11', follow_redirects=False)
    assert at_date.headers['Location'] == edition_url
    assert map_url in browser.get(edition_url).text
    response = browser.get(map_url)
    assert response.status_code == 200 and response.headers['Cache-Control'] == 'private, no-store'
    assert f'href="{edition_url}">Rechtstext dieser Fassung lesen</a>' in response.text
    assert f'Originalplan · {place}' in response.text
    assert json.dumps(area['coordinates']) in response.text
    assert 'Frühere Fassung' in response.text and 'Ursprungsfassung' in response.text
    assert 'Geltungsbeginn: 15.01.2024' in response.text and 'Geltungsende ab 01.10.2026' in response.text
    assert 'Neuer Titel' not in response.text and 'Geänderte Fassung' not in response.text
    assert 'Nur im historischen Text.' in browser.get(edition_url).text
    assert 'Nur im aktuellen Text.' not in browser.get(edition_url).text

    version.title = ''
    db.commit()
    assert 'Archivfassung ohne überlieferten Titel' in browser.get(map_url).text
    assert 'Neuer Titel' not in browser.get(map_url).text
    assert f'href="/recht/{law.slug}">Rechtstext dieser Fassung lesen</a>' in browser.get(f'/karte/recht/{law.id}').text
    assert 'map-plan-law' not in browser.get('/karte').text


def test_map_stichtag_uses_dated_reader_without_changing_exact_edition_link(db, plan):
    law, _, _, _, _ = plan
    law.valid_from = '2024-01-15'
    law.body_md = 'Ursprüngliche Festsetzungen'
    law.map_json = json.dumps({'geometry': AREA})
    laws.snapshot(db, law, public=True, valid_until='2026-03-10')
    db.flush()
    version = db.scalar(select(LawVersion).where(LawVersion.law_id == law.id))
    law.valid_from = '2026-03-10'
    law.body_md = '### § 1 Textliche Festsetzungen\n\nGeänderte Festsetzungen'
    laws.store(db, law)
    db.commit()

    browser = client()
    reader_url = f'/recht/{law.slug}'
    historic_url = f'{reader_url}/fassung/{version.id}'
    map_url = f'/karte/recht/{law.id}'
    historic_map = f'{map_url}?version={version.id}'
    for plan_url, exact_reader in [(map_url, reader_url), (historic_map, historic_url)]:
        response = browser.get(plan_url)
        assert response.status_code == 200
        assert f'action="{reader_url}" method="get" aria-label="Fassung zum Stichtag suchen"' in response.text
        assert 'type="date" name="am" required' in response.text
        assert f'href="{exact_reader}">Rechtstext dieser Fassung lesen</a>' in response.text

    previous = browser.get(reader_url, params={'am': '2026-03-09'}, follow_redirects=False)
    assert previous.headers['Location'] == historic_url
    assert historic_map in browser.get(historic_url).text
    boundary = browser.get(reader_url, params={'am': '2026-03-10'}, follow_redirects=False)
    assert boundary.status_code == 200 and 'Geänderte Festsetzungen' in boundary.text
    assert historic_map not in boundary.text
    assert browser.get(reader_url, params={'am': '2024-01-14'}).status_code == 404
    version.valid_until = '2026-03-11'
    db.commit()
    assert browser.get(reader_url, params={'am': '2026-03-10'}).status_code == 409
    assert 'Fassung zum Stichtag suchen' not in browser.get('/karte').text


def test_no_bypass_through_foreign_map_or_attachment(db,plan):
    law,card,attachment,c,people=plan
    token=csrf_of(c.get(f'/laws/{law.id}/map').text)
    outsider=login(people[1].email,'passwort-test-123')
    assert outsider.get(f'/laws/{law.id}/map').status_code==403
    assert c.post(f'/laws/{law.id}/map',data=payload(law,card,attachment)).status_code==400
    card.owner_id=people[1].id;db.commit()
    response=c.post(f'/laws/{law.id}/map',data={**payload(law,card,attachment),'csrf':token})
    assert response.status_code==200 and 'nicht zugänglich' in response.text
    db.refresh(law);assert law.map_json=='{}'
    with pytest.raises(ValueError):law_maps.clean(db,law,people[0],{'geometry':'{"type":"Point","coordinates":[7,49]}'})
    with pytest.raises(ValueError):law_maps.clean(db,law,people[0],{'attachment_id':str(attachment.id)})


def test_internal_only_card_cannot_open_anonymous_map(db,plan):
    law,card,attachment,c,_=plan
    law.map_json=json.dumps({'map_id':card.id});db.commit()
    assert client().get(f'/karte/recht/{law.id}').status_code==404
    assert 'Auf Karte anzeigen' not in client().get(f'/recht/{law.slug}').text
    assert c.get(f'/karte/recht/{law.id}').status_code==200


def test_circle_radius_derived_from_geometry_and_text_preserved():
    # Opposite points 0.002 degrees apart: radius about 111 m, regardless of supplied metadata.
    geometry={'type':'Polygon','coordinates':[[[-.001,0],[0,.001],[.001,0],[0,-.001],[-.001,0]]]}
    clean=maps.clean_drawings([{'geometry':geometry,'properties':{'shape':'circle','radius_m':999999,'name':'Kreis'}}])[0]
    assert clean['properties']['shape']=='circle'
    assert 110<clean['properties']['radius_m']<112
    text=maps.clean_drawings([{'geometry':{'type':'Point','coordinates':[7,49]},'properties':{'shape':'text','name':'Plan A'}}])[0]
    assert text['properties']['shape']=='text' and text['properties']['name']=='Plan A'
