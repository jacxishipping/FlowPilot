"""Runtime configuration for FlowPilot FastAPI service."""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, model_validator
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
    enable_python_nodes: bool = False
    enable_browser_nodes: bool = False
    node_plugin_allowlist: list[str] = Field(default_factory=list)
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

    @model_validator(mode="after")
    def validate_production_settings(self) -> Settings:
        """Reject unsafe development defaults and transport settings in production."""
        if self.environment.lower() not in {"production", "prod"}:
            return self

        secrets = {
            "FLOWPILOT_MASTER_KEY": self.master_key,
            "FLOWPILOT_SESSION_SECRET": self.session_secret,
            "FLOWPILOT_WEBHOOK_SIGNING_SECRET": self.webhook_signing_secret,
            "FLOWPILOT_STRIPE_WEBHOOK_SECRET": self.stripe_webhook_secret,
        }
        development_secrets = {
            "flowpilot-dev-only-insecure-master-key-change-me",
            "flowpilot-dev-session-secret-change-me",
            "flowpilot-dev-webhook-secret-change-me",
            "whsec_flowpilot_dev_change_me",
        }
        weak = [
            name
            for name, value in secrets.items()
            if len(value.encode("utf-8")) < 32
            or value in development_secrets
            or re.search(r"change[-_ ]?me|replace[-_ ]?with|dev[-_ ]only|insecure", value, re.I)
        ]
        if weak:
            raise ValueError(
                "Production secrets must be at least 32 bytes: " + ", ".join(weak)
            )

        parsed_database_url = urlsplit(self.database_url)
        if (
            parsed_database_url.scheme not in {"postgres", "postgresql", "postgresql+asyncpg"}
            or parsed_database_url.hostname is None
        ):
            raise ValueError("Production requires a PostgreSQL database URL.")
        if self.auto_create_tables:
            raise ValueError("FLOWPILOT_AUTO_CREATE_TABLES must be false in production.")
        if self.allow_private_networks:
            raise ValueError("FLOWPILOT_ALLOW_PRIVATE_NETWORKS must be false in production.")

        origins = self.cors_origin_list()
        if not origins or any(
            urlsplit(origin).scheme != "https"
            or not urlsplit(origin).netloc
            or urlsplit(origin).path
            or urlsplit(origin).query
            or urlsplit(origin).fragment
            for origin in origins
        ):
            raise ValueError("Production CORS origins must be explicit HTTPS origins.")
        if self.cors_origin_regex:
            regex = self.cors_origin_regex
            if not regex.startswith("^https://") or not regex.endswith("$"):
                raise ValueError("Production CORS origin regex must be anchored to HTTPS.")
            if re.search(r"\.\*|\.\+", regex):
                raise ValueError("Production CORS origin regex cannot contain broad wildcards.")
            try:
                re.compile(regex)
            except re.error as exc:
                raise ValueError("Production CORS origin regex is invalid.") from exc
        return self


def normalize_async_database_url(url: str) -> str:
    """Convert standard postgres:// or postgresql:// URLs (e.g. Render) to postgresql+asyncpg://."""
    if url.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://") :]
    elif url.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]
    if url.startswith("postgresql+asyncpg://") and "sslmode=" in url:
        url = url.replace("sslmode=", "ssl=")
    return url
