# E-commerce System Design Lab

FastAPI + PostgreSQL **primary → 4 streaming replicas**, with application-level read/write splitting.
Two models (`sellers`, `products`), full CRUD, and the goal of learning how a read-scaled database tier actually works.

```
                         ┌──────────────────────────────┐
   HTTP clients ───────► │   FastAPI  (the "router")    │
                         │                              │
                         │  get_write_db ─► primary     │
                         │  get_read_db  ─► round robin │
                         └───────┬───────────┬──────────┘
                    writes only  │           │  reads: primary + 4 replicas, in turn
                                 ▼           ▼
                         ┌─────────────┐   ┌───────────┬───────────┬───────────┬───────────┐
                         │  PRIMARY    │   │ replica1  │ replica2  │ replica3  │ replica4  │
                         │  :5440      │   │  :5441    │  :5442    │  :5443    │  :5444    │
                         └──────┬──────┘   └─────▲─────┴─────▲─────┴─────▲─────┴─────▲─────┘
                                │   WAL stream (async)       │           │           │
                                └────────────────────────────┴───────────┴───────────┘
```

---

## 1. Run it

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

docker compose up -d                     # primary + 4 replicas (first boot ~30-60s: clone + catch up)
docker compose logs -f pg-replica1       # wait for "database system is ready to accept read-only connections"

