"""FastAPI surface for the contract ledger import (Stage ii workbench API)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import date
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import case, or_, select
from sqlalchemy.orm import Session

from crm import core
from crm.importers.contract_ledger import (
    ContractLedgerMapper,
    SourceFileError,
    read_source,
)
from crm.importers.prerequisites import (
    REQUIRED_PREREQUISITE,
    PrerequisiteMissing,
    committed_batch,
)
from crm.models.company import Company
from crm.models.imports import ImportBatch, ImportRow

app = FastAPI(title="member space · contract ledger import", version="1.0.0")


def get_session() -> Iterator[Session]:
    session = core.get_session_factory()()
    try:
        yield session
    finally:
        session.close()


SessionDep = Annotated[Session, Depends(get_session)]
Mode = Literal["dry_run", "commit"]


def org_scope(
    org_id: uuid.UUID,
    x_org_id: Annotated[str | None, Header(alias="X-Org-Id")] = None,
) -> uuid.UUID:
    """Bind the request to the organisation the gateway authenticated.

    The workbench gateway authenticates the operator and forwards the organisation
    it is allowed to act on; a service that trusted the path alone would let any
    caller read another tenant's imports by editing the URL.
    """
    if x_org_id is None or not x_org_id.strip():
        raise HTTPException(status_code=400, detail="X-Org-Id header is required")
    try:
        claimed = uuid.UUID(x_org_id)
    except ValueError:
        raise HTTPException(status_code=403, detail="X-Org-Id is not a valid organisation id") from None
    if claimed != org_id:
        raise HTTPException(status_code=403, detail="the caller may not act on this organisation")
    return org_id


def error_response(code: str, message: str, status_code: int) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"error": {"code": code, "message": message}})


@app.exception_handler(PrerequisiteMissing)
def _prerequisite_handler(_request, exc: PrerequisiteMissing) -> JSONResponse:  # noqa: ANN001
    return error_response(
        exc.code,
        str(exc),
        exc.status_code,
    )


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/v1/orgs/{org_id}/imports/prerequisites")
def prerequisites_for(
    org_id: uuid.UUID,
    session: SessionDep,
    _scope: Annotated[uuid.UUID, Depends(org_scope)],
    source: str = Query(default="contract_ledger", max_length=32),
) -> dict[str, object]:
    required = REQUIRED_PREREQUISITE.get(source)
    if required is None:
        raise HTTPException(status_code=400, detail=f"unknown source_type: {source}")
    batch = committed_batch(session, org_id, required)
    return {
        "source_type": source,
        "required_source": required,
        "ok": batch is not None,
        "batch_id": str(batch.id) if batch is not None else None,
    }


@app.post("/api/v1/orgs/{org_id}/imports/contract-ledger", status_code=200)
async def upload_contract_ledger(
    org_id: uuid.UUID,
    session: SessionDep,
    _scope: Annotated[uuid.UUID, Depends(org_scope)],
    file: Annotated[UploadFile, File(description="contract ledger CSV")],
    mode: Mode = Query(default="dry_run"),
    site_id: uuid.UUID | None = Query(default=None),
    as_of: date | None = Query(default=None),
    x_user_id: Annotated[str | None, Header(alias="X-User-Id")] = None,
):  # noqa: ANN201 - returns a JSON payload or a JSONResponse on a data error
    mapper = ContractLedgerMapper(session, org_id=org_id, site_id=site_id, as_of=as_of)

    # The roster prerequisite is checked before the body is read: a ledger without a
    # committed member roster is refused with PREREQUISITE_MISSING, not a parse error.
    try:
        mapper.check_prerequisites()
    except PrerequisiteMissing as exc:
        return error_response(exc.code, str(exc), exc.status_code)

    limit = core.max_upload_bytes()
    chunks: list[bytes] = []
    size = 0
    while chunk := await file.read(64 * 1024):
        size += len(chunk)
        if size > limit:  # stop reading instead of buffering an oversized upload
            return error_response(
                "FILE_TOO_LARGE",
                f"文件超过上限 {limit} 字节（已读 {size} 字节）",
                413,
            )
        chunks.append(chunk)
    payload = b"".join(chunks)

    try:
        source = read_source(payload, file_name=file.filename or "upload.csv")
        if mode == "dry_run":
            return mapper.dry_run(source)
        result = mapper.commit(source, created_by=x_user_id)
        session.commit()
        return JSONResponse(status_code=201, content=result)
    except SourceFileError as exc:
        session.rollback()
        return error_response(exc.code, str(exc), exc.status_code)
    except Exception:
        session.rollback()
        raise


@app.get("/api/v1/orgs/{org_id}/imports/{batch_id}")
def get_batch(
    org_id: uuid.UUID,
    batch_id: uuid.UUID,
    session: SessionDep,
    _scope: Annotated[uuid.UUID, Depends(org_scope)],
) -> dict[str, object]:
    batch = session.scalar(
        select(ImportBatch).where(
            ImportBatch.id == batch_id,
            ImportBatch.org_id == org_id,
            ImportBatch.deleted_at.is_(None),
        )
    )
    if batch is None:
        raise HTTPException(status_code=404, detail="import batch not found")
    rows = session.scalars(
        select(ImportRow).where(ImportRow.batch_id == batch.id).order_by(ImportRow.row_no)
    ).all()
    return {
        "batch": {
            "id": str(batch.id),
            "source_type": batch.source_type,
            "status": batch.status,
            "file_name": batch.file_name,
            "file_sha256": batch.file_sha256,
            "row_count": batch.row_count,
            "created_count": batch.created_count,
            "updated_count": batch.updated_count,
            "rejected_count": batch.rejected_count,
            "error_count": batch.error_count,
            "warning_count": batch.warning_count,
            "committed_at": batch.committed_at.isoformat() if batch.committed_at else None,
        },
        "rows": [
            {
                "row_no": row.row_no,
                "action": row.action,
                "contract_no": row.contract_no,
                "contract_id": str(row.contract_id) if row.contract_id else None,
                "issues": row.issues or [],
            }
            for row in rows
        ],
    }


@app.get("/api/v1/orgs/{org_id}/companies/search")
def search_companies(
    org_id: uuid.UUID,
    session: SessionDep,
    _scope: Annotated[uuid.UUID, Depends(org_scope)],
    q: str = Query(min_length=1, max_length=120),
    limit: int = Query(default=10, ge=1, le=50),
) -> dict[str, object]:
    """Search existing companies by name or credit code, scoped to the tenant.

    Ranking is exact name, then name prefix, then any position, both over the
    (org_id, name) index. Input is escaped so a query cannot inject LIKE wildcards.
    """
    needle = q.strip()
    escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    contains = f"%{escaped}%"
    rank = case(
        (Company.name == needle, 0),
        (Company.name.ilike(f"{escaped}%", escape="\\"), 1),
        (Company.credit_code == needle.upper(), 2),
        else_=3,
    )
    rows = session.execute(
        select(Company.id, Company.name, Company.credit_code)
        .where(
            Company.org_id == org_id,
            Company.deleted_at.is_(None),
            or_(
                Company.name.ilike(contains, escape="\\"),
                Company.credit_code.ilike(contains, escape="\\"),
            ),
        )
        .order_by(rank, Company.name)
        .limit(limit)
    ).all()
    return {
        "query": needle,
        "items": [
            {
                "company_id": str(row.id),
                "name": row.name,
                "credit_code": row.credit_code,
            }
            for row in rows
        ],
    }
