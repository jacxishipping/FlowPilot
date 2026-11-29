"""Tests for flowpilot Node SDK, SSRF protections, credential isolation, and redaction."""

from __future__ import annotations

import json
from typing import Any, ClassVar
from uuid import uuid4

import httpx
import pytest

from flowpilot import (
    REDACTED_PLACEHOLDER,
    BaseNode,
    ControlledHttpClient,
    CredentialError,
    EmptyConfig,
    ExecutionContext,
    InMemoryCredentialResolver,
    NodeMetadata,
    NodeRegistry,
    NodeResult,
    NodeTestHarness,
    SecretValue,
    SecurityPolicyError,
    validate_outbound_url,
)
from flowpilot_nodes_core import CORE_PACKAGE_MANIFEST, create_default_registry
from flowpilot_nodes_core.mcp import McpListToolsNode, McpToolCallNode


class _SecretEchoNode(BaseNode[EmptyConfig, Any]):
    metadata: ClassVar[NodeMetadata] = NodeMetadata(
        type="test.secret_echo",
        name="Secret Echo",
    )
    config_model: ClassVar[type[EmptyConfig]] = EmptyConfig

    async def execute(self, config: EmptyConfig, ctx: ExecutionContext) -> NodeResult:
        cred = await ctx.get_credential("api")
        token = cred.get_secret("token")
        ctx.log("INFO", f"Using token {token} to call service", raw_token=token)
        return NodeResult(output={"ok": True})


@pytest.mark.asyncio
async def test_credential_isolation_and_log_redaction() -> None:
    org_a = uuid4()
    org_b = uuid4()
    resolver = InMemoryCredentialResolver()
    secret_val = "super-secret-api-token-987654"
    cred_id = resolver.add(
        organization_id=org_a,
        credential_type="api_key",
        secrets={"token": secret_val},
    )

    # SecretValue never prints raw secret
    sv = SecretValue(secret_val)
    assert secret_val not in str(sv)
    assert secret_val not in repr(sv)

    # Same tenant succeeds and logs are automatically redacted
    harness_a = NodeTestHarness(organization_id=org_a, credential_resolver=resolver)
    run_res = await harness_a.run(_SecretEchoNode(), credential_bindings={"api": cred_id})
    assert run_res.result.output == {"ok": True}
    assert len(run_res.logs) == 1
    assert secret_val not in run_res.logs[0].message
    assert REDACTED_PLACEHOLDER in run_res.logs[0].message
    assert run_res.logs[0].fields["raw_token"] == REDACTED_PLACEHOLDER

    # Different tenant is blocked by tenant isolation
    harness_b = NodeTestHarness(organization_id=org_b, credential_resolver=resolver)
    with pytest.raises(CredentialError, match="not accessible"):
        await harness_b.run(_SecretEchoNode(), credential_bindings={"api": cred_id})


@pytest.mark.asyncio
async def test_http_client_ssrf_domain_redirect_and_size_protections() -> None:
    # Block localhost, loopback, cloud metadata, private RFC1918, and non-http schemes
    for blocked_url in [
        "http://127.0.0.1:8080/admin",
        "http://localhost/internal",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/secret",
        "http://192.168.1.1/router",
        "file:///etc/passwd",
        "ftp://example.com/file",
    ]:
        with pytest.raises(SecurityPolicyError):
            validate_outbound_url(blocked_url, resolve_dns=False)

    # Domain allowlist check
    validate_outbound_url(
        "https://api.stripe.com/v1/charges",
        allowed_domains=["stripe.com"],
        resolve_dns=False,
    )
    with pytest.raises(SecurityPolicyError, match="allowed_domains"):
        validate_outbound_url(
            "https://evil.example.com/steal",
            allowed_domains=["stripe.com"],
            resolve_dns=False,
        )

    # Redirect SSRF hop protection: 302 from public host -> cloud metadata IP must be blocked!
    def _redirect_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            302,
            headers={"Location": "http://169.254.169.254/latest/meta-data/"},
        )

    client = ControlledHttpClient(transport=httpx.MockTransport(_redirect_handler))
    with pytest.raises(SecurityPolicyError):
        await client.request("GET", "https://public.example.com/redirect")

    # Max response bytes protection
    def _large_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="x" * 2048)

    small_cap_client = ControlledHttpClient(
        max_response_bytes=512,
        transport=httpx.MockTransport(_large_handler),
    )
    with pytest.raises(SecurityPolicyError, match="exceeds limit"):
        await small_cap_client.request("GET", "https://public.example.com/big")


def test_registry_catalog_and_core_manifest() -> None:
    registry = create_default_registry()
    catalog = registry.export_catalog()
    assert len(catalog) == 27
    types = {entry["metadata"]["type"] for entry in catalog}
    assert "core.manual_trigger" in types
    assert "core.http_request" in types
    assert "core.human_approval" in types
    assert "core.bounded_agent" in types
    assert "core.subworkflow" in types
    assert "core.webhook_response" in types
    assert "core.mcp_list_tools" in types
    assert "core.mcp_tool_call" in types
    assert "core.switch" in types
    assert "core.js_code" not in types
    assert "core.data_table" in types
    assert "core.knowledge_search" in types
    assert CORE_PACKAGE_MANIFEST.first_party is True
    assert set(CORE_PACKAGE_MANIFEST.entrypoints.keys()) == types


