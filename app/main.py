import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request

from app.db import health_check_loop, primary, read_nodes
from app.models import Base
from app.routers import health, products, sellers


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with primary.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    checker = asyncio.create_task(health_check_loop())
    yield

    checker.cancel()
    await asyncio.gather(*(n.engine.dispose() for n in read_nodes))


app = FastAPI(title="E-commerce System Design Lab", lifespan=lifespan)


@app.middleware("http")
async def add_db_node_header(request: Request, call_next):
    response = await call_next(request)
    node = getattr(request.state, "db_node", None)
    if node:
        response.headers["X-DB-Node"] = node
    return response


app.include_router(sellers.router)
app.include_router(products.router)
app.include_router(health.router)


@app.get("/")
async def root():
    return {"service": "ecommerce-sysdesign", "docs": "/docs"}
