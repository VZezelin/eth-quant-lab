#!/bin/sh
# PostgreSQL stays on the mounted drive. Socket access is limited to this service user.
set -eu
pg=/usr/lib/postgresql/18/bin
dir=/ledger/pg18
sock=/tmp/ethlab-socket
mkdir -p "$sock"
chmod 700 "$sock"
case "${1:-start}" in
  start)
    if [ ! -s "$dir/PG_VERSION" ]; then "$pg/initdb" -D "$dir" --auth-local=trust --auth-host=reject >/dev/null; fi
    if ! "$pg/pg_ctl" -D "$dir" status >/dev/null; then
      "$pg/pg_ctl" -w -D "$dir" -l /tmp/ethlab-pg.log -o "-k $sock -c listen_addresses='' -c shared_buffers=32MB -c max_wal_size=96MB -c min_wal_size=32MB" start
    fi
    if ! "$pg/psql" -h "$sock" -d postgres -Atc "select 1 from pg_database where datname='ethlab'" | grep -qx 1; then "$pg/createdb" -h "$sock" ethlab; fi
    ;;
  stop) "$pg/pg_ctl" -w -D "$dir" -m fast stop ;;
  *) exit 2 ;;
esac
