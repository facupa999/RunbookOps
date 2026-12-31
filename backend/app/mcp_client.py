from __future__ import annotations

import json
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


def _parse_tool_result(result: Any) -> Any:
    """Extract structured JSON or text payload from an MCP CallToolResult."""
    if getattr(result, "is_error", False) or getattr(result, "isError", False):
        text_parts = [getattr(item, "text", str(item)) for item in getattr(result, "content", [])]
        raise RuntimeError(f"MCP tool error: {' '.join(text_parts)}")

    structured = getattr(result, "structured_content", None) or getattr(
        result, "structuredContent", None
    )
    if structured is not None:
        return structured.get("result", structured)

    contents = getattr(result, "content", [])
    if not contents:
        return None
    texts = [getattr(item, "text", "") for item in contents if getattr(item, "text", None)]
    if len(texts) == 1:
        try:
            return json.loads(texts[0])
        except json.JSONDecodeError:
            return texts[0]
    parsed = []
    for text in texts:
        try:
            parsed.append(json.loads(text))
        except json.JSONDecodeError:
            parsed.append(text)
    return parsed


class RunbookOpsMCPClient:
    """Async client for calling RunbookOps MCP Server over Streamable HTTP."""

    def __init__(self, server_url: str) -> None:
        self.server_url = server_url

    async def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        async with streamable_http_client(self.server_url) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                result = await session.call_tool(tool_name, arguments=arguments)
        # Outside the sessions, so a tool error is not wrapped in their ExceptionGroup.
        return _parse_tool_result(result)

    async def list_tools(self) -> list[str]:
        async with streamable_http_client(self.server_url) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                tools_resp = await session.list_tools()
                return [tool.name for tool in tools_resp.tools]

    async def get_service_health(self, service_name: str) -> dict[str, Any]:
        return await self.call_tool("get_service_health", {"service_name": service_name})

    async def list_recent_deploys(
        self, service_name: str, limit: int = 5
    ) -> list[dict[str, Any]]:
        return await self.call_tool(
            "list_recent_deploys", {"service_name": service_name, "limit": limit}
        )

    async def query_error_logs(
        self, service_name: str, level: str = "ERROR", limit: int = 10
    ) -> list[dict[str, Any]]:
        return await self.call_tool(
            "query_error_logs", {"service_name": service_name, "level": level, "limit": limit}
        )

    async def execute_remediation(
        self,
        thread_id: str,
        service_name: str,
        action_type: str,
        parameters: dict[str, Any],
        approval_token: str,
        decision: str = "approved",
        approver_note: str | None = None,
    ) -> dict[str, Any]:
        return await self.call_tool(
            "execute_remediation",
            {
                "thread_id": thread_id,
                "service_name": service_name,
                "action_type": action_type,
                "parameters": parameters,
                "approval_token": approval_token,
                "decision": decision,
                "approver_note": approver_note,
            },
        )
