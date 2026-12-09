"""CRM access points used by the mapper (S2-CRM is not ready).

The mapper never touches CRM tables directly. It talks to a small port, and this
module ships two implementations of it:

* DbCrm  - reads and writes the contract / company tables of this ticket over
           SQLAlchemy. Swap point: replace each method body with the S2-CRM call
           listed in README "Integration points" and nothing else changes.
* InMemoryCrm - fixture-backed port used by the CLI (`--companies`, `--staff`) so
           a dry run can be reproduced with no database at all.
"""

from __future__ import annotations

import csv
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from crm.core import ID_NAMESPACE
from crm.importers.cleaning import company_match_key, normalize_credit_code
from crm.models.company import Company, StaffUser
from crm.models.contract import Contract


class ContractRowLike(Protocol):
    """The attributes the port needs from a resolved row (see contract_ledger)."""

    row_no: int
    contract_no: str | None
    title: str | None
    company_id: uuid.UUID | None
    contract_type: str | None
    signed_on: date | None
    start_on: date | None
    end_on: date | None
    amount_fen: int | None
    tax_rate_bp: int | None
    payment_cycle: str | None
    deposit_fen: int | None
    status: str | None
    handler_user_id: uuid.UUID | None
    remark: str | None


class CrmPort(Protocol):
    def find_company(self, *, credit_code: str | None, match_key: str | None) -> uuid.UUID | None: ...

    def find_staff(self, *, employee_no: str | None, match_key: str | None) -> uuid.UUID | None: ...

    def existing_contract_nos(self, contract_nos: Iterable[str]) -> set[str]: ...

    def create_contracts(
        self, rows: Sequence[ContractRowLike], *, created_by: str | None = None
    ) -> int: ...

    def update_contracts(
        self, rows: Sequence[ContractRowLike], *, created_by: str | None = None
    ) -> int: ...

    def contract_ids(self, contract_nos: Iterable[str]) -> dict[str, uuid.UUID]: ...

    def set_renewal_links(self, links: Mapping[str, uuid.UUID]) -> int: ...


def _static_uuid(*parts: str) -> uuid.UUID:
    return uuid.uuid5(ID_NAMESPACE, "|".join(parts))


