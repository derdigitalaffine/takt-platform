"""Consistent Signage workplace assignments across admin, room board and profile."""
from sqlalchemy import and_, or_, select
from fastapi import HTTPException

from .db import Organization, User
from .org_models import OrgMembership
from .signage_models import (
    SignageOffice, SignageRoom, SignageFloor, SignageBuilding, SignagePublicDestination
)


def _active_assignments(*columns):
    return (select(*columns)
        .select_from(SignageOffice)
        .join(User, User.id == SignageOffice.user_id)
        .join(SignageRoom, SignageRoom.id == SignageOffice.room_id)
        .join(SignageFloor, SignageFloor.id == SignageRoom.floor_id)
        .join(SignageBuilding, SignageBuilding.id == SignageFloor.building_id)
        .where(User.active.is_(True), SignageBuilding.active.is_(True)))


def public_assignments(*columns):
    """Legacy explicit public-office consent, independent of display policy."""
    return _active_assignments(*columns).where(SignageOffice.public.is_(True))


def display_assignments(*columns, scope="consent", org_id=None):
    """Read names for signs only, never for a general person search.

    An opt-out overrides old approvals. Default-on public names require an
    independently released destination; a NULL preference never promotes old
    assignments that were not visible. Nonpublic device/link signs retain opt-in.
    """
    visible = (SignageOffice.display_visible.is_not(False), User.signage_names_visible.is_(True))
    eligible = _active_assignments(*columns).where(*visible)
    if scope == "internal":
        return eligible.where(or_(SignageOffice.display_visible.is_(True), SignageOffice.public.is_(True)))
    if scope == "public_screen":
        released = select(SignagePublicDestination.room_id)
        return eligible.where(or_(SignageOffice.public.is_(True), and_(
            SignageOffice.display_visible.is_(True), SignageBuilding.org_id == org_id,
            SignageRoom.id.in_(released))))
    return public_assignments(*columns).where(*visible)


def display_scope(db, screen, *, public, viewer=None, published_surface=False):
    """Select the least privileged projection unless this is an eligible sign."""
    from . import organization
    visibility = getattr(screen, "visibility", None)
    authenticated_preview = not public and viewer and viewer.active and viewer.can("signage_manage")
    if visibility == "public" and (published_surface or authenticated_preview):
        return "public_screen"
    if authenticated_preview and visibility == "private":
        if screen.org_id is None:
            return "internal" if viewer.is_admin else "consent"
        if organization.active_path(db, screen.org_id) and organization.allows(db, viewer, screen.org_id):
            return "internal"
    return "consent"


def active_room(db, room_id):
    row = db.execute(select(SignageRoom, SignageFloor, SignageBuilding)
        .join(SignageFloor, SignageRoom.floor_id == SignageFloor.id)
        .join(SignageBuilding, SignageFloor.building_id == SignageBuilding.id)
        .where(SignageRoom.id == room_id, SignageBuilding.active.is_(True))).first()
    if not row:
        raise HTTPException(422, "Raum oder Gebäude ist nicht verfügbar.")
    return row


def permitted_for_self(db, user, room_id):
    """Allow own office only in a fitting organizational branch, or unscoped sites."""
    room, floor, building = active_room(db, room_id)
    if user.is_admin or building.org_id is None:
        return room
    memberships = db.scalars(select(OrgMembership.org_id).where(
        OrgMembership.user_id == user.id)).all()
    if not memberships:
        raise HTTPException(403, "Dieser Standort gehört nicht zu deinen Organisationseinheiten.")
    nodes = {o.id: o.parent_id for o in db.scalars(select(Organization))}
    def path(org_id):
        out = set()
        while org_id and org_id not in out:
            out.add(org_id)
            org_id = nodes.get(org_id)
        return out
    building_path = path(building.org_id)
    if not any(building.org_id in path(oid) or oid in building_path for oid in memberships):
        raise HTTPException(403, "Dieser Standort gehört nicht zu deinen Organisationseinheiten.")
    return room



def available_room_choices(db, user):
    """Only rooms from buildings that are plausible for the user's organization."""
    all_rooms = db.execute(select(SignageRoom, SignageFloor, SignageBuilding)
        .join(SignageFloor, SignageRoom.floor_id == SignageFloor.id)
        .join(SignageBuilding, SignageFloor.building_id == SignageBuilding.id)
        .where(SignageBuilding.active.is_(True)).order_by(
            SignageBuilding.name, SignageFloor.level, SignageRoom.number)).all()
    if user.is_admin:
        return [(room.id, f"{building.name} / {floor.name} / {room.number} · {room.name or 'Raum'}")
                for room, floor, building in all_rooms]
    memberships = list(db.scalars(select(OrgMembership.org_id).where(
        OrgMembership.user_id == user.id)))
    parents = {o.id: o.parent_id for o in db.scalars(select(Organization))}
    def path(oid):
        result = set()
        while oid and oid not in result:
            result.add(oid)
            oid = parents.get(oid)
        return result
    own = set(memberships)
    own_paths = {oid: path(oid) for oid in own}
    return [
        (room.id, f"{building.name} / {floor.name} / {room.number} · {room.name or 'Raum'}")
        for room, floor, building in all_rooms
        if building.org_id is None or (
            any(building.org_id in own_paths[oid] or oid in path(building.org_id)
                for oid in own))
    ]


def assign(db, *, user_id, room_id, make_primary=False):
    person = db.get(User, user_id)
    if not person or not person.active:
        raise HTTPException(422, "Person nicht vorhanden oder nicht aktiv.")
    active_room(db, room_id)
    current = db.scalar(select(SignageOffice).where(
        SignageOffice.user_id == user_id, SignageOffice.room_id == room_id))
    if current is None:
        current = SignageOffice(user_id=user_id, room_id=room_id, public=False,
                                is_primary=False)
        db.add(current)
    other = db.scalars(select(SignageOffice).where(
        SignageOffice.user_id == user_id, SignageOffice.room_id != room_id)).all()
    if make_primary or not any(item.is_primary for item in other):
        current.is_primary = True
        for item in other:
            item.is_primary = False
    db.flush()
    return current


def remove(db, office):
    """Remove one location only; select a consistent new primary if needed."""
    uid, is_primary = office.user_id, office.is_primary
    db.delete(office)
    db.flush()
    if is_primary:
        next_one = db.scalar(select(SignageOffice).where(
            SignageOffice.user_id == uid).order_by(SignageOffice.id).limit(1))
        if next_one:
            next_one.is_primary = True
