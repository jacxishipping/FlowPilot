"""FastAPI application factory wiring S3, KMS, EventBus, Temporal, Stripe, and OTLP."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from flowpilot import (
    MarketplaceSubmissionPipeline,
    NodeRegistry,
    PackageTrustPolicy,
    generate_signing_keypair,
)
from flowpilot_agents import (
    AgentToolGateway,
    register_builtin_agent_tools,
)
from flowpilot_api.advanced_routes import advanced_router
from flowpilot_api.billing_service import StripeBillingClient
from flowpilot_api.config import Settings
from flowpilot_api.db.models import MarketplacePackageModel
from flowpilot_api.db.session import init_schema
from flowpilot_api.enterprise_routes import enterprise_router
from flowpilot_api.execution_runtime import (
    FIRST_PARTY_MANIFESTS,
    build_execution_runtime,
)
from flowpilot_api.execution_runtime import (
    build_full_node_registry as _build_full_node_registry,
)
from flowpilot_api.extras_routes import extras_router
from flowpilot_api.final_routes import final_router
from flowpilot_api.operations_routes import operations_router
from flowpilot_api.parity_routes import parity_router
from flowpilot_api.platform_routes import platform_router
from flowpilot_api.routes import router as v1_router
from flowpilot_api.temporal_dispatch import TemporalDispatchClient
from flowpilot_engine import InMemoryDeadLetterQueue
from flowpilot_nodes_core import ModelProvider
from flowpilot_observability import MetricsRegistry, OtlpConfig, configure_otlp_tracing


def build_full_node_registry(
    *,
    services: dict[str, Any] | None = None,
    plugin_allowlist: tuple[str, ...] | list[str] = (),
) -> NodeRegistry:
    """Compatibility export for CLI and other callers of the canonical registry builder."""
    return _build_full_node_registry(services=services, plugin_allowlist=plugin_allowlist)


def create_app(
    settings: Settings | None = None,
    *,
    registry: NodeRegistry | None = None,
    http_transport: httpx.AsyncBaseTransport | None = None,
    oauth_http_transport: httpx.AsyncBaseTransport | None = None,
    s3_transport: httpx.AsyncBaseTransport | None = None,
    stripe_transport: httpx.AsyncBaseTransport | None = None,
    temporal_client: Any | None = None,
    services: dict[str, Any] | None = None,
    agent_model_provider: ModelProvider | None = None,
    tool_gateway: AgentToolGateway | None = None,
) -> FastAPI:
    cfg = settings or Settings()
    configure_otlp_tracing(
        OtlpConfig(
            service_name="flowpilot-api",
            otlp_endpoint=cfg.otlp_endpoint,
            enabled=cfg.otlp_enabled,
        )
    )

    runtime = build_execution_runtime(
        cfg,
        registry=registry,
        http_transport=http_transport,
        s3_transport=s3_transport,
        services=services,
        agent_model_provider=agent_model_provider,
    )
    node_registry = runtime.registry
    db_engine = runtime.db_engine
    session_factory = runtime.session_factory
    cipher = runtime.cipher
    event_bus = runtime.event_bus
    dlq = InMemoryDeadLetterQueue()
    exec_store = runtime.execution_store
    event_sink = runtime.event_sink
    cred_resolver = runtime.credential_resolver
    artifact_store = runtime.artifact_store
    workflow_engine = runtime.engine
    metrics = MetricsRegistry()
    billing_client = StripeBillingClient(api_key=cfg.stripe_api_key, transport=stripe_transport)
    temporal_dispatch = TemporalDispatchClient(
        address=cfg.temporal_address,
        namespace=cfg.temporal_namespace,
        client=temporal_client,
    )
    if cfg.execution_mode == "temporal":
        workflow_engine.set_service("node_activity_dispatcher", temporal_dispatch)
    priv_key, pub_key = generate_signing_keypair()
    marketplace_pipeline = MarketplaceSubmissionPipeline(
        trust_policy=PackageTrustPolicy(trusted_public_keys=[pub_key]),
        signing_private_key_b64=priv_key,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if cfg.auto_create_tables or cfg.database_url.startswith("sqlite"):
            await init_schema(db_engine)
        async with session_factory() as session:
            for manifest in FIRST_PARTY_MANIFESTS:
                existing = (
                    await session.execute(
                        select(MarketplacePackageModel).where(
                            MarketplacePackageModel.package_name == manifest.package_name
                        )
                    )
                ).scalar_one_or_none()
                if existing is None:
                    session.add(
                        MarketplacePackageModel(
                            package_name=manifest.package_name,
                            package_version=manifest.package_version,
                            publisher="FlowPilot",
                            first_party=True,
                            manifest=manifest.model_dump(mode="json"),
                        )
                    )
            await session.commit()
        yield
        await db_engine.dispose()

    app = FastAPI(
        title="FlowPilot API",
        version="0.1.0",
        description="Multi-tenant workflow automation and bounded AI agent SaaS API",
        lifespan=lifespan,
    )

    app.state.settings = cfg
    app.state.db_engine = db_engine
    app.state.session_factory = session_factory
    app.state.registry = node_registry
    app.state.cipher = cipher
    app.state.execution_store = exec_store
    app.state.event_sink = event_sink
    app.state.event_bus = event_bus
    app.state.dlq = dlq
    app.state.credential_resolver = cred_resolver
    app.state.engine = workflow_engine
    app.state.artifact_store = artifact_store
    app.state.metrics = metrics
    app.state.billing_client = billing_client
    app.state.temporal_dispatch = temporal_dispatch
    app.state.marketplace_pipeline = marketplace_pipeline
    app.state.oauth_http_transport = oauth_http_transport
    app.state.agent_model_provider = runtime.model_provider
    resolved_tool_gateway = tool_gateway or AgentToolGateway()
    register_builtin_agent_tools(resolved_tool_gateway, http_transport=http_transport)
    app.state.tool_gateway = resolved_tool_gateway
    app.state.data_table_service = runtime.data_table_service
    app.state.knowledge_search_service = runtime.knowledge_search_service
    app.state.memory_store = runtime.memory_store

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list(),
        allow_origin_regex=cfg.cors_origin_regex,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next: Any) -> Any:
        req_id = request.headers.get("x-request-id") or str(uuid4())
        request.state.request_id = req_id
        response = await call_next(request)
        response.headers["X-Request-Id"] = req_id
        metrics.inc(
            "flowpilot_http_requests_total",
            method=request.method,
            status=str(response.status_code),
        )
        return response

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        req_id = getattr(request.state, "request_id", str(uuid4()))
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": f"HTTP_{exc.status_code}",
                    "message": exc.detail if isinstance(exc.detail, str) else "Request failed",
                    "details": exc.detail if not isinstance(exc.detail, str) else {},
                    "request_id": req_id,
                }
            },
            headers={"X-Request-Id": req_id},
        )

    def health_payload(status: str) -> dict[str, str]:
        return {
            "status": status,
            "environment": cfg.environment,
            "execution_mode": cfg.execution_mode,
        }

    @app.api_route("/health", methods=["GET", "HEAD"])
    @app.get("/health/live")
    async def liveness() -> dict[str, str]:
        return health_payload("ok")

    @app.get("/health/ready")
    async def readiness(request: Request, response: Response) -> dict[str, Any]:
        try:
            async with request.app.state.db_engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        except SQLAlchemyError:
            response.status_code = 503
            return {**health_payload("not_ready"), "checks": {"database": "failed"}}
        return {**health_payload("ready"), "checks": {"database": "ok"}}

    app.include_router(final_router)
    app.include_router(parity_router)
    app.include_router(advanced_router)
    app.include_router(enterprise_router)
    app.include_router(operations_router)
    app.include_router(platform_router)
    app.include_router(v1_router)
    app.include_router(extras_router)
    return app


app = create_app()
