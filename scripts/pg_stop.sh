#!/bin/sh
# Fast shutdown so in-flight commits finish.
set -eu
BASE=${PG_BASE:-/workspace/bounty-work/.pgqa}
PG_BIN=${PG_BIN:-/workspace/bounty-work/.pg16/root/bin}
PG_LIB=${PG_LIB:-/workspace/bounty-work/.pg16/root/lib}
export LD_LIBRARY_PATH="$PG_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
"$PG_BIN/pg_ctl" -D "$BASE/data" -m fast -w -t 30 stop >/dev/null 2>&1 || true
