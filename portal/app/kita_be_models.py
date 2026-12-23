"""Isolated specialist data; never part of general portal search or AI indexing."""
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Integer, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from .db import Base, utcnow
from datetime import datetime


class KitaRecord(Base):
    __tablename__ = "kita_be_records"
    collection: Mapped[str] = mapped_column(String(24), primary_key=True)
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    payload: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    __mapper_args__ = {"version_id_col": version}


class KitaDocument(Base):
    __tablename__ = "kita_be_documents"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[str] = mapped_column(String(32))
    content: Mapped[bytes] = mapped_column(LargeBinary)


class KitaAudit(Base):
    __tablename__ = "kita_be_audit"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    actor_id: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(32))
    target: Mapped[str] = mapped_column(String(150))


class KitaTaskLink(Base):
    """Native task linkage; the status, owner and due date live only in Task."""
    __tablename__ = "kita_be_task_links"
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    collection: Mapped[str] = mapped_column(String(24))
    item_key: Mapped[str] = mapped_column(String(100))
    lead_kind: Mapped[str] = mapped_column(String(16))
    reminder_id: Mapped[int | None] = mapped_column(ForeignKey("task_reminders.id", ondelete="SET NULL"), nullable=True)


class KitaDmsLink(Base):
    """Stable asset ID mapped to the canonical DMS file. No duplicate file body."""
    __tablename__ = "kita_be_dms_links"
    asset_id: Mapped[str] = mapped_column(ForeignKey("kita_be_documents.id", ondelete="RESTRICT"), primary_key=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("dms_files.id", ondelete="RESTRICT"), unique=True)
    kita_id: Mapped[str] = mapped_column(String(100), default="")
    collection: Mapped[str] = mapped_column(String(24), default="")
    item_key: Mapped[str] = mapped_column(String(100), default="")


class KitaOrgLink(Base):
    """Stable specialist identity; organization supplies the current master data."""
    __tablename__ = "kita_be_org_links"
    kita_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    collection: Mapped[str] = mapped_column(String(24), default="kitas")
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="RESTRICT"), unique=True, nullable=False)
    __table_args__ = (
        ForeignKeyConstraint(["collection", "kita_key"], ["kita_be_records.collection", "kita_be_records.key"], ondelete="RESTRICT"),
        CheckConstraint("collection = 'kitas'"),
    )


class KitaModuleBinding(Base):
    """Foreign-key backed configuration, never a dangling/recycled group or folder ID."""
    __tablename__ = "kita_be_module_binding"
    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("groups.id", ondelete="SET NULL"), nullable=True)
    area_id: Mapped[int | None] = mapped_column(ForeignKey("dms_areas.id", ondelete="SET NULL"), nullable=True)
    ref_no: Mapped[str] = mapped_column(String(60), default="")


class KitaMailAttempt(Base):
    """One explicit send per form token; no duplicate delivery on double-click/reload."""
    __tablename__ = "kita_be_mail_attempts"
    token: Mapped[str] = mapped_column(String(32),primary_key=True)
    actor_id: Mapped[int] = mapped_column(Integer,index=True)
    collection: Mapped[str] = mapped_column(String(24))
    item_key: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(16),default="sending")
    at: Mapped[datetime] = mapped_column(DateTime,default=utcnow,index=True)


class KitaJournal(Base):
    """Append-only Fachchronik; separate from old technical audit schema."""
    __tablename__ = "kita_be_journal"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime,default=utcnow,index=True)
    actor_id: Mapped[int | None] = mapped_column(Integer,nullable=True)
    actor_name: Mapped[str] = mapped_column(String(255),default="")
    kita_id: Mapped[str] = mapped_column(String(100),default="",index=True)
    collection: Mapped[str] = mapped_column(String(24),default="")
    item_key: Mapped[str] = mapped_column(String(100),default="")
    action: Mapped[str] = mapped_column(String(40),index=True)
    detail: Mapped[str] = mapped_column(Text,default="")


class KitaUploadRequest(Base):
    __tablename__ = "kita_be_upload_requests"
    id: Mapped[str] = mapped_column(String(32),primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64),unique=True,index=True)
    kita_id: Mapped[str] = mapped_column(String(100),index=True)
    collection: Mapped[str] = mapped_column(String(24))
    item_key: Mapped[str] = mapped_column(String(100))
    recipient: Mapped[str] = mapped_column(Text)
    created_by: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime,default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime,nullable=True)


class KitaIncoming(Base):
    __tablename__ = "kita_be_incoming"
    id: Mapped[str] = mapped_column(String(32),primary_key=True)
    request_id: Mapped[str] = mapped_column(ForeignKey("kita_be_upload_requests.id",ondelete="RESTRICT"),index=True)
    name: Mapped[str] = mapped_column(String(255))
    media_type: Mapped[str] = mapped_column(String(100))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    content: Mapped[bytes] = mapped_column(LargeBinary)
    at: Mapped[datetime] = mapped_column(DateTime,default=utcnow)
    status: Mapped[str] = mapped_column(String(16),default="pending",index=True)
    reviewed_by: Mapped[int | None] = mapped_column(Integer,nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime,nullable=True)
    reason: Mapped[str] = mapped_column(Text,default="")
    asset_id: Mapped[str] = mapped_column(String(64),default="")
