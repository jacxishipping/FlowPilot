"""Generic MCP client nodes for connecting workflows to remote MCP servers."""

from __future__ import annotations

import json
from typing import Any, ClassVar, Literal

from pydantic import Field

from flowpilot import (
    BaseNode,
    CredentialRequirement,
    ExecutionContext,
    NodeConfigModel,
    NodeMetadata,
    NodeResult,
    NonRetryableNodeError,
    RetryableNodeError,
)
from flowpilot_schema import NodeKind, RiskLevel, SideEffectPolicy, WorkerPool

MCP_MODERN_PROTOCOL_VERSION = "2026-07-28"
MCP_LEGACY_PROTOCOL_VERSION = "2025-11-25"
MCP_LEGACY_PROTOCOL_VERSIONS = frozenset(
    {"2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"}
)
_MCP_CREDENTIAL = CredentialRequirement(
    slot="auth",
    credential_type="http_auth",
    required=False,
    description="Optional Bearer token or API key for the MCP server.",
)


class McpServerConfig(NodeConfigModel):
    endpoint_url: str = Field(..., min_length=8, max_length=4096)
    auth_header_name: str = Field(default="Authorization", min_length=1, max_length=128)
    auth_scheme: Literal["Bearer", "", "none"] = "Bearer"


class McpToolCallConfig(McpServerConfig):
    tool_name: str = Field(..., min_length=1, max_length=256)
    arguments: dict[str, Any] = Field(default_factory=dict)