class DbCrm:
    """Database implementation of the CRM port (this ticket's own tables)."""

    def __init__(self, session: Session, org_id: uuid.UUID, site_id: uuid.UUID | None = None) -> None:
        self.session = session
        self.org_id = org_id
        self.site_id = site_id

    # --- lookup -----------------------------------------------------------
    def find_company(self, *, credit_code: str | None, match_key: str | None) -> uuid.UUID | None:
        code = normalize_credit_code(credit_code)
        if code:
            found = self.session.scalar(
                select(Company.id).where(
                    Company.org_id == self.org_id,
                    Company.deleted_at.is_(None),
                    Company.credit_code == code,
                )
            )
            if found is not None:
                return found
        key = company_match_key(match_key)
        if key:
            # A shared name is not a key: only a single match may be used, otherwise
            # the row is reported as unmatched rather than guessed at.
            matches = self.session.scalars(
                select(Company.id)
                .where(
                    Company.org_id == self.org_id,
                    Company.deleted_at.is_(None),
                    Company.match_key == key,
                )
                .order_by(Company.created_at, Company.id)
                .limit(2)
            ).all()
            if len(matches) == 1:
                return matches[0]
        return None

    def find_staff(self, *, employee_no: str | None, match_key: str | None) -> uuid.UUID | None:
        if employee_no:
            found = self.session.scalar(
                select(StaffUser.id).where(
                    StaffUser.org_id == self.org_id,
                    StaffUser.deleted_at.is_(None),
                    StaffUser.employee_no == employee_no,
                )
            )
            if found is not None:
                return found
        key = company_match_key(match_key)
        if key:
            matches = self.session.scalars(
                select(StaffUser.id)
                .where(
                    StaffUser.org_id == self.org_id,
                    StaffUser.deleted_at.is_(None),
                    StaffUser.match_key == key,
                )
                .order_by(StaffUser.created_at, StaffUser.id)
                .limit(2)
            ).all()
            if len(matches) == 1:
                return matches[0]
        return None

    def existing_contract_nos(self, contract_nos: Iterable[str]) -> set[str]:
        wanted = [no for no in contract_nos if no]
        if not wanted:
            return set()
        found: set[str] = set()
        chunk = 500
        for start in range(0, len(wanted), chunk):
            part = wanted[start : start + chunk]
            rows = self.session.scalars(
                select(Contract.contract_no).where(
                    Contract.org_id == self.org_id,
                    Contract.deleted_at.is_(None),
                    Contract.contract_no.in_(part),
                )
            )
            found.update(rows)
        return found

    # --- writes -----------------------------------------------------------
    def _values(self, row: ContractRowLike) -> dict[str, object]:
        return {
            "title": row.title,
            "company_id": row.company_id,
            "contract_type": row.contract_type,
            "signed_on": row.signed_on,
            "start_on": row.start_on,
            "end_on": row.end_on,
            "amount_fen": row.amount_fen,
            "tax_rate_bp": row.tax_rate_bp,
            "payment_cycle": row.payment_cycle,
            "deposit_fen": row.deposit_fen,
            "status": row.status,
            "handler_user_id": row.handler_user_id,
            "remark": row.remark,
        }

    def create_contracts(self, rows: Sequence[ContractRowLike], *, created_by: str | None = None) -> int:
        count = 0
        for row in rows:
            self.session.add(
                Contract(
                    org_id=self.org_id,
                    site_id=self.site_id,
                    contract_no=row.contract_no,
                    created_by=created_by,
                    **self._values(row),
                )
            )
            count += 1
        self.session.flush()
        return count

    def update_contracts(self, rows: Sequence[ContractRowLike], *, created_by: str | None = None) -> int:
        count = 0
        for row in rows:
            contract = self.session.scalar(
                select(Contract).where(
                    Contract.org_id == self.org_id,
                    Contract.deleted_at.is_(None),
                    Contract.contract_no == row.contract_no,
                )
            )
            if contract is None:  # pragma: no cover - guarded by existing_contract_nos
                continue
            for name, value in self._values(row).items():
                setattr(contract, name, value)
            count += 1
        self.session.flush()
        return count

    def contract_ids(self, contract_nos: Iterable[str]) -> dict[str, uuid.UUID]:
        wanted = [no for no in contract_nos if no]
        if not wanted:
            return {}
        found: dict[str, uuid.UUID] = {}
        chunk = 500
        for start in range(0, len(wanted), chunk):
            part = wanted[start : start + chunk]
            for contract_no, contract_id in self.session.execute(
                select(Contract.contract_no, Contract.id).where(
                    Contract.org_id == self.org_id,
                    Contract.deleted_at.is_(None),
                    Contract.contract_no.in_(part),
                )
            ):
                found[contract_no] = contract_id
        return found

    def set_renewal_links(self, links: Mapping[str, uuid.UUID]) -> int:
        count = 0
        for contract_no, source_id in links.items():
            contract = self.session.scalar(
                select(Contract).where(
                    Contract.org_id == self.org_id,
                    Contract.deleted_at.is_(None),
                    Contract.contract_no == contract_no,
                )
            )
            if contract is None:  # pragma: no cover - links are built from written rows
                continue
            contract.renewed_from_id = source_id
            count += 1
        self.session.flush()
        return count


