#!/usr/bin/env bash
# Runs ONCE, only when the primary's data directory is first created.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<EOSQL
-- 1. A dedicated low-privilege role that replicas use to stream WAL.
CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD '${REPL_PASSWORD}';

-- 2. One physical replication slot per replica. A slot makes the primary keep
--    WAL files until that replica has consumed them, so a replica that is
--    briefly offline can catch up instead of needing a full re-clone.
SELECT pg_create_physical_replication_slot('replica1_slot');
SELECT pg_create_physical_replication_slot('replica2_slot');
SELECT pg_create_physical_replication_slot('replica3_slot');
SELECT pg_create_physical_replication_slot('replica4_slot');
EOSQL

# 3. Allow the replicator role to connect for replication. The special database
#    keyword "replication" is NOT matched by "all", so this line is required.
echo "host replication replicator all scram-sha-256" >> "$PGDATA/pg_hba.conf"
