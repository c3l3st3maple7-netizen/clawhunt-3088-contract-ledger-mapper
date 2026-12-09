"""The contract object the ledger rows are mapped onto."""

from __future__ import annotations

import uuid
from datetime import date

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from crm.core import Base
from crm.models.base import TenantMixin

CONTRACT_TYPES = (
    "membership_service",
    "workstation_lease",
    "office_lease",
    "venue_use",
    "value_added",
    "other",
)
PAYMENT_CYCLES = ("monthly", "quarterly", "semiannual", "annual", "one_time")
CONTRACT_STATUSES = ("draft", "active", "expired", "terminated", "renewed")


class Contract(Base, TenantMixin):
    """contract_no / title / company_id / type / dates / money / renewal link."""

    __tablename__ = "crm_contract"

    contract_no: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_company.id", ondelete="RESTRICT"), nullable=True
    )
    contract_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    signed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    start_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Money is always an integer number of fen; tax is basis points (600 = 6%).
    amount_fen: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    tax_rate_bp: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payment_cycle: Mapped[str | None] = mapped_column(String(16), nullable=True)
    deposit_fen: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    renewed_from_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_contract.id", ondelete="SET NULL"), nullable=True
    )
    handler_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("crm_staff_user.id", ondelete="SET NULL"), nullable=True
    )
    remark: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        Index(
            "uq_crm_contract_org_contract_no",
            "org_id",
            "contract_no",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_crm_contract_org_company", "org_id", "company_id"),
        Index("ix_crm_contract_org_end_on", "org_id", "end_on"),
        CheckConstraint(
            "contract_type IS NULL OR contract_type IN ('membership_service', 'workstation_lease',"
            " 'office_lease', 'venue_use', 'value_added', 'other')",
            name="ck_crm_contract_type",
        ),
        CheckConstraint(
            "payment_cycle IS NULL OR payment_cycle IN "
            "('monthly', 'quarterly', 'semiannual', 'annual', 'one_time')",
            name="ck_crm_contract_payment_cycle",
        ),
        CheckConstraint(
            "status IS NULL OR status IN ('draft', 'active', 'expired', 'terminated', 'renewed')",
            name="ck_crm_contract_status",
        ),
        CheckConstraint("amount_fen IS NULL OR amount_fen >= 0", name="ck_crm_contract_amount"),
        CheckConstraint("deposit_fen IS NULL OR deposit_fen >= 0", name="ck_crm_contract_deposit"),
        CheckConstraint(
            "tax_rate_bp IS NULL OR (tax_rate_bp >= 0 AND tax_rate_bp <= 10000)",
            name="ck_crm_contract_tax_rate",
        ),
        # A rejected row never reaches the table, so this is a safety net only.
        CheckConstraint(
            "start_on IS NULL OR end_on IS NULL OR start_on <= end_on",
            name="ck_crm_contract_date_order",
        ),
        CheckConstraint(
            "renewed_from_id IS NULL OR renewed_from_id <> id", name="ck_crm_contract_renewal_self"
        ),
    )


__all__ = ["CONTRACT_STATUSES", "CONTRACT_TYPES", "PAYMENT_CYCLES", "Contract"]
