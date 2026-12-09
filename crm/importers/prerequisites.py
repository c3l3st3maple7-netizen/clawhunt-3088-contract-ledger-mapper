"""The prerequisite a contract ledger upload depends on.

A member space cannot import contracts before its member roster exists: without the
roster there is no company to attach a contract to, so the upload is refused with
PREREQUISITE_MISSING before a single data row is read.
"""

from __future__ import annotations

import uuid

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from crm.models.imports import ImportBatch, MemberRosterEntry

ROSTER_SOURCE = "member_roster"
REQUIRED_PREREQUISITE = {  # source being imported -> batch it needs first
    "contract_ledger": ROSTER_SOURCE,
}


class PrerequisiteMissing(Exception):
    """Raised when an upload's prerequisite batch is absent or not committed."""

    code = "PREREQUISITE_MISSING"
    status_code = 422

    def __init__(self, *, org_id: uuid.UUID, required_source: str, found_status: str | None) -> None:
        self.org_id = org_id
        self.required_source = required_source
        self.found_status = found_status
        state = f"last batch is '{found_status}'" if found_status else "no batch exists"
        super().__init__(
            f"组织缺少已提交的会员名册批次（required committed batch: {required_source}; {state}）"
        )


def latest_batch(session: Session, org_id: uuid.UUID, source_type: str) -> ImportBatch | None:
    stmt = (
        select(ImportBatch)
        .where(
            ImportBatch.org_id == org_id,
            ImportBatch.source_type == source_type,
            ImportBatch.deleted_at.is_(None),
        )
        .order_by(ImportBatch.committed_at.desc().nullslast(), ImportBatch.created_at.desc())
        .limit(1)
    )
    return session.scalars(stmt).first()


def _has_rows(session: Session, batch: ImportBatch) -> bool:
    if batch.row_count > 0:
        return True
    if batch.source_type == ROSTER_SOURCE:
        return bool(
            session.scalar(select(exists().where(MemberRosterEntry.batch_id == batch.id)))
        )
    return False


def committed_batch(session: Session, org_id: uuid.UUID, source_type: str) -> ImportBatch | None:
    """The newest committed batch of `source_type` that actually carries rows."""
    batch = latest_batch(session, org_id, source_type)
    if batch is None or batch.status != "committed":
        return None
    return batch if _has_rows(session, batch) else None


def has_committed_batch(session: Session, org_id: uuid.UUID, source_type: str) -> bool:
    return committed_batch(session, org_id, source_type) is not None


def committed_roster_batch(session: Session, org_id: uuid.UUID) -> ImportBatch:
    """Return the committed roster batch or raise PrerequisiteMissing."""
    found = latest_batch(session, org_id, ROSTER_SOURCE)
    batch = committed_batch(session, org_id, ROSTER_SOURCE)
    if batch is None:
        raise PrerequisiteMissing(
            org_id=org_id,
            required_source=ROSTER_SOURCE,
            found_status=found.status if found is not None else None,
        )
    return batch


__all__ = [
    "ROSTER_SOURCE",
    "REQUIRED_PREREQUISITE",
    "PrerequisiteMissing",
    "committed_batch",
    "committed_roster_batch",
    "has_committed_batch",
    "latest_batch",
]
