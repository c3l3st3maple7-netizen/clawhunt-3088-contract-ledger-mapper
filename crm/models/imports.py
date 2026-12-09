"""Import batches, per-row outcomes and the member-roster prerequisite."""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from crm.core import Base
from crm.models.base import TenantMixin

SOURCE_TYPES = ("member_roster", "contract_ledger")
BATCH_STATUSES = ("validating", "committed", "failed")
ROW_ACTIONS = ("create", "update", "reject")


class ImportBatch(Base, TenantMixin):
    """One upload of one source file.

    A member roster batch with status 'committed' is the prerequisite that unlocks
    contract ledger uploads; a contract ledger upload records its own batch here.
    """

    __tablename__ = "crm_import_batch"

    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="validating")
    file_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    file_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    header_map: Mapped[dict[str, str] | None] = mapped_column(JSONB, nullable=True)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rejected_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    warning_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_crm_import_batch_org_source_status", "org_id", "source_type", "status"),
        CheckConstraint(
            "source_type IN ('member_roster', 'contract_ledger')", name="ck_crm_import_batch_source_type"
        ),
        CheckConstraint(
            "status IN ('validating', 'committed', 'failed')", name="ck_crm_import_batch_status"
        ),
    )


class ImportRow(Base, TenantMixin):
    """What the importer decided about one spreadsheet line, kept for the operator."""

    __tablename__ = "crm_import_row"

    batch_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_import_batch.id", ondelete="CASCADE"), nullable=False
    )
    row_no: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    contract_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    contract_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_contract.id", ondelete="SET NULL"), nullable=True
    )
    issues: Mapped[list[dict[str, str]] | None] = mapped_column(JSONB, nullable=True)
    raw: Mapped[dict[str, str] | None] = mapped_column(JSONB, nullable=True)

    __table_args__ = (
        Index("uq_crm_import_row_batch_row_no", "batch_id", "row_no", unique=True),
        Index("ix_crm_import_row_contract", "contract_id"),
        CheckConstraint("action IN ('create', 'update', 'reject')", name="ck_crm_import_row_action"),
        CheckConstraint("row_no > 0", name="ck_crm_import_row_no"),
    )


class MemberRosterEntry(Base, TenantMixin):
    """Rows of a committed member roster (produced by the roster ticket).

    Only used to read: the contract importer checks that the organisation has a
    committed roster batch before it accepts a contract ledger.
    """

    __tablename__ = "crm_member_roster_entry"

    batch_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_import_batch.id", ondelete="CASCADE"), nullable=False
    )
    company_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    credit_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    match_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    member_level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    joined_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    annual_fee_fen: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    __table_args__ = (Index("ix_crm_member_roster_entry_batch", "batch_id"),)


__all__ = ["BATCH_STATUSES", "ImportBatch", "ImportRow", "MemberRosterEntry", "ROW_ACTIONS", "SOURCE_TYPES"]
