"""Generic MCP client bridge reading Antigravity's mcp_config.json for JARVIS tools."""

from __future__ import annotations

import concurrent.futures
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

DEFAULT_MCP_CONFIG_PATH = Path.home() / ".gemini" / "config" / "mcp_config.json"


def _run_coro_sync(coro_factory: Any, timeout: float = 30.0) -> Any:
    """Run an async MCP operation reliably even if the caller thread already has an event loop."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(anyio.run, coro_factory)
        return fut.result(timeout=timeout)


def _format_tool_content(result: Any) -> Any:
    blocks = getattr(result, "content", None) or []
    texts: list[str] = []
    for item in blocks:
        txt = getattr(item, "text", None)
        if isinstance(txt, str):
            texts.append(txt)
        elif isinstance(item, dict) and "text" in item:
            texts.append(str(item["text"]))
        else:
            texts.append(str(item))
    joined = "\n".join(texts).strip()
    if joined.startswith("{") or joined.startswith("["):
        try:
            return json.loads(joined)
        except json.JSONDecodeError:
            pass
    return {"text": joined, "is_error": bool(getattr(result, "is_error", getattr(result, "isError", False)))}


class MCPClientBridge:
    """Discovers and invokes tools from configured stdio/HTTP MCP servers."""

    def __init__(self, mcp_config_path: Path | None = None) -> None:
        self.mcp_config_path = Path(mcp_config_path or DEFAULT_MCP_CONFIG_PATH).expanduser()

    def load_servers(self) -> dict[str, dict[str, Any]]:
        """Read configured non-disabled MCP server definitions from disk."""
        try:
            if not self.mcp_config_path.is_file():
                return {}
            raw = json.loads(self.mcp_config_path.read_text(encoding="utf-8") or "{}")
        except (OSError, json.JSONDecodeError):
            return {}
        servers = raw.get("mcpServers") or {}
        if not isinstance(servers, dict):
            return {}
        return {
            str(name): spec
            for name, spec in servers.items()
            if isinstance(spec, dict) and not spec.get("disabled", False)
        }

    def list_servers(self) -> dict[str, Any]:
        """Return summary metadata of configured MCP servers."""
        servers = self.load_servers()
        items = []
        for name, spec in servers.items():
            url = spec.get("serverUrl") or spec.get("url")
            transport = "http" if url else "stdio"
            items.append(
                {
                    "name": name,
                    "transport": transport,
                    "target": url or spec.get("command", ""),
                    "args": spec.get("args", []),
                }
            )
        return {"status": "ok", "config_path": str(self.mcp_config_path), "servers": items}

    @asynccontextmanager
    async def _open_session(self, server_name: str) -> AsyncIterator[ClientSession]:
        servers = self.load_servers()
        spec = servers.get(server_name)
        if spec is None:
            raise ValueError(f"MCP server '{server_name}' is not configured in {self.mcp_config_path}.")

        url = spec.get("serverUrl") or spec.get("url")
        if url:
            headers = spec.get("headers") or {}
            import httpx2

            async with httpx2.AsyncClient(headers=headers, timeout=30.0) as http_client:
                async with streamable_http_client(str(url), http_client=http_client) as streams:
                    async with ClientSession(streams[0], streams[1]) as session:
                        await session.initialize()
                        yield session
            return

        command = str(spec.get("command") or "").strip()
        if not command:
            raise ValueError(f"MCP server '{server_name}' has neither url nor command.")
        env = os.environ.copy()
        extra_env = spec.get("env") or {}
        if isinstance(extra_env, dict):
            env.update({str(k): str(v) for k, v in extra_env.items()})
        params = StdioServerParameters(
            command=command,
            args=[str(a) for a in (spec.get("args") or [])],
            env=env,
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                yield session

    def list_tools(self, server_name: str) -> dict[str, Any]:
        """List all tools exposed by a configured MCP server."""

        async def _work() -> dict[str, Any]:
            async with self._open_session(server_name) as session:
                res = await session.list_tools()
                tools = [
                    {
                        "name": t.name,
                        "description": t.description or "",
                        "input_schema": getattr(t, "input_schema", getattr(t, "inputSchema", {})),
                    }
                    for t in res.tools
                ]
                return {"status": "ok", "server": server_name, "tools": tools}

        return _run_coro_sync(_work)

    def call_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Invoke a tool on a configured MCP server and normalize its output."""

        async def _work() -> dict[str, Any]:
            async with self._open_session(server_name) as session:
                res = await session.call_tool(tool_name, arguments or {})
                parsed = _format_tool_content(res)
                if isinstance(parsed, dict):
                    return parsed
                return {"status": "ok", "server": server_name, "tool": tool_name, "result": parsed}

        return _run_coro_sync(_work)
