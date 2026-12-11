"""Exact, non-inheriting case access from the existing organization role store."""
from dataclasses import dataclass
from datetime import date
from ipaddress import ip_address
import re
from urllib.parse import urlsplit

from sqlalchemy import select

from .db import Organization, User
from .org_models import OrgMembership, OrgRoleGrant
from .organization import EXACT_FUNDING_ROLES, active_path
from .orgs import BODY_KINDS

CAPTURE = "funding_capture"
REVIEW = "funding_review"
PROCEDURE_STATUSES = {
    "unclassified": "Noch nicht eingestuft",
    "preparing": "In Vorbereitung",
    "submitted": "Einreichung dokumentiert",
    "decided": "Entscheidung dokumentiert",
    "closed": "Abgeschlossen",
}


@dataclass(frozen=True)
class Scope:
    bodies: dict[int, Organization]
    units: dict[int, Organization]
    unit_body: dict[int, int]
    capture: frozenset[int]
    review: frozenset[int]

    @property
    def pairs(self) -> tuple[tuple[int, int], ...]:
        return tuple((body, unit) for unit, body in self.unit_body.items())


def granted(db, user):
    if user is None or not user.active or not user.password_set:
        return {}
    rows = db.execute(select(OrgRoleGrant.org_id, OrgRoleGrant.role).where(
        OrgRoleGrant.user_id == user.id,
        OrgRoleGrant.group_id.is_(None),
        OrgRoleGrant.include_children.is_(False),
        OrgRoleGrant.role.in_(EXACT_FUNDING_ROLES),
    ))
    result: dict[int, set[str]] = {}
    for body, role in rows:
        result.setdefault(body, set()).add(role)
    return result


def scope(db, user) -> Scope:
    grants = granted(db, user)
    if not grants:
        return Scope({}, {}, {}, frozenset(), frozenset())
    nodes = {o.id: o for o in db.scalars(select(Organization).order_by(Organization.name, Organization.id))}
    bodies = {}
    units = {}
    unit_body = {}
    for node in nodes.values():
        path = active_path(db, node.id, nodes)
        body = next((oid for oid in path if nodes[oid].kind in BODY_KINDS), None)
        if body not in grants:
            continue
        if body == node.id:
            bodies[body] = node
        units[node.id] = node
        unit_body[node.id] = body
    return Scope(bodies, units, unit_body,
                 frozenset(b for b in bodies if CAPTURE in grants[b]),
                 frozenset(b for b in bodies if REVIEW in grants[b] and CAPTURE not in grants[b]))


def assignment_people(db, project, ids=None):
    """Eligible named assignees are members of this unit with an exact capture mandate."""
    if ids is not None and not ids:
        return {}
    query = select(User.id, User.name).join(
        OrgMembership, OrgMembership.user_id == User.id
    ).join(OrgRoleGrant, OrgRoleGrant.user_id == User.id).where(
        User.active.is_(True), User.password_set.is_(True),
        OrgMembership.org_id == project.unit_id,
        OrgRoleGrant.org_id == project.applicant_id,
        OrgRoleGrant.role == CAPTURE,
        OrgRoleGrant.group_id.is_(None),
        OrgRoleGrant.include_children.is_(False),
    )
    if ids is not None:
        query = query.where(User.id.in_(ids))
    return dict(db.execute(query.order_by(User.name, User.id)).all())


def has_access(db, user) -> bool:
    grants = granted(db, user)
    if not grants:
        return False
    nodes = {o.id: o for o in db.scalars(select(Organization))}
    return any(oid in nodes and nodes[oid].kind in BODY_KINDS and active_path(db, oid, nodes)
               for oid in grants)

_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z", re.I | re.ASCII)


def program_source(url: str, checked: str, *, today: date) -> tuple[str | None, date | None]:
    """Validate a manually recorded external reference without contacting it."""
    if url:
        try:
            if len(url) > 1000 or any(c.isspace() or ord(c) < 33 or ord(c) == 127 for c in url) or "\\" in url:
                raise ValueError
            parts = urlsplit(url)
            host = (parts.hostname or "").encode("idna").decode("ascii")
            try:
                ip_address(host)
            except ValueError:
                pass
            else:
                raise ValueError
            labels = host.split(".")
            if (parts.scheme != "https" or parts.username is not None or parts.password is not None
                    or parts.port not in (None, 443) or len(host) > 253 or len(labels) < 2
                    or len(labels[-1]) < 2 or not labels[-1][0].isalpha()
                    or not all(_HOST_LABEL.fullmatch(label) for label in labels)):
                raise ValueError
        except (ValueError, UnicodeError):
            raise ValueError("Eine vollständige HTTPS-Adresse ohne Zugangsdaten eingeben.") from None
    if not checked:
        return url or None, None
    if not url:
        raise ValueError("Ein Prüfdatum benötigt einen Link zur Programmquelle.")
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", checked):
            raise ValueError
        day = date.fromisoformat(checked)
        if day > today:
            raise ValueError
    except ValueError:
        raise ValueError("Das Prüfdatum muss ein gültiges Datum sein und darf nicht in der Zukunft liegen.") from None
    return url, day