def _decode_rpc_response(body_json: Any, body_text: str) -> dict[str, Any]:
    if isinstance(body_json, dict):
        return body_json
    # Streamable HTTP MCP servers may return a JSON-RPC response as an SSE event.
    for line in body_text.splitlines():
        if line.startswith("data:"):
            try:
                parsed = json.loads(line[5:].strip())
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed
    if body_text:
        try:
            parsed = json.loads(body_text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            return parsed
    return {}


async def _request_rpc(
    ctx: ExecutionContext,
    *,
    endpoint_url: str,
    headers: dict[str, str],
    request_id: int | None,
    method: str,
    params: dict[str, Any] | None = None,
    session_id: str | None = None,
    protocol_version: str | None = None,
) -> tuple[dict[str, Any], str | None]:
    request_headers = {
        **headers,
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if session_id:
        request_headers["Mcp-Session-Id"] = session_id
    if protocol_version:
        request_headers["MCP-Protocol-Version"] = protocol_version
    rpc_params = dict(params or {})
    if protocol_version == MCP_MODERN_PROTOCOL_VERSION:
        rpc_params["_meta"] = {
            "io.modelcontextprotocol/protocolVersion": protocol_version,
            "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": {"name": "FlowPilot", "version": "0.1.0"},
        }
        request_headers["Mcp-Method"] = method
        if method == "tools/call":
            request_headers["Mcp-Name"] = str(rpc_params.get("name", ""))
    payload: dict[str, Any] = {
        "jsonrpc": "2.0",
        "method": method,
        "params": rpc_params,
    }
    if request_id is not None:
        payload["id"] = request_id

    response = await ctx.http.request(
        "POST",
        endpoint_url,
        headers=request_headers,
        json_body=payload,
    )
    if response.status_code >= 500 or response.status_code == 429:
        raise RetryableNodeError(
            f"MCP server returned HTTP {response.status_code} for '{method}'.",
            code="MCP_HTTP_ERROR",
            details={"status_code": response.status_code},
        )
    if response.status_code >= 400:
        raise NonRetryableNodeError(
            f"MCP server returned HTTP {response.status_code} for '{method}'.",
            code="MCP_HTTP_ERROR",
            details={"status_code": response.status_code},
        )
    response_headers = {key.lower(): value for key, value in response.headers.items()}
    next_session = response_headers.get("mcp-session-id", session_id)
    return _decode_rpc_response(response.body_json, response.body_text), next_session


async def _initialize_mcp(
    ctx: ExecutionContext,
    config: McpServerConfig,
) -> tuple[dict[str, str], str | None, str]:
    headers: dict[str, str] = {}
    if ctx.has_credential("auth"):
        credential = await ctx.get_credential("auth")
        token_key = next(
            (key for key in ("token", "access_token", "api_key") if key in credential.secrets),
            None,
        )
        if token_key is None:
            raise NonRetryableNodeError(
                "MCP credential must contain a token, access_token, or api_key secret.",
                code="MCP_CREDENTIAL_INVALID",
            )
        token = credential.get_secret(token_key)
        if token_key == "api_key" and config.auth_header_name == "Authorization":
            headers["X-API-Key"] = token
        else:
            scheme = "" if config.auth_scheme == "none" else config.auth_scheme
            headers[config.auth_header_name] = f"{scheme} {token}".strip()

    discovery: dict[str, Any]
    try:
        discovery, _ = await _request_rpc(
            ctx,
            endpoint_url=config.endpoint_url,
            headers=headers,
            request_id=1,
            method="server/discover",
            protocol_version=MCP_MODERN_PROTOCOL_VERSION,
        )
    except NonRetryableNodeError as exc:
        if exc.code != "MCP_HTTP_ERROR" or exc.details.get("status_code") != 404:
            raise
        discovery = {"error": {"code": -32601}}

    discovery_result = discovery.get("result")
    if isinstance(discovery_result, dict):
        supported_versions = discovery_result.get("supportedVersions", [])
        if MCP_MODERN_PROTOCOL_VERSION in supported_versions:
            return headers, None, MCP_MODERN_PROTOCOL_VERSION
        if not MCP_LEGACY_PROTOCOL_VERSIONS.intersection(supported_versions):
            raise NonRetryableNodeError(
                "MCP server does not support a protocol version FlowPilot can use.",
                code="MCP_PROTOCOL_UNSUPPORTED",
            )
    elif (discovery.get("error") or {}).get("code") != -32601:
        raise NonRetryableNodeError(
            "MCP server returned an invalid discovery response.",
            code="MCP_DISCOVERY_FAILED",
        )

    initialized, session_id = await _request_rpc(
        ctx,
        endpoint_url=config.endpoint_url,
        headers=headers,
        request_id=2,
        method="initialize",
        params={
            "protocolVersion": MCP_LEGACY_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "FlowPilot", "version": "0.1.0"},
        },
    )
    if initialized.get("error"):
        raise NonRetryableNodeError(
            "MCP server rejected protocol initialization.", code="MCP_INITIALIZE_FAILED"
        )
    initialize_result = initialized.get("result")
    negotiated_version = (
        initialize_result.get("protocolVersion")
        if isinstance(initialize_result, dict)
        else MCP_LEGACY_PROTOCOL_VERSION
    )
    if negotiated_version not in MCP_LEGACY_PROTOCOL_VERSIONS:
        negotiated_version = MCP_LEGACY_PROTOCOL_VERSION
    await _request_rpc(
        ctx,
        endpoint_url=config.endpoint_url,
        headers=headers,
        request_id=None,
        method="notifications/initialized",
        session_id=session_id,
        protocol_version=negotiated_version,
    )
    return headers, session_id, negotiated_version


class McpListToolsNode(BaseNode[McpServerConfig, Any]):
    metadata: ClassVar[NodeMetadata] = NodeMetadata(
        type="core.mcp_list_tools",
        name="MCP: List Tools",
        description="Connects to a remote MCP server and returns its available tools.",
        category="mcp",
        kind=NodeKind.ACTION,
        worker_pool=WorkerPool.INTEGRATIONS,
        side_effect=SideEffectPolicy.NONE,
        risk_level=RiskLevel.LOW,
        credentials=(_MCP_CREDENTIAL,),
        required_permissions=("mcp.connect",),
    )
    config_model: ClassVar[type[McpServerConfig]] = McpServerConfig

    async def execute(self, config: McpServerConfig, ctx: ExecutionContext) -> NodeResult:
        headers, session_id, protocol_version = await _initialize_mcp(ctx, config)
        response, _ = await _request_rpc(
            ctx,
            endpoint_url=config.endpoint_url,
            headers=headers,
            request_id=2,
            method="tools/list",
            session_id=session_id,
            protocol_version=protocol_version,
        )
        if response.get("error"):
            raise NonRetryableNodeError(
                "MCP server failed to list tools.", code="MCP_TOOLS_LIST_FAILED"
            )
        result = response.get("result")
        tools = result.get("tools", []) if isinstance(result, dict) else []
        return NodeResult(output={"tools": tools if isinstance(tools, list) else []})


class McpToolCallNode(BaseNode[McpToolCallConfig, Any]):
    metadata: ClassVar[NodeMetadata] = NodeMetadata(
        type="core.mcp_tool_call",
        name="MCP: Call Tool",
        description="Calls any named tool exposed by a remote MCP server.",
        category="mcp",
        kind=NodeKind.ACTION,
        worker_pool=WorkerPool.INTEGRATIONS,
        side_effect=SideEffectPolicy.IRREVERSIBLE,
        risk_level=RiskLevel.HIGH,
        credentials=(_MCP_CREDENTIAL,),
        required_permissions=("mcp.connect", "mcp.call"),
    )
    config_model: ClassVar[type[McpToolCallConfig]] = McpToolCallConfig

    async def execute(self, config: McpToolCallConfig, ctx: ExecutionContext) -> NodeResult:
        headers, session_id, protocol_version = await _initialize_mcp(ctx, config)
        response, _ = await _request_rpc(
            ctx,
            endpoint_url=config.endpoint_url,
            headers=headers,
            request_id=2,
            method="tools/call",
            params={"name": config.tool_name, "arguments": config.arguments},
            session_id=session_id,
            protocol_version=protocol_version,
        )
        if response.get("error"):
            raise NonRetryableNodeError(
                f"MCP tool '{config.tool_name}' failed.", code="MCP_TOOL_CALL_FAILED"
            )
        result = response.get("result")
        if isinstance(result, dict) and result.get("isError"):
            raise NonRetryableNodeError(
                f"MCP tool '{config.tool_name}' returned an error.",
                code="MCP_TOOL_CALL_FAILED",
            )
        return NodeResult(output=result if isinstance(result, dict) else {"result": result})
