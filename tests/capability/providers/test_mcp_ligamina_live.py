# SPDX-License-Identifier: AGPL-3.0
# Copyright (c) 2026 stella Project Contributors
# 本文件以 AGPL-3.0 许可证发布，全文见项目根目录 LICENSE。
"""Ligamina 插件运行时的线上集成测试（默认跳过）。

对一个真实运行的 Ligamina daemon（三生态 Host 在同一个 MCP 端点后面）走 stella
自己的完整链路：Manager → 能力声明加载 → Provider Runtime → ``resolve_tools`` →
``McpFunctionTool.call``。Ligamina 只是一个普通 Streamable HTTP MCP Server，本文件
不依赖它的任何内部模块。

启用方式（daemon 的准备与启动见 docs/guides/ligamina-plugins.md）::

    STELLA_LIGAMINA_LIVE_URL=http://127.0.0.1:26780/mcp \\
    LIGAMINA_MCP_TOKEN=<client token> \\
    pytest tests/capability/providers/test_mcp_ligamina_live.py

可选：
- ``STELLA_LIGAMINA_LIVE_TOKEN_ENV``：存 token 的环境变量名（缺省 ``LIGAMINA_MCP_TOKEN``）；
- ``STELLA_LIGAMINA_LIVE_RESTART_CMD``：重启 daemon 的 shell 命令；给出时才跑
  「daemon 重启后自动恢复」用例。

这些用例证明协议与接线，不证明模型路由选择、真实 QQ/WebChat 投递或 Windows 产品体验。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import time
from pathlib import Path

import pytest

LIVE_URL = os.environ.get("STELLA_LIGAMINA_LIVE_URL", "").strip()
TOKEN_ENV = os.environ.get("STELLA_LIGAMINA_LIVE_TOKEN_ENV", "LIGAMINA_MCP_TOKEN").strip()
RESTART_CMD = os.environ.get("STELLA_LIGAMINA_LIVE_RESTART_CMD", "").strip()

pytestmark = [
    pytest.mark.skipif(not LIVE_URL, reason="STELLA_LIGAMINA_LIVE_URL 未设置：线上 Ligamina 集成测试默认跳过"),
    pytest.mark.xdist_group("ligamina_live"),
    pytest.mark.timeout(600),
]

SERVER = "ligamina"
# 上游安装样例里三个 Host 自带的自写 smoke 命令（每生态一个）
ECHO_TOOLS = {
    "nonebot": "cmd.nonebot-demo.ligamina.echo",
    "koishi": "cmd.koishi-demo.ligamina.echo",
    "astrbot": "cmd.astrbot-demo.ligamina_echo",
}
# 三方插件命令：中文命令名在上游被清洗并加哈希后缀，按描述里的原命令名查
THIRD_PARTY = {
    "koishi": ("koishi-demo", "猜数字", "开始", "比赛开始"),
    "astrbot": ("astrbot-demo", "组队昵称", "测试员", "测试员"),
}


def _write_mcp_toml(path: Path, allowed: list[str]) -> Path:
    allowed_toml = ", ".join(f'"{name}"' for name in allowed)
    path.write_text(
        "[servers.ligamina]\n"
        "enabled = true\n"
        'transport = "streamable_http"\n'
        f'url = "{LIVE_URL}"\n'
        f'auth_env = "{TOKEN_ENV}"\n'
        f"allowed_tools = [{allowed_toml}]\n"
        "connect_timeout = 10.0\n"
        "call_timeout = 40.0\n"
        "reconnect_base_seconds = 1.0\n"
        "reconnect_max_seconds = 5.0\n"
        "max_output_chars = 12000\n",
        encoding="utf-8",
    )
    return path


def _capability_toml(path: Path) -> Path:
    lines: list[str] = []
    for eco, tool in ECHO_TOOLS.items():
        lines += [
            "[[capability]]",
            f'id = "ligamina.{eco}.echo"',
            f'description = "用 {eco} 插件回显文本"',
            f'examples = ["用 {eco} 插件回显一句话"]',
            f'keywords = ["{eco}插件回显"]',
            'direct_reply = "tool_output"',
            f'providers = [{{ kind = "mcp", server = "{SERVER}", tool = "{tool}" }}]',
            "",
        ]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


async def _wait(predicate, timeout: float = 30.0, interval: float = 0.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return predicate()


@pytest.fixture
async def live(tmp_path):
    """真实接线：默认 Manager + tools_changed 回调 + 全局 Provider Runtime。"""
    if not os.environ.get(TOKEN_ENV):
        pytest.skip(f"{TOKEN_ENV} 未设置")
    from capability.adapters.mcp import install_mcp_runtime, on_tools_changed
    from capability.loader import load_capability_file
    from capability.providers.mcp.manager import manager
    from capability.registry import registry

    # 路由白名单只放 NoneBot / Koishi：AstrBot 那条声明了但应不可路由（仍可显式执行）
    mcp_toml = _write_mcp_toml(tmp_path / "mcp.toml", [ECHO_TOOLS["nonebot"], ECHO_TOOLS["koishi"]])
    install_mcp_runtime(manager)
    manager.tools_changed_callback = on_tools_changed
    states = await manager.start(mcp_toml)
    assert states == {SERVER: "ready"}, manager.status()
    load_capability_file(_capability_toml(tmp_path / "ligamina.toml"), registry)
    try:
        yield manager, registry
    finally:
        await manager.close()
        manager.tools_changed_callback = None


async def _call_capability(registry, capability_id: str, text: str) -> str:
    from capability.comes.executor import resolve_tools

    capability = registry.get(capability_id)
    assert capability is not None, capability_id
    tool_set, missing = resolve_tools(capability.enabled_providers())
    assert not missing, missing
    (tool,) = list(tool_set.tools)
    return await tool.call(None, arguments=text)


async def test_one_endpoint_serves_three_ecosystems(live):
    manager, _ = live
    from capability.providers.mcp.model import TOOL_NAME_MAX, mcp_tool_name

    client = manager.client(SERVER)
    names = {d.name for d in client.catalog()}
    assert set(ECHO_TOOLS.values()) <= names, sorted(names)
    hosts = {name.split(".")[1] for name in names if name.startswith("cmd.")}
    assert {"nonebot-demo", "koishi-demo", "astrbot-demo"} <= hosts
    internal = [mcp_tool_name(SERVER, name) for name in names]
    assert all(len(name) <= TOOL_NAME_MAX for name in internal)
    assert len(set(internal)) == len(internal), "内部工具名撞名"
    # SDK 2.x 的 input_schema 必须读到：模型要看见 arguments 参数
    schema = client.tool(ECHO_TOOLS["koishi"]).input_schema
    assert "arguments" in schema.get("properties", {}), schema


async def test_declared_capabilities_execute_through_the_capability_path(live):
    _, registry = live
    for eco in ECHO_TOOLS:
        reply = await _call_capability(registry, f"ligamina.{eco}.echo", f"你好 {eco} 回显")
        assert not reply.startswith("error:"), reply
        assert f"{eco} 回显".lower() in reply.lower(), reply


async def test_route_allowlist_is_enforced_per_tool(live):
    _, registry = live
    routable = {c.id for c in registry.routable()}
    assert {"ligamina.nonebot.echo", "ligamina.koishi.echo"} <= routable
    assert "ligamina.astrbot.echo" not in routable  # 不在 allowed_tools：不参与自然语言路由


async def test_third_party_plugin_commands(live):
    manager, _ = live
    client = manager.client(SERVER)
    checked = 0
    for host_id, command, argument, expected in THIRD_PARTY.values():
        tool = next(
            (d.name for d in client.catalog()
             if d.name.startswith(f"cmd.{host_id}.") and f"`{command}`" in d.description),
            None,
        )
        if tool is None:
            continue
        reply = await client.call_tool(tool, {"arguments": argument})
        assert expected in reply, (tool, reply)
        assert "partial(func" not in client.tool(tool).description  # 上游 AstrBot 描述回归
        checked += 1
    if not checked:
        pytest.skip("daemon 没有加载样例三方插件")


async def test_bad_arguments_are_a_readable_tool_error(live):
    manager, _ = live
    from capability.providers.mcp.client import McpToolError

    with pytest.raises(McpToolError, match="invalid arguments"):
        await manager.client(SERVER).call_tool(ECHO_TOOLS["koishi"], {"arguments": 123})
    assert manager.client(SERVER).ready, "参数错误不能拆会话"


async def test_host_crash_removes_and_restores_providers(live):
    """Koishi Host 崩溃 → 目录变化 → Provider 被摘除；Host 重启 → 目录恢复 → 补回。"""
    manager, registry = live
    client = manager.client(SERVER)
    crash = "cmd.koishi-demo.ligamina.crash"
    if client.tool(crash) is None:
        pytest.skip("Koishi smoke 插件没有 crash 命令")
    # Host 退出时命令本身报错是预期的
    with contextlib.suppress(Exception):
        await client.call_tool(crash, {"arguments": ""})

    def koishi_declared() -> bool:
        cap = registry.get("ligamina.koishi.echo")
        return cap is not None and any(p.remote_tool_name == ECHO_TOOLS["koishi"] for p in cap.providers)

    async def koishi_answers() -> bool:
        try:
            return "back" in await _call_capability(registry, "ligamina.koishi.echo", "koishi back")
        except AssertionError:
            return False

    deadline = time.monotonic() + 120
    ok = False
    while time.monotonic() < deadline and not ok:
        ok = koishi_declared() and await koishi_answers()
        if not ok:
            await asyncio.sleep(2)
    assert ok, client.status_dict()
    reply = await _call_capability(registry, "ligamina.nonebot.echo", "nonebot unaffected")
    assert "unaffected" in reply.lower()


@pytest.mark.skipif(not RESTART_CMD, reason="STELLA_LIGAMINA_LIVE_RESTART_CMD 未设置")
async def test_daemon_restart_recovers_without_restarting_commitharbor(live):
    """daemon 整体重启（会话失效、连接断开、Host 冷启动）后，同一进程内自动恢复。"""
    manager, registry = live
    client = manager.client(SERVER)
    # 放到线程里跑：阻塞事件循环会让客户端在重启期间完全无法处理连接
    await asyncio.to_thread(
        subprocess.run, RESTART_CMD, shell=True, check=True, timeout=120,  # 测试者提供的命令
    )

    async def all_answer() -> bool:
        for eco in ECHO_TOOLS:
            try:
                reply = await _call_capability(registry, f"ligamina.{eco}.echo", f"{eco} after restart")
            except AssertionError:
                return False
            if reply.startswith("error:"):
                return False
        return True

    deadline = time.monotonic() + 240
    ok = False
    while time.monotonic() < deadline and not ok:
        ok = await all_answer()
        if not ok:
            await asyncio.sleep(3)
    assert ok, client.status_dict()
    assert client.ready
