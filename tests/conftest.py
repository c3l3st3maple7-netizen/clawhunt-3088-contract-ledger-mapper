"""Test fixtures: a real PostgreSQL 16 schema, seeded tenants and helper builders."""

from __future__ import annotations

import csv
import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

if not os.environ.get("DATABASE_URL"):
    raise RuntimeError(
        "DATABASE_URL must point at a PostgreSQL 16 database; run `sh scripts/test.sh` "
        "or export a DSN such as postgresql+psycopg://user:pass@127.0.0.1:5432/db"
    )
os.environ.setdefault("CONTRACT_LEDGER_AS_OF", "2026-12-09")

from crm import core  # noqa: E402
from crm.importers.cleaning import company_match_key  # noqa: E402
from crm.main import app  # noqa: E402
from crm.models import Company, ImportBatch, MemberRosterEntry, StaffUser  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "samples"
ORG_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
OTHER_ORG_ID = uuid.UUID("99999999-9999-4999-8999-999999999999")
AS_OF = datetime(2026, 12, 9, tzinfo=UTC).date()

TABLES = (
    "crm_import_row",
    "crm_contract",
    "crm_member_roster_entry",
    "crm_import_batch",
    "crm_company",
    "crm_staff_user",
)


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    engine = core.get_engine()
    with engine.begin() as conn:
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
    core.Base.metadata.create_all(engine)
    yield engine


@pytest.fixture()
def truncate_all(engine: Engine) -> None:
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {', '.join(TABLES)} RESTART IDENTITY CASCADE"))


@pytest.fixture()
def session(engine: Engine, truncate_all: None) -> Iterator[Session]:
    session = core.get_session_factory()()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture()
def client(session: Session) -> Iterator[TestClient]:
    with TestClient(app, headers={"X-User-Id": "tester-3088"}) as test_client:
        yield test_client


# --- seed helpers ---------------------------------------------------------


def seed_companies(session: Session, org_id: uuid.UUID = ORG_ID, path: Path | None = None) -> int:
    count = 0
    with open(path or SAMPLES / "companies.csv", newline="", encoding="utf-8-sig") as handle:
        for record in csv.DictReader(handle):
            name = record["name"].strip()
            session.add(
                Company(
                    org_id=org_id,
                    site_id=SITE_ID,
                    name=name,
                    match_key=company_match_key(name) or name,
                    credit_code=record["credit_code"].strip() or None,
                )
            )
            count += 1
    session.flush()
    return count


def seed_staff(session: Session, org_id: uuid.UUID = ORG_ID) -> int:
    count = 0
    with open(SAMPLES / "staff.csv", newline="", encoding="utf-8-sig") as handle:
        for record in csv.DictReader(handle):
            name = record["display_name"].strip()
            session.add(
                StaffUser(
                    org_id=org_id,
                    site_id=SITE_ID,
                    display_name=name,
                    employee_no=record["employee_no"].strip() or None,
                    match_key=company_match_key(name) or name,
                )
            )
            count += 1
    session.flush()
    return count


def seed_roster_batch(
    session: Session,
    org_id: uuid.UUID = ORG_ID,
    *,
    status: str = "committed",
    rows: int = 3,
) -> ImportBatch:
    batch = ImportBatch(
        org_id=org_id,
        site_id=SITE_ID,
        source_type="member_roster",
        status=status,
        file_name="member_roster.csv",
        row_count=rows,
        committed_at=datetime(2026, 11, 1, tzinfo=UTC) if status == "committed" else None,
    )
    session.add(batch)
    session.flush()
    for index in range(rows):
        session.add(
            MemberRosterEntry(
                org_id=org_id,
                site_id=SITE_ID,
                batch_id=batch.id,
                company_name=f"虚构会员企业 {index}",
                member_level="gold",
            )
        )
    session.flush()
    return batch


def seed_all(session: Session) -> None:
    seed_companies(session)
    seed_staff(session)
    seed_roster_batch(session)
    session.commit()


def upload(
    client: TestClient,
    *,
    path: Path | None = None,
    content: bytes | None = None,
    mode: str = "dry_run",
    org_id: uuid.UUID = ORG_ID,
    filename: str = "contract_ledger_40.csv",
    params: dict[str, str] | None = None,
):
    payload = content if content is not None else (path or SAMPLES / "contract_ledger_40.csv").read_bytes()
    return client.post(
        f"/api/v1/orgs/{org_id}/imports/contract-ledger",
        params={"mode": mode, **(params or {})},
        files={"file": (filename, payload, "text/csv")},
    )
