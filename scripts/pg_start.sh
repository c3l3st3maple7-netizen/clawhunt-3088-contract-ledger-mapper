#!/bin/sh
# Start PostgreSQL 16 on TCP 127.0.0.1 with SCRAM password auth.
#
# Where initdb cannot run (this sandbox: no passwd entry for the uid), a prepared
# template cluster is copied (PG_TEMPLATE). Where it can, a fresh cluster is
# initialised. Either way the role password is set over a trust socket and pg_hba
# is switched to scram-sha-256 before the tests connect.
set -eu
cd "$(dirname "$0")/.."

BASE=${PG_BASE:-/workspace/bounty-work/.pgqa}
PORT=${PG_PORT:-55655}
DB=${PG_DB:-qa_3088}
DB_USER=${PG_USER:-postgres}
PASS=${PG_PASSWORD:-poc_local_pw}

if [ -z "${PG_BIN:-}" ]; then
  if command -v pg_config >/dev/null 2>&1; then
    PG_BIN=$(pg_config --bindir)
    PG_LIB=$(pg_config --libdir)
  else
    PG_BIN=/workspace/bounty-work/.pg16/root/bin
    PG_LIB=/workspace/bounty-work/.pg16/root/lib
  fi
fi
export LD_LIBRARY_PATH="$PG_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

if [ -s "$BASE/data/postmaster.pid" ] && kill -0 "$(head -1 "$BASE/data/postmaster.pid")" 2>/dev/null; then
  echo "postgres: already running on port $PORT"
else
  mkdir -p "$BASE/sock"
  if [ ! -s "$BASE/data/PG_VERSION" ]; then
    rm -rf "$BASE/data"
    mkdir -p "$BASE/data"
    TEMPLATE=${PG_TEMPLATE:-/workspace/bounty-work/.pgt/data}
    if [ -d "$TEMPLATE" ]; then
      # A prepared template cluster is copied when one is available; otherwise a
      # fresh cluster is initialised, which is what a normal machine needs.
      cp -a "$TEMPLATE/." "$BASE/data/"
    else
      "$PG_BIN/initdb" -D "$BASE/data" -U "$DB_USER" --encoding=UTF8 \
        --auth-local=trust --auth-host=trust >/dev/null
    fi
    chmod 700 "$BASE/data"
  fi
  rm -f "$BASE/data/postmaster.pid"
  cat > "$BASE/data/pg_hba.conf" <<'HBA'
local   all             all                                     trust
host    all             all             127.0.0.1/32            trust
host    all             all             ::1/128                 trust
HBA
  "$PG_BIN/pg_ctl" -D "$BASE/data" -o "-p $PORT -k $BASE/sock -c listen_addresses=127.0.0.1 \
    -c fsync=off -c max_connections=100 -c password_encryption=scram-sha-256" \
    -l "$BASE/server.log" -w -t 60 start >/dev/null
fi

export PGPASSWORD=""
python3 - "$PORT" "$DB_USER" "$PASS" "$DB" <<'PY'
import sys

import psycopg
from psycopg import sql

port, user, password, db = sys.argv[1:5]
with psycopg.connect(host="127.0.0.1", port=port, user=user, password=None,
                     dbname="postgres", autocommit=True) as conn:
    conn.execute(
        sql.SQL("ALTER ROLE {} WITH PASSWORD {}").format(sql.Identifier(user), sql.Literal(password))
    )
    exists = conn.execute("select 1 from pg_database where datname = %s", (db,)).fetchone()
    if not exists:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))
PY

python3 - "$PORT" <<'PY'
import sys

import psycopg

port = sys.argv[1]
with psycopg.connect(host="127.0.0.1", port=port, user="postgres", dbname="postgres",
                     autocommit=True) as conn:
    conn.execute("ALTER DATABASE postgres SET standard_conforming_strings = on")
PY

cat > "$BASE/data/pg_hba.conf" <<'HBA'
local   all             all                                     trust
host    all             all             127.0.0.1/32            scram-sha-256
host    all             all             ::1/128                 scram-sha-256
HBA
python3 - "$PORT" "$DB_USER" <<'PY'
import sys

import psycopg

port, user = sys.argv[1:3]
with psycopg.connect(host="127.0.0.1", port=port, user=user, dbname="postgres",
                     autocommit=True) as conn:
    conn.execute("SELECT pg_reload_conf()")
PY

export PGPASSWORD="$PASS"
python3 - "$PORT" "$DB_USER" "$PASS" "$DB" <<'PY'
import sys

import psycopg

port, user, password, db = sys.argv[1:5]
with psycopg.connect(host="127.0.0.1", port=port, user=user, password=password, dbname=db) as conn:
    print("postgres:", conn.execute("select version()").fetchone()[0])
PY
