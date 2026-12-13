"""Private funding identities; organizations and users remain canonical records."""
from datetime import date, datetime
from uuid import uuid4

from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, ForeignKeyConstraint, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, utcnow


def new_id() -> str:
    return uuid4().hex


class FundingProject(Base):
    __tablename__ = "funding_projects"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    title: Mapped[str] = mapped_column(String(200))
    applicant_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="RESTRICT"), index=True)
    unit_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="RESTRICT"), index=True)
    lead_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    deputy_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    version: Mapped[int] = mapped_column(Integer, default=1)
    __mapper_args__ = {"version_id_col": version}


class FundingProcedure(Base):
    __tablename__ = "funding_procedures"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(ForeignKey("funding_projects.id", ondelete="RESTRICT"), index=True)
    program: Mapped[str] = mapped_column(String(200))
    authority: Mapped[str] = mapped_column(String(200))
    file_number: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(24), default="unclassified", server_default="unclassified")
    program_source_url: Mapped[str | None] = mapped_column(String(1000))
    program_source_checked: Mapped[date | None] = mapped_column(Date)


class FundingEvidenceDraft(Base):
    """Reference to one exact ordinary DMS file, never a copy or a deadline."""
    __tablename__ = "funding_evidence_drafts"
    __table_args__ = (
        UniqueConstraint("procedure_id", "record_id", "file_id", "source_digest", "source_key",
                         "kind", "citation", name="uq_funding_draft_source"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    procedure_id: Mapped[str] = mapped_column(ForeignKey("funding_procedures.id", ondelete="CASCADE"), index=True)
    record_id: Mapped[int] = mapped_column(Integer)
    file_id: Mapped[int] = mapped_column(Integer)
    source_digest: Mapped[str] = mapped_column(String(64))
    source_key: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(24))
    citation: Mapped[str] = mapped_column(String(160), default="")
    issued_on: Mapped[date | None] = mapped_column(Date)
    received_on: Mapped[date | None] = mapped_column(Date)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class FundingDeadlineDraft(Base):
    """Manually transcribed date and citation; not a confirmed deadline."""
    __tablename__ = "funding_deadline_drafts"
    __table_args__ = (
        UniqueConstraint("evidence_id", "due_on", "citation", name="uq_funding_deadline_draft"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    evidence_id: Mapped[str] = mapped_column(
        ForeignKey("funding_evidence_drafts.id", ondelete="CASCADE"), index=True
    )
    due_on: Mapped[date] = mapped_column(Date)
    citation: Mapped[str] = mapped_column(String(160))
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class FundingDeadlineReview(Base):
    """Independent confirmation of a transcription, not an effective deadline."""
    __tablename__ = "funding_deadline_reviews"

    deadline_id: Mapped[str] = mapped_column(
        ForeignKey("funding_deadline_drafts.id", ondelete="CASCADE"), primary_key=True
    )
    reviewed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class FundingDeadlineConfirmation(Base):
    """Explicit adoption of a cited date, separate from checking its transcription."""
    __tablename__ = "funding_deadline_confirmations"

    deadline_id: Mapped[str] = mapped_column(
        ForeignKey("funding_deadline_reviews.deadline_id", ondelete="RESTRICT"), primary_key=True
    )
    confirmed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    confirmed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class FundingDeadlineConfirmationWithdrawal(Base):
    """Keep the original confirmation; record an explicit terminal withdrawal."""
    __tablename__ = "funding_deadline_confirmation_withdrawals"

    deadline_id: Mapped[str] = mapped_column(
        ForeignKey("funding_deadline_confirmations.deadline_id", ondelete="RESTRICT"), primary_key=True
    )
    withdrawn_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    withdrawn_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    reason: Mapped[str] = mapped_column(String(24))


class FundingDeadlineCorrection(Base):
    """Append-only link to a new transcription of the very same evidence."""
    __tablename__ = "funding_deadline_corrections"
    __table_args__ = (CheckConstraint("previous_id <> successor_id", name="ck_funding_correction_distinct"),)

    previous_id: Mapped[str] = mapped_column(
        ForeignKey("funding_deadline_reviews.deadline_id", ondelete="RESTRICT"), primary_key=True
    )
    successor_id: Mapped[str] = mapped_column(
        ForeignKey("funding_deadline_drafts.id", ondelete="RESTRICT"), unique=True
    )


class FundingDeadlineComparison(Base):
    """Append-only confirmation of an ordered comparison, never a deadline change."""
    __tablename__ = "funding_deadline_comparisons"

    before_id: Mapped[str] = mapped_column(ForeignKey("funding_deadline_reviews.deadline_id", ondelete="RESTRICT"),
                                        primary_key=True)
    after_id: Mapped[str] = mapped_column(ForeignKey("funding_deadline_reviews.deadline_id", ondelete="RESTRICT"),
                                       primary_key=True)
    confirmed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    confirmed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class FundingDeadlineComparisonWithdrawal(Base):
    """One follow-up event for an exact comparison; the confirmation stays immutable."""
    __tablename__ = "funding_deadline_comparison_withdrawals"
    __table_args__ = (
        ForeignKeyConstraint(
            ("before_id", "after_id"),
            ("funding_deadline_comparisons.before_id", "funding_deadline_comparisons.after_id"),
            ondelete="RESTRICT",
        ),
    )
    before_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    after_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    withdrawn_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    withdrawn_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    reason: Mapped[str] = mapped_column(String(24))


class FundingEvent(Base):
    __tablename__ = "funding_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("funding_projects.id", ondelete="RESTRICT"), index=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    action: Mapped[str] = mapped_column(String(32))
    previous_unit_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id", ondelete="SET NULL"))
    next_unit_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id", ondelete="SET NULL"))
    procedure_id: Mapped[str | None] = mapped_column(ForeignKey("funding_procedures.id", ondelete="SET NULL"))
    previous_assignee_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    next_assignee_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_version: Mapped[int | None] = mapped_column(Integer)
    previous_status: Mapped[str | None] = mapped_column(String(24))
    next_status: Mapped[str | None] = mapped_column(String(24))
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class FundingObligation(Base):
    """First explicit assessment of an obligation; no effective date or task."""
    __tablename__ = "funding_obligations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    deadline_id: Mapped[str] = mapped_column(
        ForeignKey("funding_deadline_confirmations.deadline_id", ondelete="RESTRICT"), index=True
    )
    kind: Mapped[str] = mapped_column(String(24))
    title: Mapped[str] = mapped_column(String(160))
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class FundingObligationSourceRevision(Base):
    """Explicit append-only source decision. Neither dates nor tasks are adopted."""
    __tablename__ = "funding_obligation_source_revisions"
    __table_args__ = (
        ForeignKeyConstraint(
            ("before_id", "after_id"),
            ("funding_deadline_comparisons.before_id", "funding_deadline_comparisons.after_id"),
            ondelete="RESTRICT",
        ),
        UniqueConstraint("obligation_id", "after_id", name="uq_funding_obligation_revision_source"),
        CheckConstraint("number >= 1 AND before_id <> after_id", name="ck_funding_obligation_revision"),
    )
    obligation_id: Mapped[str] = mapped_column(ForeignKey("funding_obligations.id", ondelete="RESTRICT"),
                                                primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    before_id: Mapped[str] = mapped_column(String(32))
    after_id: Mapped[str] = mapped_column(String(32))
    confirmed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    confirmed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class FundingObligationSourceWithdrawal(Base):
    """Append-only retraction of one recorded allocation, not of its shared comparison."""
    __tablename__ = "funding_obligation_source_withdrawals"
    __table_args__ = (
        ForeignKeyConstraint(
            ("obligation_id", "number"),
            ("funding_obligation_source_revisions.obligation_id", "funding_obligation_source_revisions.number"),
            ondelete="RESTRICT",
        ),
        CheckConstraint("reason IN ('wrong_evidence', 'needs_review')", name="ck_funding_obligation_withdrawal"),
    )
    obligation_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    reason: Mapped[str] = mapped_column(String(24))
    withdrawn_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    withdrawn_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
