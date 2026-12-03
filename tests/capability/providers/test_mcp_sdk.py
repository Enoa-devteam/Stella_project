# SPDX-License-Identifier: AGPL-3.0
"""Exercise the installed MCP SDK, rather than only the injected session duck."""

from __future__ import annotations

import asyncio
import socket
import sys
from contextlib import asynccontextmanager

import pytest

from capability.providers.mcp.client import McpServerClient, McpToolError
from capability.providers.mcp.model import ServerConfig

pytest.importorskip("mcp.server.mcpserver")

SERVER = '''
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

server = MCPServer("stella-sdk-regression")

@server.tool()
def echo(text: str) -> str:
    return text

@server.tool()
def fail() -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text="expected failure")], is_error=True)

if __name__ == "__main__":
    server.run()
'''


@asynccontextmanager
async def _http_server():
    import uvicorn

    namespace = {"__name__": "sdk_fixture"}
    exec(SERVER, namespace)
    inner = namespace["server"].streamable_http_app()
    headers = []

    async def app(scope, receive, send):
        if scope["type"] == "http":
            headers.append(dict(scope["headers"]).get(b"authorization", b"").decode())
        await inner(scope, receive, send)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        config = uvicorn.Config(app, log_level="error", lifespan="on")
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async def wait_started():
                while not server.started:
                    if task.done():
                        await task
                        raise AssertionError("HTTP fixture stopped before startup")
                    await asyncio.sleep(0.01)
            await asyncio.wait_for(wait_started(), 10)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}/mcp", headers
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 10)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["stdio", "streamable_http"])
async def test_real_sdk_discovers_calls_and_preserves_tool_errors(transport, tmp_path, monkeypatch):
    from contextlib import AsyncExitStack

    async with AsyncExitStack() as stack:
        cfg = ServerConfig(server_id="sdk", enabled=True, transport=transport)
        headers = []
        if transport == "stdio":
            script = tmp_path / "server.py"
            script.write_text(SERVER, encoding="utf-8")
            cfg.command, cfg.args = sys.executable, [str(script)]
        else:
            cfg.url, headers = await stack.enter_async_context(_http_server())
            cfg.auth_env = "STELLA_SDK_TEST_TOKEN"
            monkeypatch.setenv(cfg.auth_env, "sdk-fixture-token")
        client = McpServerClient(cfg)
        try:
            await client.start()
            assert client.ready, client.status_dict()
            assert client.tool("echo").input_schema["required"] == ["text"]
            assert await client.call_tool("echo", {"text": "sdk-ok"}) == "sdk-ok"
            with pytest.raises(McpToolError, match="expected failure"):
                await client.call_tool("fail", {})
            assert client.ready, "a tool failure must preserve the live session"
            with pytest.raises(McpToolError):
                await client.call_tool("echo", {"wrong_argument": "bad"})
            assert client.ready, "a JSON-RPC error must preserve the live session"
        finally:
            await client.close()
        assert client._owner_task is None or client._owner_task.done()
        if transport == "streamable_http":
            assert headers and all(h == "Bearer sdk-fixture-token" for h in headers)


@pytest.mark.asyncio
async def test_sdk_typed_notification_refreshes_catalog(monkeypatch):
    from mcp.types import ToolListChangedNotification

    client = McpServerClient(ServerConfig(server_id="sdk"))
    refreshed = []
    monkeypatch.setattr(client, "_on_tools_changed_notification", lambda: refreshed.append(True))
    await client._sdk_message_handler(ToolListChangedNotification(method="notifications/tools/list_changed"))
    assert refreshed == [True]
