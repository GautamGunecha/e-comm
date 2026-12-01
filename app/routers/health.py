from fastapi import APIRouter
from sqlalchemy import text

from app.db import primary, read_nodes

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/replication")
async def replication_status():
    """Shows the read pool and, from the primary's view, each replica's streaming state + lag."""
    pool = []
    for node in read_nodes:
        entry = {"name": node.name, "in_rotation": node.healthy}
        try:
            async with node.session_factory() as s:
                res = await s.execute(text("SELECT pg_is_in_recovery()"))
                entry["is_replica"] = bool(res.scalar())
        except Exception as exc:
            entry["error"] = type(exc).__name__
        pool.append(entry)

    async with primary.session_factory() as s:
        res = await s.execute(
            text(
                """
                SELECT application_name,
                       state,
                       sync_state,
                       client_addr::text AS client_addr,
                       pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn) AS replay_lag_bytes,
                       replay_lag::text AS replay_lag
                FROM pg_stat_replication
                ORDER BY application_name
                """
            )
        )
        streams = [dict(row) for row in res.mappings()]

    return {"read_pool": pool, "primary_wal_senders": streams}
