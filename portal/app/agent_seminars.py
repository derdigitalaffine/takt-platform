"""Read-only seminar catalog lookup for explicit, title-based portal commands."""
import re
from itertools import islice

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import load_only

from . import agent, seminars
from .db import Seminar

_LOOKUP = re.compile(
    r'(?:bitte\s+)?(?:suche?|finde?|zeig(?:e)?(?:\s+mir)?)\s+'
    r'(?:(?:das|ein|die)\s+)?seminar(?:e)?(?:[ \t:]+(.*))?',
    re.I,
)
_LIMIT = 20


def search_term(prompt):
    match = _LOOKUP.fullmatch(prompt)
    if not match:
        return None
    return (match.group(1) or '').strip(' \t"„“”«»')


def find(db, user, query):
    from .main import enabled_modules

    if 'seminars' not in enabled_modules():
        raise HTTPException(403, 'Das Seminarmodul ist nicht freigeschaltet.')
    results = []
    if not query or len(query) > 100:
        message = 'Gib bis zu 100 Zeichen aus dem Seminartitel an, z. B. /takt Suche Seminar Datenschutz.'
    else:
        stmt = (
            select(Seminar)
            .options(load_only(Seminar.id, Seminar.title, Seminar.status, Seminar.channels))
            .where(Seminar.status == 'published', Seminar.title.ilike(agent._like(query), escape='\\'))
            .order_by(Seminar.title, Seminar.id)
            .execution_options(yield_per=40)
        )
        rows = (row for row in db.scalars(stmt) if seminars.catalog_access(user, row))
        results = [
            dict(type='seminar', id=row.id, title=f'{row.title} (#{row.id})', url=f'/seminare/{row.id}')
            for row in islice(rows, _LIMIT + 1)
        ]
        if len(results) > _LIMIT:
            message = 'Hier sind die ersten 20 Treffer. Mit mehr Text aus dem Titel kannst du die Suche eingrenzen.'
        elif results:
            message = 'Öffne das gewünschte Seminar, um Termine und Anmeldung zu prüfen.'
        else:
            message = 'Kein sichtbares Seminar passt zu diesem Titel. Versuch es mit einem kürzeren Titelteil.'
    return dict(mode='operate', message=message, open_url='', results=results[:_LIMIT],
                proposals=[], steps=[], sources=[], plan_id='')
