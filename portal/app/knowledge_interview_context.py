"""Minimal optional interview context from existing profile and role sources."""

from sqlalchemy import select

from . import organization, profiles
from .db import Organization
from .org_models import OrgMembership


def role_context(db, user, space):
    """Return labels, never identity data, permission slugs or other people's roles."""
    context = {}
    position = " ".join(profiles.read(user).get("job_title", "").split())[:160]
    if position:
        context["stellenbezeichnung"] = position

    primary = db.scalar(select(Organization).join(OrgMembership, OrgMembership.org_id == Organization.id).where(
        OrgMembership.user_id == user.id, OrgMembership.is_primary.is_(True),
        Organization.active.is_(True),
    ))
    if primary is not None and organization.active_path(db, primary.id):
        context["hauptzuordnung"] = primary.name
    target = space.org_id or (primary.id if primary else None)
    if not target:
        return context

    nodes = {node.id: node for node in db.scalars(select(Organization))}
    path = organization.active_path(db, target, nodes)
    if not path:
        return context
    context["bereich_des_interviews"] = nodes[target].name
    # Effective, explicitly assigned role labels only. Global administrator
    # status or unrelated permissions are not a professional responsibility.
    labels = {
        organization.ROLES[grant.role][0] for grant in organization.grants(db, user)
        if grant.role in organization.ROLES
        and (grant.org_id == target or (grant.include_children and grant.org_id in path))
    }
    if labels:
        context["bereichsrollen"] = sorted(labels)
    return context
