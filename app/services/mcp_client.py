"""MCP Client that connects to the local DateTime MCP Server over stdio."""
import asyncio
import json
from pathlib import Path
import sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER_SCRIPT = Path(__file__).resolve().parents[2] / "mcp_datetime_server.py"


async def _call_tool_async(tool_name: str, arguments: dict) -> dict:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_SCRIPT)],
    )
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(tool_name, arguments=arguments)
            texts = [
                getattr(block, "text", str(block))
                for block in (result.content or [])
            ]
            raw = "\n".join(texts).strip()
            try:
                return json.loads(raw)
            except Exception:
                return {"result": raw}


def call_datetime_mcp_tool(tool_name: str, arguments: dict | None = None) -> dict:
    """Synchronously invoke a tool on mcp_datetime_server.py via Model Context Protocol (stdio)."""
    return asyncio.run(_call_tool_async(tool_name, arguments or {}))
