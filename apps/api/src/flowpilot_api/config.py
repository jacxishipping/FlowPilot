"""Runtime configuration for FlowPilot FastAPI service."""

from __future__ import annotations

from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FLOWPILOT_",
        env_file=".env",
        extra="ignore",
    )

    environment: str = "development"
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    database_url: str = (
        "postgresql+asyncpg://flowpilot_app:flowpilot-app-dev-only@localhost:5432/flowpilot"
    )
    redis_url: str = "redis://localhost:6379/0"
    temporal_address: str = "localhost:7233"
    temporal_namespace: str = "default"
    execution_mode: Literal["local", "temporal"] = "local"
    master_key: str = "flowpilot-dev-only-insecure-master-key-change-me"
    active_key_id: str = "local-v1"
    session_secret: str = "flowpilot-dev-session-secret-change-me"
    session_ttl_seconds: int = 86_400
    webhook_signing_secret: str = "flowpilot-dev-webhook-secret-change-me"
    stripe_webhook_secret: str = "whsec_flowpilot_dev_change_me"
    stripe_api_key: str = ""
    s3_endpoint_url: str = "http://localhost:9000"
    s3_bucket: str = "flowpilot-artifacts"
    s3_access_key: str = "flowpilot"
    s3_secret_key: str = "flowpilot-minio-dev"
    use_s3_artifacts: bool = False
    otlp_enabled: bool = False
    otlp_endpoint: str | None = None
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    gemini_api_key: str = ""
    ollama_base_url: str = ""
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    cors_origin_regex: str | None = None
    allow_private_networks: bool = False
    auto_create_tables: bool = False

    def cors_origin_list(self) -> list[str]:
        origins: list[str] = []
        for raw in self.cors_origins.split(","):
            item = raw.strip().rstrip("/")
            if not item:
                continue
            if not item.startswith(("http://", "https://")):
                item = f"https://{item}"
            origins.append(item)
        return origins


def normalize_async_database_url(url: str) -> str:
    """Convert standard postgres:// or postgresql:// URLs (e.g. Render) to postgresql+asyncpg://."""
    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]
    if url.startswith("postgresql+asyncpg://") and "sslmode=" in url:
        url = url.replace("sslmode=", "ssl=")
    return url
