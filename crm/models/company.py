"""Company master data and staff users that a contract row may point at."""

from __future__ import annotations

from sqlalchemy import Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from crm.core import Base
from crm.models.base import TenantMixin


class Company(Base, TenantMixin):
    """An existing member company.

    The contract importer never inserts here: an unknown party is reported as
    COMPANY_UNMATCHED instead (see README "Judgement calls").
    """

    __tablename__ = "crm_company"

    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # NFKC, lower case, whitespace and punctuation removed - the fallback key used
    # when a row carries no (or an unknown) unified social credit code.
    match_key: Mapped[str] = mapped_column(String(255), nullable=False)
    credit_code: Mapped[str | None] = mapped_column(String(32), nullable=True)

    __table_args__ = (
        # A name is not a key: two companies may share a name and be told apart by
        # their credit code, so the name index is deliberately not unique.
        Index("ix_crm_company_org_match_key", "org_id", "match_key"),
        Index(
            "uq_crm_company_org_credit_code",
            "org_id",
            "credit_code",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND credit_code IS NOT NULL"),
        ),
        Index("ix_crm_company_org_name", "org_id", "name"),
        Index(
            "ix_crm_company_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )


class StaffUser(Base, TenantMixin):
    """A colleague who can be recorded as the contract handler (经办人)."""

    __tablename__ = "crm_staff_user"

    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    employee_no: Mapped[str | None] = mapped_column(String(64), nullable=True)
    match_key: Mapped[str] = mapped_column(String(120), nullable=False)

    __table_args__ = (
        Index(
            "uq_crm_staff_user_org_employee_no",
            "org_id",
            "employee_no",
            unique=True,
            postgresql_where=text("deleted_at IS NULL AND employee_no IS NOT NULL"),
        ),
        Index("ix_crm_staff_user_org_match_key", "org_id", "match_key"),
    )


__all__ = ["Company", "StaffUser"]
