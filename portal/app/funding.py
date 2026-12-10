"""Exact, non-inheriting case access from the existing organization role store."""
from dataclasses import dataclass

from sqlalchemy import select

from .db import Organization
from .org_models import OrgRoleGrant
from .organization import EXACT_FUNDING_ROLES, active_path
from .orgs import BODY_KINDS

CAPTURE = "funding_capture"


@dataclass(frozen=True)
class Scope:
    bodies: dict[int, Organization]
    units: dict[int, Organization]
    unit_body: dict[int, int]
    capture: frozenset[int]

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
    result: dict[int, bool] = {}
    for body, role in rows:
        result[body] = result.get(body, False) or role == CAPTURE
    return result


def scope(db, user) -> Scope:
    grants = granted(db, user)
    if not grants:
        return Scope({}, {}, {}, frozenset())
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
    return Scope(bodies, units, unit_body, frozenset(b for b in bodies if grants[b]))


def has_access(db, user) -> bool:
    grants = granted(db, user)
    if not grants:
        return False
    nodes = {o.id: o for o in db.scalars(select(Organization))}
    return any(oid in nodes and nodes[oid].kind in BODY_KINDS and active_path(db, oid, nodes)
               for oid in grants)
