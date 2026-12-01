"""
Database layer: one write node, N read nodes, round-robin read routing.

  writes -> primary only
  reads  -> round robin over [primary, replica1..replica4] that are healthy
"""
import asyncio
import itertools
import logging

from fastapi import Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings

log = logging.getLogger("db")


class Node:
    def __init__(self, name: str, port: int):
        self.name = name
        self.engine = create_async_engine(
            settings.url(port),
            pool_size=settings.pool_size,
            max_overflow=settings.max_overflow,
            pool_pre_ping=True,
            connect_args={"timeout": 3},
        )
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)
        self.healthy = True


primary = Node("primary", settings.primary_port)
replicas = [Node(f"replica{i}", p) for i, p in enumerate(settings.replica_ports, start=1)]
read_nodes: list[Node] = [primary, *replicas]

_counter = itertools.count()


def pick_read_node() -> Node:
    healthy = [n for n in read_nodes if n.healthy]
    if not healthy:
        return primary

    return healthy[next(_counter) % len(healthy)]


# ---- FastAPI dependencies -------------------------------------------------

async def get_write_db(request: Request):
    request.state.db_node = primary.name
    async with primary.session_factory() as session:
        yield session


async def get_read_db(request: Request):
    node = pick_read_node()
    request.state.db_node = node.name
    async with node.session_factory() as session:
        yield session


# ---- Health checking ------------------------------------------------------

async def _ping(node: Node) -> None:
    try:
        async with node.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        ok = True
    except Exception:
        ok = False
    if ok != node.healthy:
        log.warning(
            "node %s is now %s",
            node.name,
            "UP (back in rotation)" if ok else "DOWN (removed from rotation)",
        )
    node.healthy = ok


async def health_check_loop() -> None:
    while True:
        await asyncio.gather(*(_ping(n) for n in read_nodes))
        await asyncio.sleep(settings.health_check_interval)
