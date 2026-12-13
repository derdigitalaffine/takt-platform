"""Private, additive identities for exact sets of canonical resource units."""

from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256

from sqlalchemy import ForeignKey, ForeignKeyConstraint, Index, String, UniqueConstraint, event, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, Resource, ResourceUnit

MAX_BUNDLE_ROOMS = 50
_ROOM_SCOPE_INDEX = Index("uq_resource_unit_scope", ResourceUnit.resource_id, ResourceUnit.id, unique=True)


class ResourceRoomBundle(Base):
    __tablename__ = "resource_room_bundles"
    __table_args__ = (
        UniqueConstraint("resource_id", "id", name="uq_resource_room_bundle_scope"),
        UniqueConstraint("resource_id", "membership_digest", name="uq_resource_room_bundle_membership"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    resource_id: Mapped[int] = mapped_column(ForeignKey("resources.id", ondelete="CASCADE"))
    # Uniqueness guard, not a second representation of the room membership.
    membership_digest: Mapped[str] = mapped_column(String(64))


class ResourceRoomBundleMember(Base):
    __tablename__ = "resource_room_bundle_members"
    __table_args__ = (
        ForeignKeyConstraint(("resource_id", "bundle_id"),
                             ("resource_room_bundles.resource_id", "resource_room_bundles.id"),
                             ondelete="CASCADE", name="fk_room_bundle_member_bundle_scope"),
        ForeignKeyConstraint(("resource_id", "room_unit_id"), ("resource_units.resource_id", "resource_units.id"),
                             deferrable=True, initially="DEFERRED", name="fk_room_bundle_member_room_scope"),
    )

    bundle_id: Mapped[int] = mapped_column(primary_key=True)
    room_unit_id: Mapped[int] = mapped_column(primary_key=True)
    resource_id: Mapped[int]


@event.listens_for(ResourceRoomBundleMember.__table__, "before_create")
def _ensure_existing_room_scope(table, connection, **kwargs):
    # create_all does not add indexes to legacy existing tables. The member
    # table needs this exact unique target for the compound foreign key.
    _ROOM_SCOPE_INDEX.create(connection, checkfirst=True)


@dataclass(frozen=True)
class RoomBundle:
    id: int
    room_unit_ids: tuple[int, ...]


def _canonical_ids(room_unit_ids: Sequence[int]) -> tuple[int, ...]:
    if not 2 <= len(room_unit_ids) <= MAX_BUNDLE_ROOMS:
        raise ValueError("Ein Bündel braucht 2 bis 50 verschiedene Teilräume.")
    if any(type(room) is not int or not 1 <= room < 2**63 for room in room_unit_ids):
        raise ValueError("Ungültige Teilraumkennung.")
    if len(set(room_unit_ids)) != len(room_unit_ids):
        raise ValueError("Jeder Teilraum darf nur einmal im Bündel vorkommen.")
    return tuple(sorted(room_unit_ids))


def _digest(ids: tuple[int, ...]) -> str:
    return sha256(",".join(map(str, ids)).encode("ascii")).hexdigest()


def _validated_bundle(db: Session, row: ResourceRoomBundle) -> RoomBundle:
    ids = tuple(db.scalars(select(ResourceRoomBundleMember.room_unit_id).where(
        ResourceRoomBundleMember.bundle_id == row.id,
        ResourceRoomBundleMember.resource_id == row.resource_id,
    ).order_by(ResourceRoomBundleMember.room_unit_id)))
    if _digest(_canonical_ids(ids)) != row.membership_digest:
        raise ValueError("Raumbündel stimmt nicht mit seiner gespeicherten Zusammenstellung überein.")
    return RoomBundle(row.id, ids)


def list_valid_bundles(db: Session, resource_id: int, bundle_ids) -> tuple[RoomBundle, ...]:
    """Resolve canonical bundle memberships in one batched query."""
    rows = db.execute(select(ResourceRoomBundle.id, ResourceRoomBundle.membership_digest,
                             ResourceRoomBundleMember.room_unit_id)
        .join(ResourceRoomBundleMember,
              (ResourceRoomBundleMember.bundle_id == ResourceRoomBundle.id) &
              (ResourceRoomBundleMember.resource_id == ResourceRoomBundle.resource_id))
        .where(ResourceRoomBundle.resource_id == resource_id, ResourceRoomBundle.id.in_(bundle_ids))
        .order_by(ResourceRoomBundle.id, ResourceRoomBundleMember.room_unit_id))
    grouped = {}
    for bundle_id, digest, room in rows:
        grouped.setdefault((bundle_id, digest), []).append(room)
    bundles = []
    for (bundle_id, digest), rooms in grouped.items():
        try:
            ids = _canonical_ids(rooms)
        except ValueError:
            continue
        if _digest(ids) == digest:
            bundles.append(RoomBundle(bundle_id, ids))
    return tuple(bundles)


def load_bundle(db: Session, resource_id: int, bundle_id: int) -> RoomBundle | None:
    """Resolve an exact set only in a resource already authorized by the caller."""
    row = db.scalar(select(ResourceRoomBundle).where(
        ResourceRoomBundle.resource_id == resource_id, ResourceRoomBundle.id == bundle_id
    ))
    return _validated_bundle(db, row) if row is not None else None


def create_bundle(db: Session, resource_id: int, room_unit_ids: Sequence[int]) -> RoomBundle:
    """Create or reuse an atomic set; caller authorizes the resource and commits."""
    ids = _canonical_ids(room_unit_ids)
    digest = _digest(ids)
    # First acquire the write lock. In SQLite this serializes writers; on row-
    # locking engines only this resource is touched. No visible resource change.
    locked = db.execute(update(Resource).where(Resource.id == resource_id).values(id=Resource.id)
                        .execution_options(synchronize_session=False))
    if locked.rowcount != 1:
        raise ValueError("Ressource nicht gefunden.")
    actual = tuple(db.scalars(select(ResourceUnit.id).where(
        ResourceUnit.resource_id == resource_id, ResourceUnit.id.in_(ids)
    ).order_by(ResourceUnit.id)))
    if actual != ids:
        raise ValueError("Alle Teilräume müssen zu derselben Ressource gehören.")
    row = db.scalar(select(ResourceRoomBundle).where(
        ResourceRoomBundle.resource_id == resource_id, ResourceRoomBundle.membership_digest == digest
    ))
    if row is not None:
        bundle = _validated_bundle(db, row)
        if bundle.room_unit_ids != ids:
            raise ValueError("Gespeicherte Bündelzusammenstellung ist nicht eindeutig.")
        return bundle
    with db.begin_nested():
        row = ResourceRoomBundle(resource_id=resource_id, membership_digest=digest)
        db.add(row)
        db.flush()
        db.add_all(ResourceRoomBundleMember(bundle_id=row.id, resource_id=resource_id, room_unit_id=room_id)
                   for room_id in ids)
        db.flush()
    return RoomBundle(row.id, ids)