class InMemoryCrm:
    """Fixture-backed port: the same answers as the database, with no server.

    Ids are derived with uuid5 so that repeated runs produce identical values.
    """

    def __init__(self, *, org_id: uuid.UUID | None = None) -> None:
        self.org_id = org_id or _static_uuid("offline-org")
        self._companies_by_code: dict[str, uuid.UUID] = {}
        self._companies_by_key: dict[str, list[uuid.UUID]] = {}
        self._staff_by_no: dict[str, uuid.UUID] = {}
        self._staff_by_key: dict[str, list[uuid.UUID]] = {}
        self._contracts: dict[str, uuid.UUID] = {}
        self.written: list[dict[str, object]] = []

    # --- fixture loading --------------------------------------------------
    def add_company(self, name: str, credit_code: str | None = None) -> uuid.UUID:
        key = company_match_key(name)
        if key is None:
            raise ValueError(f"company needs a name: {name!r}")
        company_id = _static_uuid("company", self.org_id.hex, credit_code or key)
        self._companies_by_key.setdefault(key, []).append(company_id)
        if credit_code:
            self._companies_by_code[normalize_credit_code(credit_code) or ""] = company_id
        return company_id

    def add_staff(self, display_name: str, employee_no: str | None = None) -> uuid.UUID:
        key = company_match_key(display_name)
        if key is None:
            raise ValueError(f"staff needs a name: {display_name!r}")
        staff_id = _static_uuid("staff", self.org_id.hex, employee_no or key)
        self._staff_by_key.setdefault(key, []).append(staff_id)
        if employee_no:
            self._staff_by_no[employee_no] = staff_id
        return staff_id

    @classmethod
    def from_files(cls, companies_csv: str, staff_csv: str | None = None) -> InMemoryCrm:
        port = cls()
        with open(companies_csv, newline="", encoding="utf-8-sig") as handle:
            for record in csv.DictReader(handle):
                name = (record.get("name") or "").strip()
                if not name:
                    continue
                port.add_company(name, (record.get("credit_code") or "").strip() or None)
        if staff_csv:
            with open(staff_csv, newline="", encoding="utf-8-sig") as handle:
                for record in csv.DictReader(handle):
                    display_name = (record.get("display_name") or "").strip()
                    if not display_name:
                        continue
                    port.add_staff(display_name, (record.get("employee_no") or "").strip() or None)
        return port

    # --- port -------------------------------------------------------------
    def find_company(self, *, credit_code: str | None, match_key: str | None) -> uuid.UUID | None:
        code = normalize_credit_code(credit_code)
        if code and code in self._companies_by_code:
            return self._companies_by_code[code]
        key = company_match_key(match_key)
        if key:
            matches = self._companies_by_key.get(key, [])
            if len(matches) == 1:
                return matches[0]
        return None

    def find_staff(self, *, employee_no: str | None, match_key: str | None) -> uuid.UUID | None:
        if employee_no and employee_no in self._staff_by_no:
            return self._staff_by_no[employee_no]
        key = company_match_key(match_key)
        if key:
            matches = self._staff_by_key.get(key, [])
            if len(matches) == 1:
                return matches[0]
        return None

    def existing_contract_nos(self, contract_nos: Iterable[str]) -> set[str]:
        return {no for no in contract_nos if no in self._contracts}

    def create_contracts(self, rows: Sequence[ContractRowLike], *, created_by: str | None = None) -> int:
        count = 0
        for row in rows:
            assert row.contract_no is not None  # rejected rows never reach the port
            self._contracts[row.contract_no] = _static_uuid("contract", self.org_id.hex, row.contract_no)
            self.written.append(
                {
                    "contract_no": row.contract_no,
                    "amount_fen": row.amount_fen,
                    "tax_rate_bp": row.tax_rate_bp,
                    "created_by": created_by,
                    "written_at": datetime.now(tz=UTC).isoformat(),
                }
            )
            count += 1
        return count

    def update_contracts(self, rows: Sequence[ContractRowLike], *, created_by: str | None = None) -> int:
        return sum(1 for row in rows if row.contract_no in self._contracts)

    def contract_ids(self, contract_nos: Iterable[str]) -> dict[str, uuid.UUID]:
        return {no: self._contracts[no] for no in contract_nos if no in self._contracts}

    def set_renewal_links(self, links: Mapping[str, uuid.UUID]) -> int:
        return len(links)


__all__ = ["ContractRowLike", "CrmPort", "DbCrm", "InMemoryCrm"]
