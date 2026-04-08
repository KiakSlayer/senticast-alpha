from contextlib import asynccontextmanager

from fastapi import FastAPI

from config import get_settings
from db.timescale import get_pool, close_pool
from db.mongo import get_client, close_client

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup — establish connection pools before serving requests
    await get_pool()
    get_client()
    yield
    # Shutdown — close connections cleanly
    await close_pool()
    await close_client()


app = FastAPI(
    title="Senticast API",
    version="1.0.0",
    description="Sentiment intelligence scoring engine — Phase 1",
    lifespan=lifespan,
)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "phase": "1", "environment": settings.environment}


# Route modules are registered here as they are built in later workstreams:
# from api.routes import sentiment, history, related
# app.include_router(sentiment.router, prefix="/v1")
# app.include_router(history.router, prefix="/v1")
# app.include_router(related.router, prefix="/v1")