uvicorn app.main:app --reload            # API on :8000, Swagger UI at /docs
python scripts/demo_round_robin.py       # watch reads rotate across nodes
```

Reset everything (the replicas must be re-cloned if the primary's volume is wiped): `docker compose down -v`

| Endpoint | Node used |
|---|---|
| `POST /sellers`, `PATCH /sellers/{id}`, `DELETE /sellers/{id}` | primary |
| `POST /products`, `PATCH /products/{id}`, `DELETE /products/{id}` | primary |
| `GET /sellers`, `GET /sellers/{id}` | round robin (all 5) |
| `GET /products`, `GET /products/{id}` (`?seller_id=` filter) | round robin (all 5) |
| `GET /health/replication` | pool status + primary's view of each replica |

Every response carries an `X-DB-Node` header naming the node that served it.

---

## 2. Step by step: what each piece is and why it exists

### Step 1 — Why replicate at all?

A single Postgres server is bounded by one machine's CPU, memory and disk. Most e-commerce traffic is **reads** (browsing, search, product pages) and only a small share is writes (orders, stock updates). Because writes must be serialized through one authoritative copy but reads can be served from any identical copy, adding **read replicas** scales the read side almost linearly and also keeps reads available if one node dies.

The price is **consistency** (Section 3). Almost every real decision in this design is a trade between scale/availability and freshness of data.

### Step 2 — How PostgreSQL streaming replication works

1. Before Postgres changes any data page, it appends a description of the change to the **WAL** (write-ahead log). This is how it survives crashes.
2. A **walsender** process on the primary streams new WAL records over a TCP connection.
3. A **walreceiver** process on each standby receives them and a startup process **replays** them, applying the same byte-level changes to its own copy of the data files.
4. With `hot_standby = on`, a standby in this "recovery" state can answer read-only queries while it keeps replaying.

This is **physical** replication: the whole cluster (every database, table, index) is copied byte for byte, so tables created on the primary appear on replicas automatically — that's why the app only runs `create_all` against the primary. (Contrast with *logical* replication, which replicates chosen tables as row changes and allows different schemas/versions.)

It is **asynchronous** by default: the primary commits and replies to the client without waiting for replicas. That is fast, but it means replicas are always slightly behind.

### Step 3 — Primary configuration (`docker-compose.yml`, `docker/primary/init-primary.sh`)

| Setting | Why |
|---|---|
| `wal_level=replica` | WAL must contain enough detail for a standby to replay it. |
| `max_wal_senders=10` | Max concurrent streaming connections (4 replicas + backups + headroom). |
| `max_replication_slots=10` | Room for one slot per replica. |
| `wal_keep_size=256MB` | Safety net: keep some recent WAL even without a slot. |
| `CREATE ROLE replicator ... REPLICATION` | A dedicated least-privilege role for streaming, separate from the app role. |
| `pg_create_physical_replication_slot(...)` | A **slot** makes the primary retain WAL until that replica has consumed it, so a replica that is briefly offline can catch up instead of needing a full re-clone. |
| `host replication replicator all scram-sha-256` in `pg_hba.conf` | `replication` is a special keyword in `pg_hba.conf` that is **not** matched by `all`, so without this line replicas are refused. |

`init-primary.sh` runs once, only when the primary's data directory is first created (a feature of the official Postgres image's `docker-entrypoint-initdb.d`).

### Step 4 — Replica bootstrap (`docker/replica/replica-entrypoint.sh`)

On first boot (empty data dir) each replica:

1. waits until the primary is healthy (`depends_on: service_healthy` + `pg_isready`),
2. runs **`pg_basebackup -X stream -S <slot>`** — a consistent physical copy of the primary, plus the WAL generated while copying,
3. creates **`standby.signal`** — the marker that tells Postgres "start in recovery mode, don't become a primary",
4. writes **`primary_conninfo`** (where to stream from, with an `application_name` so it shows up by name in `pg_stat_replication`) and **`primary_slot_name`** into `postgresql.auto.conf`,
5. hands over to the official entrypoint to start Postgres.

On later restarts the data dir already exists, so steps 1-4 are skipped and the replica simply resumes streaming from where its slot left off.

### Step 5 — One connection pool per node (`app/db.py`)

Each `Node` owns its own SQLAlchemy async engine (a pool of reusable TCP connections), a session factory, and a `healthy` flag. Opening a Postgres connection is expensive (process fork, auth, TLS), so pooling is essential, and since each node is a separate server each needs its own pool.

`pool_pre_ping=True` validates a pooled connection before use, and a 3 s connect timeout makes a dead node fail fast instead of hanging requests.

### Step 6 — Round-robin read routing

```python
read_nodes = [primary, replica1, replica2, replica3, replica4]   # primary serves reads too
healthy[next(_counter) % len(healthy)]
```

Requests are distributed evenly (verified: 25 reads → exactly 5 per node). Because it runs on a single asyncio thread with no `await` between choosing and using the counter, no lock is needed.

Round robin is the simplest policy. It ignores node load and replication lag (alternatives: least-connections, lag-aware, locality-aware).

### Step 7 — Read/write split via FastAPI dependencies

Each endpoint declares what it is by the dependency it uses:

```python
db: AsyncSession = Depends(get_write_db)   # session bound to the primary
db: AsyncSession = Depends(get_read_db)    # session bound to the next healthy node
```

Two rules make this safe:

1. **Replicas physically cannot write** — Postgres rejects it (`cannot execute INSERT in a read-only transaction`), so a routing bug fails loudly instead of corrupting data.
2. **Anything that decides or precedes a write must read from the primary.** Look at the code: `create_product` checks that the seller exists using the *write* session, and `PATCH`/`DELETE` load the row from the primary before changing it. If they validated against a replica that hadn't yet received a just-created seller, they would wrongly return 404. Likewise every write endpoint builds its response from the primary (`db.refresh(...)`), never from a replica.

### Step 8 — Health checks and read failover

A background task pings every node every 5 s (`health_check_loop`). A node that fails leaves the rotation; when it recovers it rejoins. If every node is unhealthy, reads fall back to the primary. Verified behaviour: after stopping a replica, 20/20 reads still succeeded (never routed to the dead node), and it rejoined after restart having caught up through its slot.

### Step 9 — Observability you can learn from

- `X-DB-Node` response header (set in middleware so it appears even on 404/409 errors).
- `GET /health/replication` — which nodes are in rotation, whether each is truly a replica (`pg_is_in_recovery()`), and from the primary's `pg_stat_replication`: state, sync mode, and replay lag in bytes/time.

---

## 3. The hard part: replication lag and consistency

Because replication is asynchronous, a replica can be milliseconds (or, under load or network trouble, seconds) behind. Consequences you will actually see in this project:

**Read-your-writes violation.** A client creates a seller (primary), then immediately fetches it; the round robin sends that GET to a replica that hasn't replayed the commit yet → `404`. Run the experiment in Section 4 to see it happen.

**Non-monotonic reads.** Two consecutive reads can hit a fresh replica, then a stale one, so data appears to "go back in time". Round robin across replicas with *different* lag makes this possible.

Common remedies, roughly in order of complexity:

| Technique | Idea | Cost |
|---|---|---|
| Read from primary right after a write | e.g. for N seconds after a user's write, route that user to the primary | Extra primary load; needs per-user state |
| Sticky replica per session/user | Same user always hits the same replica → monotonic reads | Uneven load; still not read-your-writes |
| LSN-based routing | Remember the write's WAL position (LSN); only read from replicas whose `replay_lsn` ≥ it | More code; needs lag tracking |
| `synchronous_commit = remote_apply` | Commit waits until replicas have *applied* the change | Higher write latency; if replicas stall, writes stall |
| Accept eventual consistency | Fine for product browsing; not for "show my order I just placed" | Product decision |

In CAP/PACELC terms: this design favours **availability and latency** over **immediate consistency** (reads are always answered quickly, possibly stale). The right choice differs per feature: a catalogue page can be slightly stale; inventory checks at checkout cannot.

---

## 4. Experiments (do these — they are the lesson)

**1. See streaming replication working**
```bash
curl -s localhost:8000/health/replication | python3 -m json.tool
docker exec pg-primary psql -U app -d shop -c "select application_name,state,sync_state from pg_stat_replication;"
docker exec pg-primary psql -U app -d shop -c "select slot_name,active from pg_replication_slots;"
```

**2. Prove replicas are read-only**
```bash
docker exec pg-replica1 psql -U app -d shop -c "insert into sellers(name,email) values('x','y@z.com');"
# ERROR:  cannot execute INSERT in a read-only transaction
```

**3. Watch the round robin**
```bash
for i in $(seq 1 10); do curl -s -o /dev/null -D - "localhost:8000/sellers?limit=1" | grep -i x-db-node; done
```

**4. Kill a replica, then bring it back**
```bash
docker stop pg-replica2        # within ~5 s the API logs "node replica2 is now DOWN"; reads keep succeeding
docker start pg-replica2       # rejoins the rotation and catches up via its replication slot
```

**5. Create replication lag on purpose**
```bash
docker exec pg-replica1 psql -U app -d shop -c "select pg_wal_replay_pause();"
# Create a seller via POST /sellers (note the id), then GET /sellers/<id> ~10 times:
#   the reads served by replica1 return 404 (stale), the other four nodes return 200.
docker exec pg-replica1 psql -U app -d shop -c "select pg_wal_replay_resume();"   # replica1 catches up
```

**6. Kill the primary**
```bash
docker stop pg-primary
# Reads keep working (served by the 4 replicas; primary leaves the rotation within ~5 s).
# Writes fail with HTTP 500. Replicas stay read-only: nothing is promoted automatically.
docker start pg-primary         # replicas reconnect and resume streaming; writes work again
```

---

## 5. What this design deliberately does not cover

Understanding these gaps is part of understanding the design:

- **The primary is a single point of failure for writes.** Failover (promoting a replica with `pg_promote()`, re-pointing the others, fencing the old primary) needs a coordinator such as Patroni; here it is manual.
- **Async replication can lose recent commits** if the primary dies before replicas received them.
- **Replication slots are a double-edged sword:** a replica that is gone for good keeps its slot, and the primary keeps retaining WAL for it until disk fills. In production you cap this (`max_slot_wal_keep_size`) or drop dead slots.
- **No connection pooler (PgBouncer).** The app has 5 pools of up to 10 connections each; many app instances would multiply that against each server's `max_connections`.
- **Routing lives in the application.** The alternative is a proxy layer (HAProxy / pgpool / cloud endpoints) so apps don't need to know the topology — a real design trade-off (simplicity and control vs. language-agnostic, centrally managed routing).
- **Schema is created with `create_all` on startup**, not migrations.

---

## 6. File map

```
docker-compose.yml                 primary + 4 replicas, volumes, healthcheck, ports 5440-5444
docker/primary/init-primary.sh     replicator role, replication slots, pg_hba rule (runs once)
docker/replica/replica-entrypoint.sh   pg_basebackup clone -> standby.signal -> start
.env                               credentials shared by docker-compose and the app
app/config.py                      settings (ports, pool sizes, health-check interval)
app/db.py                          Node pools, round-robin picker, get_write_db / get_read_db, health loop
app/models.py                      Seller, Product (FK with ON DELETE CASCADE)
app/schemas.py                     Pydantic request/response models
app/routers/sellers.py             seller CRUD
app/routers/products.py            product CRUD
app/routers/health.py              /health/replication
app/main.py                        app, lifespan (create tables on primary, start health loop), X-DB-Node middleware
scripts/demo_round_robin.py        write once, read 10x, print which node served each read
```
