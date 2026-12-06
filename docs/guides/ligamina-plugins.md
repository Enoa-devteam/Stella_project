# Ligamina 三生态插件

中文 | [English](ligamina-plugins.en.md) · [使用指南](README.md)

适用：通过独立运行的 [Ligamina](https://github.com/Enoa-devteam/Ligamina) 使用 NoneBot、Koishi、AstrBot 原生插件的**文本命令**。Ligamina 对 stella 来说只是一个普通的 Streamable HTTP MCP Server，两边不共享代码、进程或依赖。设计与阶段计划见 [工程计划](../plans/2026-12-06-ligamina-plugin-runtime-plan.md)。

## 当前范围

| 能用 | 尚未提供 |
| --- | --- |
| 插件命令作为能力声明，经路由或显式执行调用，回复文本原样转达 | 群消息直接进插件、插件主动发消息（事件 / Gateway） |
| 一个 daemon 同时运行三个原生 Host，单 Host 崩溃自动重启并恢复 | 图片、文件等富媒体结果 |
| daemon 重启、会话过期后 stella 自动重连，不用重启 bot | 联网插件、跨重启持久化的插件状态 |
| 白名单：Ligamina 限制可执行命令，stella 限制可路由命令 | Windows 原生隔离 Worker、WebUI 插件管理 |

每次调用在 Ligamina 的临时私聊虚拟会话里执行：插件看不到真实群身份和成员信息，也不会向 QQ 发消息；命令结束后才发的消息不计入结果。第三方插件只在 Linux（含 WSL2）上的隔离 Docker Worker 中运行（禁网、只读源码、tmpfs 临时写入）。模型路由选择、真实 QQ/WebChat 收发和 Windows 产品体验尚未验收。

## 准备 Ligamina

在 Linux 或 WSL2 中准备 Docker Engine、uv 0.12.5、Python 3.12 与 Node 24，然后在 Ligamina 仓库根目录按其[插件安装指南](https://github.com/Enoa-devteam/Ligamina/blob/main/docs/guides/plugin-installation.md)执行。工作目录放在 Linux 文件系统，不要放在 `/mnt/<盘符>`：

```bash
export LIGAMINA_PLUGIN_INSTALL_WORK="$HOME/.local/share/ligamina/plugin-installation"
python3 samples/plugin-installation/prepare.py nonebot
python3 samples/plugin-installation/prepare.py koishi
python3 samples/plugin-installation/prepare.py astrbot
# 三个 Host 合进一个 daemon、一个端点（http://127.0.0.1:26780/mcp）
python3 samples/plugin-installation/configure.py --host nonebot --host koishi --host astrbot
cargo build --locked -p ligamina-cli
target/debug/ligamina-cli daemon --config "$LIGAMINA_PLUGIN_INSTALL_WORK/combined/daemon.json"
```

`configure.py` 多次 `--host` 合并输出需要包含该功能的 Ligamina 版本；旧版本每个 Host 一个 daemon，stella 侧就配置三个 MCP Server。客户端 token 在 `combined/client.env`（权限 0600）的 `LIGAMINA_MCP_TOKEN`。daemon 收到 SIGTERM 或 Ctrl-C 时先关闭 MCP 会话、再停止各 Host。

## 配置 stella

1. 在 `.env` 设 `MCP_ENABLED=true`，并让 bot 进程环境里有 `LIGAMINA_MCP_TOKEN`（值只放环境变量，不写进配置文件）。
2. 复制 [`config/mcp.example.toml`](../../config/mcp.example.toml) 为 `STELLA_HOME/config/mcp.toml`。回环地址会自动绕过系统代理。
3. 列出当前工具名：在 Ligamina 仓库运行 `python3 samples/plugin-installation/mcp_client.py --host combined --list`。中文命令名会被清洗并追加哈希（如 `cmd.koishi-demo.___-10ca9b67`），按描述里的原命令名对应。
4. 参照 [`config/capabilities/ligamina.toml.example`](../../config/capabilities/ligamina.toml.example) 写 `STELLA_HOME/config/capabilities/ligamina.toml`：每个命令一条能力，`direct_reply = "tool_output"`，examples 写用户的中文问法。需要自然语言触发的工具再加进 `allowed_tools`。
5. 重启 bot。`call_timeout` 应大于上游约 30 秒的命令 deadline，并小于 `COMES_TOOL_TIMEOUT`。

## 验证

```bash
STELLA_LIGAMINA_LIVE_URL=http://127.0.0.1:26780/mcp LIGAMINA_MCP_TOKEN=<token> \
  python -m pytest tests/capability/providers/test_mcp_ligamina_live.py
```

用例走 stella 真实的 Manager、能力加载、Provider Runtime 和工具执行链路，覆盖三生态调用、白名单、参数错误、Host 崩溃后的 Provider 摘除与补回；设置 `STELLA_LIGAMINA_LIVE_RESTART_CMD` 为重启 daemon 的命令时还会验证 daemon 重启恢复。未设置 URL 时整文件跳过。

## 运维

- **停用 / 启用插件**：Ligamina 没有热加载。在 Ligamina 侧 `set_plugin.py --host <host> --profile combined disable|enable` 后重启 daemon；stella 会在目录变化后摘除或补回对应能力，磁盘上的声明不变。
- **Host 崩溃**：daemon 自动重启该 Host，期间只有该 Host 的能力不可用。
- **回滚**：把 `[servers.ligamina] enabled` 改为 `false` 或删除能力声明并重启 bot，再停止 daemon；对话与记忆不受影响。已经发生的插件副作用不会被撤销。

## 排查

| 现象 | 原因与处理 |
| --- | --- |
| Server degraded，`last_error` 为 TaskGroup 错误 | daemon 未启动或 token 不对；用 `mcp_client.py --list` 在 Ligamina 侧确认 |
| 工具“不在目录里” | 工具名不是从 live 列表复制的，或插件未加载 / 被停用；Host 刚重启时会在几秒内恢复 |
| 回复 `invalid arguments:` | 参数不合工具 schema；插件命令通常只需要 `arguments` 文本 |
| 日志 `Session termination failed: 202` | MCP Python SDK 与 Ligamina 所用 rmcp 对 DELETE 应答码的约定不同，会话实际已关闭，可忽略 |