def test_registry_loads_only_allowlisted_plugin_entry_points(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class PluginEntryPoint:
        name = "sample_plugin"

        def load(self) -> Any:
            return lambda registry: registry.register(_SecretEchoNode)

    class EntryPointCollection:
        def select(self, *, group: str) -> list[PluginEntryPoint]:
            assert group == "flowpilot.nodes"
            return [PluginEntryPoint()]

    monkeypatch.setattr("flowpilot.node.entry_points", lambda: EntryPointCollection())
    registry = NodeRegistry()
    assert registry.load_entry_points() == []
    assert registry.list_types() == []
    assert registry.load_entry_points(allowlist=["sample_plugin"]) == ["sample_plugin"]
    assert registry.get("test.secret_echo") is _SecretEchoNode


@pytest.mark.asyncio
async def test_generic_mcp_nodes_discover_and_call_remote_tools() -> None:
    organization_id = uuid4()
    credential_resolver = InMemoryCredentialResolver()
    credential_id = credential_resolver.add(
        organization_id=organization_id,
        credential_type="http_auth",
        secrets={"token": "mcp-test-token"},
    )
    observed_methods: list[str] = []

    def _mcp_transport(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        observed_methods.append(payload["method"])
        assert request.headers["authorization"] == "Bearer mcp-test-token"
        assert request.headers["mcp-protocol-version"] == "2026-07-28"
        assert request.headers["mcp-method"] == payload["method"]
        assert payload["params"]["_meta"][
            "io.modelcontextprotocol/protocolVersion"
        ] == "2026-07-28"
        result: dict[str, Any]
        if payload["method"] == "server/discover":
            result = {
                "supportedVersions": ["2025-11-25", "2026-07-28"],
                "capabilities": {"tools": {}},
            }
        elif payload["method"] == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "lookup_customer",
                        "description": "Find a customer by email",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"email": {"type": "string"}},
                        },
                    }
                ]
            }
        elif payload["method"] == "tools/call":
            assert request.headers["mcp-name"] == "lookup_customer"
            assert payload["params"]["name"] == "lookup_customer"
            assert payload["params"]["arguments"] == {"email": "dev@example.test"}
            result = {"content": [{"type": "text", "text": "customer-42"}]}
        else:
            return httpx.Response(400)
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": payload["id"], "result": result},
        )

    harness = NodeTestHarness(
        organization_id=organization_id,
        credential_resolver=credential_resolver,
        http_transport=httpx.MockTransport(_mcp_transport),
    )
    node_config = {
        "endpoint_url": "https://mcp.example.test/rpc",
    }
    discovered = await harness.run(
        McpListToolsNode(),
        node_config,
        credential_bindings={"auth": credential_id},
    )
    assert discovered.result.output["tools"][0]["name"] == "lookup_customer"

    called = await harness.run(
        McpToolCallNode(),
        {
            **node_config,
            "tool_name": "lookup_customer",
            "arguments": {"email": "dev@example.test"},
        },
        credential_bindings={"auth": credential_id},
    )
    assert called.result.output["content"][0]["text"] == "customer-42"
    assert observed_methods == [
        "server/discover",
        "tools/list",
        "server/discover",
        "tools/call",
    ]


@pytest.mark.asyncio
async def test_mcp_nodes_fall_back_to_legacy_handshake_and_parse_sse() -> None:
    organization_id = uuid4()
    methods: list[str] = []

    def _legacy_transport(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        method = payload["method"]
        methods.append(method)
        if method == "server/discover":
            return httpx.Response(404)
        if method == "initialize":
            assert "mcp-protocol-version" not in request.headers
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {"protocolVersion": "2025-11-25"},
                },
                headers={"Mcp-Session-Id": "legacy-session"},
            )
        assert request.headers["mcp-protocol-version"] == "2025-11-25"
        assert request.headers["mcp-session-id"] == "legacy-session"
        if method == "notifications/initialized":
            return httpx.Response(202)
        assert method == "tools/list"
        return httpx.Response(
            200,
            text=(
                'event: message\ndata: '
                '{"jsonrpc":"2.0","id":3,"result":{"tools":[{"name":"legacy_tool"}]}}\n\n'
            ),
            headers={"Content-Type": "text/event-stream"},
        )

    harness = NodeTestHarness(
        organization_id=organization_id,
        http_transport=httpx.MockTransport(_legacy_transport),
    )
    result = await harness.run(
        McpListToolsNode(),
        {"endpoint_url": "https://legacy-mcp.example.test/rpc"},
    )
    assert result.result.output["tools"] == [{"name": "legacy_tool"}]
    assert methods == [
        "server/discover",
        "initialize",
        "notifications/initialized",
        "tools/list",
    ]
