"""Runtime configuration and database wiring for the contract ledger importer.

Every connection string, tenant id and limit is read from the environment; nothing
secret is stored in the repository (see README "Configuration").
"""

from __future__ import annotations

import os
import uuid
from datetime import date, datetime

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

# The importer writes dates for a China-based member space; the reference date used
# to derive a missing contract status is taken in this zone.
DEFAULT_TIMEZONE = "Asia/Shanghai"
DEFAULT_MAX_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_ROWS = 5000

# Fixed namespace so that ids created by the offline port are stable between runs.
ID_NAMESPACE = uuid.UUID("6f1c9f3a-8a52-4a1c-9e57-2c1d0b7a5e10")


def env_str(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return value


def env_int(name: str, default: int) -> int:
    raw = env_str(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:  # pragma: no cover - misconfiguration, not a data path
        raise RuntimeError(f"{name} must be an integer, got {raw!r}") from exc


def env_uuid(name: str) -> uuid.UUID | None:
    raw = env_str(name)
    if raw is None:
        return None
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise RuntimeError(f"{name} must be a UUID, got {raw!r}") from exc


def database_url() -> str:
    """Return DATABASE_URL, or fail loudly: the repository ships no credentials."""
    url = env_str("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Export a PostgreSQL 16 DSN "
            "(postgresql+psycopg with user, password, host, port and database; "
            "see README section Configuration)"
        )
    return url


def reference_date() -> date:
    """The date used to derive a contract status when the cell is empty.

    CONTRACT_LEDGER_AS_OF pins it so that a dry run is reproducible; otherwise the
    current date in CONTRACT_LEDGER_TIMEZONE is used.
    """
    raw = env_str("CONTRACT_LEDGER_AS_OF")
    if raw:
        try:
            return date.fromisoformat(raw)
        except ValueError as exc:
            raise RuntimeError(f"CONTRACT_LEDGER_AS_OF must be YYYY-MM-DD, got {raw!r}") from exc
    zone = env_str("CONTRACT_LEDGER_TIMEZONE", DEFAULT_TIMEZONE) or DEFAULT_TIMEZONE
    try:
        from zoneinfo import ZoneInfo

        return datetime.now(tz=ZoneInfo(zone)).date()
    except Exception:  # pragma: no cover - missing tz database on a bare image
        return date.today()


def max_upload_bytes() -> int:
    return env_int("CONTRACT_LEDGER_MAX_BYTES", DEFAULT_MAX_BYTES)


def max_rows() -> int:
    return env_int("CONTRACT_LEDGER_MAX_ROWS", DEFAULT_MAX_ROWS)


class Base(DeclarativeBase):
    """Declarative base for every table in this ticket."""


_engine: Engine | None = None
_session_factory: sessionmaker | None = None


def get_engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_engine(
            database_url(),
            pool_pre_ping=True,
            pool_size=5,
            max_overflow=5,
            future=True,
        )
    return _engine


def get_session_factory() -> sessionmaker:
    global _session_factory
    if _session_factory is None:
        _session_factory = sessionmaker(bind=get_engine(), expire_on_commit=False, future=True)
    return _session_factory


def default_org_id() -> uuid.UUID:
    org = env_uuid("ORG_ID")
    if org is None:
        raise RuntimeError("ORG_ID is not set; pass org_id explicitly or export ORG_ID")
    return org


def default_site_id() -> uuid.UUID | None:
    return env_uuid("SITE_ID")
