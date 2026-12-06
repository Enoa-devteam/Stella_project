# SPDX-License-Identifier: AGPL-3.0
# Copyright (c) 2026 stella Project Contributors
# 本文件以 AGPL-3.0 许可证发布，全文见项目根目录 LICENSE。
"""与真实 Ligamina daemon 联调暴露的 MCP 客户端问题（2026-12-06）。

- daemon 重启时 SDK 报 ``Connection closed``（-32000），被当成「对端拒绝」保留死会话；
- 重连任务自身连接失败时不再排下一轮，一次失败后重连链断开；
- 会话作废后状态仍显示 ready；
- 回环端点被系统代理劫持（``NO_PROXY=127.*`` 通配 httpx 不认，代理回 502）；
- 非 ASCII 命令名塌成同一个内部名，或拼接后超过 64 字符。
"""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from types import SimpleNamespace

import pytest

from capability.providers.mcp.client import (
    McpClientError,
    McpServerClient,
    _is_connection_closed,
    _is_loopback_url,
    _is_protocol_error,
)
from capability.providers.mcp.model import (
    SERVER_READY,
    SERVER_RECONNECTING,
    TOOL_NAME_MAX,
    ServerConfig,
    mcp_tool_name,
)
from tests.capability.providers.conftest import wait_for


class MCPError(Exception):
    """与 SDK ``mcp.MCPError`` 同名同形（带 ``.error``）。"""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(code, message)
        self.error = SimpleNamespace(code=code, message=message)


async def _start(client: McpServerClient) -> None:
    await client.start()
    assert await wait_for(lambda: client.status.state == SERVER_READY), client.status


# ---------- 断连与重连 ----------


def test_connection_closed_is_not_a_protocol_rejection():
    closed = MCPError(-32000, "Connection closed")
    assert _is_protocol_error(closed)  # 类型上是协议错误……
    assert _is_connection_closed(closed)  # ……但语义是传输断开
    assert not _is_connection_closed(MCPError(-32602, "invalid params"))
    assert not _is_connection_closed(RuntimeError("Connection closed"))


async def test_connection_closed_tears_down_and_reconnects(stdio_config, session_factory):
    """Server 进程退出时必须拆会话重连，而不是保留一个已死的会话。"""
    session_factory.session.add_tool("search")
    client = McpServerClient(stdio_config, session_factory=session_factory)
    await _start(client)
    session_factory.session.scripted["search"] = MCPError(-32000, "Connection closed")

    with pytest.raises(McpClientError, match="连接中断"):
        await client.call_tool("search", {})
    session_factory.session.scripted.pop("search")
    assert await wait_for(lambda: client.ready and len(session_factory.sessions) >= 2)
    assert await client.call_tool("search", {}) == "ok"
    await client.close()


async def test_status_is_not_ready_while_reconnecting(stdio_config, session_factory):
    session_factory.session.add_tool("search")
    client = McpServerClient(stdio_config, session_factory=session_factory)
    await _start(client)
    session_factory.session.scripted["search"] = RuntimeError("socket reset")
    session_factory.session.initialize_error = RuntimeError("still down")

    with pytest.raises(McpClientError):
        await client.call_tool("search", {})
    assert client.status.state != SERVER_READY
    assert client.status.state in (SERVER_RECONNECTING, "degraded")
    await client.close()


async def test_reconnect_keeps_retrying_until_the_server_returns(stdio_config, session_factory):
    """回归：重连任务内部失败时 ``_schedule_reconnect`` 看到「已有未结束的重连任务」
    （就是它自己）而不排下一轮，一次失败后客户端永远 degraded。"""
    session_factory.session.add_tool("search")
    session_factory.session.initialize_error = RuntimeError("connection refused")
    client = McpServerClient(stdio_config, session_factory=session_factory)
    await client.start()
    assert await wait_for(lambda: len(session_factory.sessions) >= 4, timeout=5.0), (
        f"only {len(session_factory.sessions)} attempts: reconnect chain stopped"
    )
    assert not client.ready

    session_factory.session.initialize_error = None
    assert await wait_for(lambda: client.ready, timeout=5.0)
    assert await client.call_tool("search", {}) == "ok"
    await client.close()


async def test_close_stops_a_failing_reconnect_chain(stdio_config, session_factory):
    session_factory.session.initialize_error = RuntimeError("connection refused")
    client = McpServerClient(stdio_config, session_factory=session_factory)
    await client.start()
    assert await wait_for(lambda: len(session_factory.sessions) >= 2, timeout=5.0)
    await client.close()
    attempts = len(session_factory.sessions)
    await asyncio.sleep(0.3)
    assert len(session_factory.sessions) == attempts


def test_real_sdk_connection_closed_error_is_classified():
    mcp = pytest.importorskip("mcp")
    closed = mcp.MCPError(code=-32000, message="Connection closed")
    assert _is_protocol_error(closed)
    assert _is_connection_closed(closed)
    assert not _is_connection_closed(mcp.MCPError(code=-32602, message="invalid params"))


# ---------- 回环端点不走系统代理 ----------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://127.0.0.1:26780/mcp", True),
        ("http://127.8.9.10/mcp", True),
        ("http://localhost:1/mcp", True),
        ("http://[::1]:26780/mcp", True),
        ("https://mcp.example.com/mcp", False),
        ("http://192.168.1.2:8000/mcp", False),
        ("not a url", False),
    ],
)
def test_loopback_detection(url, expected):
    assert _is_loopback_url(url) is expected


@pytest.mark.parametrize(
    ("url", "trust_env"),
    [("http://127.0.0.1:26780/mcp", False), ("https://mcp.example.com/mcp", True)],
)
async def test_http_client_ignores_proxy_only_for_loopback(url, trust_env, monkeypatch):
    httpx2 = pytest.importorskip("httpx2")
    pytest.importorskip("mcp.client.streamable_http")
    created: dict = {}

    class StopError(Exception):
        pass

    def recorder(**kwargs):
        created.update(kwargs)
        raise StopError

    monkeypatch.setattr(httpx2, "AsyncClient", recorder)
    client = McpServerClient(ServerConfig(server_id="s", transport="streamable_http", url=url))
    with pytest.raises(StopError):
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(client._sdk_http(client.config))
    assert created["trust_env"] is trust_env


# ---------- 内部工具名 ----------


def test_tool_name_keeps_legacy_form_for_ascii_names():
    """只含 [A-Za-z0-9_.-] 且不超长的名字沿用旧规则：已持久化的白名单不变。"""
    assert mcp_tool_name("brave", "search") == "mcp_brave_search"
    assert mcp_tool_name("fs", "read_file") == "mcp_fs_read_file"
    assert mcp_tool_name("lgm", "cmd.koishi.echo") == "mcp_lgm_cmd_koishi_echo"


def test_tool_name_is_bounded_and_unique_for_long_names():
    long_a = "cmd.astrbot-teamup-profile." + "a" * 80
    long_b = "cmd.astrbot-teamup-profile." + "a" * 79 + "b"
    a, b = mcp_tool_name("lgm", long_a), mcp_tool_name("lgm", long_b)
    assert len(a) <= TOOL_NAME_MAX and len(b) <= TOOL_NAME_MAX
    assert a != b
    assert a == mcp_tool_name("lgm", long_a)  # 稳定


def test_tool_name_does_not_collapse_non_ascii_names():
    a, b = mcp_tool_name("s", "组队昵称"), mcp_tool_name("s", "组队菜单")
    assert a != b
    assert a.startswith("mcp_s_")
    assert all(c.isascii() and (c.isalnum() or c in "_-") for c in a)
