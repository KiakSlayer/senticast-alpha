from contextlib import asynccontextmanager

from fastapi import FastAPI

from config import get_settings
from db.timescale import get_pool, close_pool
from db.mongo import get_client, close_client
from api.deps import close_redis, get_redis, load_assets, load_relationships
from api.routes import alerts, sentiment, related

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup — establish connection pools and load static fixtures.
    await get_pool()
    get_client()
    await get_redis()
    app.state.assets = load_assets()
    app.state.relationships = load_relationships()
    yield
    # Shutdown — close connections cleanly.
    await close_pool()
    await close_client()
    await close_redis()


app = FastAPI(
    title="Senticast API",
    version="1.0.0",
    description="Sentiment intelligence scoring engine — Phase 1",
    lifespan=lifespan,
)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "phase": "1", "environment": settings.environment}


# Phase 1 free-tier route modules.
app.include_router(sentiment.router, prefix="/v1")
app.include_router(related.router, prefix="/v1")
app.include_router(alerts.router, prefix="/v1")
