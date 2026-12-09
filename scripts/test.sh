#!/bin/sh
# QA gate: real PostgreSQL 16 (TCP + SCRAM) + alembic + ruff + mypy + pytest.
set -eu
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
export PG_DB=${PG_DB:-qa_3088}
export DATABASE_URL=${DATABASE_URL:-postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55655/qa_3088}
export CONTRACT_LEDGER_AS_OF=${CONTRACT_LEDGER_AS_OF:-2026-12-09}
if [ -x scripts/pg_start.sh ]; then
  sh scripts/pg_start.sh
  trap 'sh scripts/pg_stop.sh >/dev/null 2>&1 || true' EXIT INT TERM
fi
# Start from an empty schema so the gate proves a from-scratch installation.
python3 - "$DATABASE_URL" <<'RESET'
import sys
import psycopg

dsn = sys.argv[1].replace("postgresql+psycopg", "postgresql")
with psycopg.connect(dsn, autocommit=True) as conn:
    conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
    conn.execute("CREATE SCHEMA public")
RESET
"$PY" -m alembic upgrade head
"$PY" -m alembic check
"$PY" -m ruff check --force-exclude crm tests
"$PY" -m mypy crm tests
"$PY" -m pytest "$@"
