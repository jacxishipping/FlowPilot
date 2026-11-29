"""Shared workflow execution runtime construction for API and worker processes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from flowpilot import (
    NodePackageManifest,
    NodeRegistry,
)
from flowpilot_agents import (
    AnthropicModelProvider,
    GeminiModelProvider,
    MultiModelProvider,
    OllamaModelProvider,
    OpenAIModelProvider,
    SqlAlchemyVectorMemoryStore,
)
from flowpilot_api.config import Settings
from flowpilot_api.db.session import create_engine_and_sessionmaker
from flowpilot_api.db.stores import (
    SqlAlchemyCredentialResolver,
    SqlAlchemyEventSink,
    SqlAlchemyExecutionStore,
)
from flowpilot_api.parity_routes import build_data_table_service, build_knowledge_search_service
from flowpilot_credentials import EnvelopeCipher, LocalMasterKeyProvider
from flowpilot_engine import (
    InMemoryArtifactStore,
    InMemoryEventBus,
    PayloadManager,
    S3ArtifactStore,
    WorkflowExecutionEngine,
)
from flowpilot_nodes_connectors import CONNECTORS_PACKAGE_MANIFEST, register_connector_nodes
from flowpilot_nodes_core import (
    CORE_PACKAGE_MANIFEST,
    JavaScriptCodeNode,
    ModelProvider,
    create_default_registry,
)
from flowpilot_nodes_database import DATABASE_PACKAGE_MANIFEST, register_database_nodes
from flowpilot_nodes_email import EMAIL_PACKAGE_MANIFEST, register_email_nodes
from flowpilot_nodes_slack import SLACK_PACKAGE_MANIFEST, register_slack_nodes
from flowpilot_worker_browser import BrowserAutomationNode
from flowpilot_worker_code import PythonSandboxNode


def build_full_node_registry(
    *,
    services: dict[str, Any] | None = None,
    plugin_allowlist: tuple[str, ...] | list[str] = (),
) -> NodeRegistry:
    """Build the same built-in registry for API and worker execution processes."""
    reg = create_default_registry()
    register_email_nodes(reg)
    register_slack_nodes(reg)
    register_database_nodes(reg)
    register_connector_nodes(reg)
    configured_services = services or {}
    if "python_sandbox" in configured_services:
        reg.register(PythonSandboxNode)
    if "javascript_sandbox" in configured_services:
        reg.register(JavaScriptCodeNode)
    if "browser_driver" in configured_services:
        reg.register(BrowserAutomationNode)
    reg.load_entry_points(allowlist=plugin_allowlist)
    return reg


def _build_default_model_provider(cfg: Settings) -> ModelProvider | None:
    providers: dict[str, Any] = {}
    if cfg.openai_api_key:
        providers["openai"] = OpenAIModelProvider(api_key=cfg.openai_api_key)
    if cfg.anthropic_api_key:
        providers["anthropic"] = AnthropicModelProvider(api_key=cfg.anthropic_api_key)
    if cfg.gemini_api_key:
        providers["gemini"] = GeminiModelProvider(api_key=cfg.gemini_api_key)
    if cfg.ollama_base_url:
        providers["ollama"] = OllamaModelProvider(base_url=cfg.ollama_base_url)
    return MultiModelProvider(providers) if providers else None


@dataclass(slots=True)
class ExecutionRuntime:
    db_engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    registry: NodeRegistry
    cipher: EnvelopeCipher
    event_bus: InMemoryEventBus
    execution_store: SqlAlchemyExecutionStore
    event_sink: SqlAlchemyEventSink
    credential_resolver: SqlAlchemyCredentialResolver
    artifact_store: Any
    payload_manager: PayloadManager
    model_provider: ModelProvider | None
    memory_store: SqlAlchemyVectorMemoryStore
    data_table_service: Any
    knowledge_search_service: Any
    services: dict[str, Any]
    engine: WorkflowExecutionEngine


def build_execution_runtime(
    cfg: Settings,
    *,
    registry: NodeRegistry | None = None,
    http_transport: httpx.AsyncBaseTransport | None = None,
    s3_transport: httpx.AsyncBaseTransport | None = None,
    services: dict[str, Any] | None = None,
    agent_model_provider: ModelProvider | None = None,
) -> ExecutionRuntime:
    """Construct database-backed stores, node services, and the canonical engine."""
    registry_services = dict(services or {})
    if cfg.enable_python_nodes and (
        cfg.execution_mode == "temporal" or "python_sandbox" in registry_services
    ):
        registry_services.setdefault("python_sandbox", None)
    if cfg.enable_browser_nodes and (
        cfg.execution_mode == "temporal" or "browser_driver" in registry_services
    ):
        registry_services.setdefault("browser_driver", None)
    node_registry = registry or build_full_node_registry(
        services=registry_services,
        plugin_allowlist=cfg.node_plugin_allowlist,
    )
    db_engine, session_factory = create_engine_and_sessionmaker(cfg.database_url)
    cipher = EnvelopeCipher(
        LocalMasterKeyProvider(active_key_id=cfg.active_key_id, master_secret=cfg.master_key)
    )
    event_bus = InMemoryEventBus()
    execution_store = SqlAlchemyExecutionStore(session_factory)
    event_sink = SqlAlchemyEventSink(session_factory, event_bus=event_bus)
    credential_resolver = SqlAlchemyCredentialResolver(session_factory, cipher)
    artifact_store = (
        S3ArtifactStore(
            endpoint_url=cfg.s3_endpoint_url,
            bucket=cfg.s3_bucket,
            access_key=cfg.s3_access_key,
            secret_key=cfg.s3_secret_key,
            transport=s3_transport,
        )
        if cfg.use_s3_artifacts
        else InMemoryArtifactStore()
    )
    payload_manager = PayloadManager(artifact_store=artifact_store)
    model_provider = agent_model_provider or _build_default_model_provider(cfg)

    engine_services = dict(services or {})
    if model_provider is not None:
        engine_services.setdefault("model_provider", model_provider)
    data_table_service = build_data_table_service(session_factory)
    knowledge_search_service = build_knowledge_search_service(session_factory)
    engine_services.setdefault("data_table_service", data_table_service)
    engine_services.setdefault("knowledge_search", knowledge_search_service)

    engine = WorkflowExecutionEngine(
        registry=node_registry,
        store=execution_store,
        event_sink=event_sink,
        payload_manager=payload_manager,
        credential_resolver=credential_resolver,
        http_transport=http_transport,
        allow_private_networks=cfg.allow_private_networks,
        services=engine_services,
    )
    return ExecutionRuntime(
        db_engine=db_engine,
        session_factory=session_factory,
        registry=node_registry,
        cipher=cipher,
        event_bus=event_bus,
        execution_store=execution_store,
        event_sink=event_sink,
        credential_resolver=credential_resolver,
        artifact_store=artifact_store,
        payload_manager=payload_manager,
        model_provider=model_provider,
        memory_store=SqlAlchemyVectorMemoryStore(session_factory),
        data_table_service=data_table_service,
        knowledge_search_service=knowledge_search_service,
        services=engine_services,
        engine=engine,
    )


FIRST_PARTY_MANIFESTS: tuple[NodePackageManifest, ...] = (
    CORE_PACKAGE_MANIFEST,
    EMAIL_PACKAGE_MANIFEST,
    SLACK_PACKAGE_MANIFEST,
    DATABASE_PACKAGE_MANIFEST,
    CONNECTORS_PACKAGE_MANIFEST,
)
