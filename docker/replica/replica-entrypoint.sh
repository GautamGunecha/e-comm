#!/usr/bin/env bash
# Bootstraps a streaming-replication standby, then starts Postgres.
set -euo pipefail

PGDATA="${PGDATA:-/var/lib/postgresql/data}"
PRIMARY_HOST="${PRIMARY_HOST:-pg-primary}"

# Only clone on first boot (empty data dir). On restart the existing data +
# standby.signal are reused and the replica resumes streaming where it stopped.
if [ ! -s "$PGDATA/PG_VERSION" ]; then
  echo "[${SLOT_NAME}] empty data dir -> cloning from ${PRIMARY_HOST}"

  until pg_isready -h "$PRIMARY_HOST" -p 5432 -q; do
    echo "[${SLOT_NAME}] waiting for primary..."
    sleep 1
  done

  mkdir -p "$PGDATA"
  chown postgres:postgres "$PGDATA"
  chmod 700 "$PGDATA"

  # Take a physical base backup of the whole cluster and stream the WAL that is
  # generated while the backup runs (-X stream), using this replica's slot (-S).
  PGPASSWORD="$REPL_PASSWORD" gosu postgres pg_basebackup \
    -h "$PRIMARY_HOST" -p 5432 -U replicator \
    -D "$PGDATA" -X stream -S "$SLOT_NAME" -P

  # standby.signal tells Postgres: start in recovery mode and keep replaying WAL.
  gosu postgres touch "$PGDATA/standby.signal"

  # Where to stream from. application_name shows up in pg_stat_replication.
  gosu postgres bash -c "cat >> '$PGDATA/postgresql.auto.conf'" <<EOF
primary_conninfo = 'host=${PRIMARY_HOST} port=5432 user=replicator password=${REPL_PASSWORD} application_name=${SLOT_NAME%_slot}'
primary_slot_name = '${SLOT_NAME}'
EOF
  echo "[${SLOT_NAME}] clone complete"
fi

# Hand over to the official entrypoint (drops root -> postgres and starts the server).
exec docker-entrypoint.sh postgres -c hot_standby=on
