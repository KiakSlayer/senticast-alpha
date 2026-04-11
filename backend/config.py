from functools import lru_cache
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # ── Databases ──────────────────────────────────────────────────────────
    timescale_dsn: str = "postgresql://senticast:senticast@timescaledb:5432/senticast"
    mongodb_uri: str = "mongodb://mongodb:27017"
    mongodb_db: str = "senticast"
    redis_url: str = "redis://redis:6379/0"

    # ── Vendor APIs ────────────────────────────────────────────────────────
    polygon_api_key: str = ""       # Polygon.io — OHLCV bars
    benzinga_api_key: str = ""      # Benzinga — news webhooks

    # ── NLP ────────────────────────────────────────────────────────────────
    finbert_model: str = "ProsusAI/finbert"
    finbert_confidence_threshold: float = 0.55  # discard below this
    spacy_model: str = "en_core_web_sm"

    # ── Dispatcher ─────────────────────────────────────────────────────────
    # MUST stay False until the E2E dry-run (synthetic shock → signed POST →
    # subscriber receipt) passes. Never set True in code — only via env var.
    # (CLAUDE.md rule 8)
    dispatch_enabled: bool = False

    # ── Service ────────────────────────────────────────────────────────────
    environment: str = "development"
    log_level: str = "INFO"

    model_config = {"env_file": "../.env", "case_sensitive": False}


@lru_cache
def get_settings() -> Settings:
    return Settings()
