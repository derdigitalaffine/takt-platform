"""Isolated specialist data; never part of general portal search or AI indexing."""
from sqlalchemy import DateTime, Integer, LargeBinary, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from .db import Base, utcnow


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
    at: Mapped[object] = mapped_column(DateTime, default=utcnow)
    actor_id: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(32))
    target: Mapped[str] = mapped_column(String(150))
