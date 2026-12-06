# 工程计划：Ligamina 三生态插件运行时接入（P0 实施 + 后续阶段）

> 日期：2026-12-06；状态：P0 本地实施与线上集成验证完成（结果见 §7）；产品接入 NOT READY。
> 来源：[接入研究](../reports/2026-12-02-ligamina-integration-research.md)。stella 联调基线 `bc17582`，PR 分支 `fix/ligamina-mcp-p0` 基于 main `2045f1d`；Ligamina 基线 `origin/main` `4ea99f9`，在独立 worktree 分支 `codex/mcp-multihost-shutdown` 上修改。
> 解耦原则：两仓库只通过 **MCP 命令工具** 与 **平台中立的事件/Gateway 合同** 相连。Ligamina 侧的修改必须对任意 MCP 客户端成立，不出现 stella 专用代码、配置项或分支；stella 侧不 vendored Ligamina 代码，不依赖其内部模块。

## 1. 目标与非目标

**P0 目标**：一个 Ligamina daemon 同时运行 NoneBot、Koishi、AstrBot 三个原生 Host（Linux/WSL 源码 Core + digest 锁定的隔离 Docker Worker），stella 通过现有 MCP Provider 以 Streamable HTTP 连接，把每个生态的一个命令声明为能力，完成发现 → 路由声明 → 调用 → 文本结果的闭环，并验证会话过期、Core 重启、插件停用后的恢复。

**非目标（本轮不做，后续阶段）**：事件/Gateway 投递、真实 QQ/WebChat 收发、富媒体、联网与持久化插件、Windows 原生隔离、WebUI 插件管理、旧 `astrbot_compat` 迁移、启用旧 `extensions/ligamina_bridge`。

## 2. 架构决定

| 决定 | 理由 |
| --- | --- |
| Ligamina 是独立进程，stella 只作为 MCP 客户端 | 避免 AstrBot 模块树与 `astrbot_compat` 冲突；三生态依赖锁与 Python/Node 版本相互隔离 |
| P0 不改 Router/Comes | 现有 `kind=mcp` Provider、`direct_reply="tool_output"`、白名单与目录同步已覆盖文本命令 |
| 每个插件命令必须显式声明能力 | 不把 `tools/list` 全量灌进路由；中文 examples/keywords 由人审阅 |
| 双层白名单 | Ligamina `command_tools.allow` 是执行边界；stella `allowed_tools` 只是路由白名单 |
| 第三方插件始终在 `trust: untrusted` 隔离 Worker 中运行 | 遵守上游 ADR 0003；不得为跑通而改成可信本机进程 |

## 3. 工作包

| WP | 仓库 | 内容 | 完成条件 |
| --- | --- | --- | --- |
| WP0 | 两侧 | 基线：Ligamina 构建、三 Host prepare；stella 隔离测试 venv，MCP 现有测试 | 构建与基线测试结果记录 |
| WP1 | Ligamina | 样例配置支持把多个 Host 合并进**一个** daemon（通用能力，任意 MCP 客户端受益） | 一个 daemon 三 Host active，`tools/list` 同时含三个 Host 的 `cmd.*` |
| WP2 | stella | 能力与 MCP 示例配置（Ligamina 作为普通 Streamable HTTP Server），文档入口 | 示例 TOML 可被现有解析器加载；文档门禁通过 |
| WP3 | stella | 线上集成测试（默认 skip，环境变量开启）：真实 Manager/Backend/Loader 对接 daemon | 发现、三生态调用、白名单、会话/Core 重启恢复、插件停用摘除与恢复 |
| WP4 | 各自仓库 | 修复测试中暴露的问题，按归属分别修改并补单测 | 每个问题有复现、修复与回归测试 |
| WP5 | 两侧 | 状态记录、图变更检查、文档门禁 | `detect_changes`、`check_docs.py`、feature/progress/handoff 更新 |

已知待验证风险（研究报告给出，WP3 负责证实或排除）：

1. `mcp_tool_name` 把远程名中的 `.` 与非 ASCII 字符都改为 `_`，且拼接后可能超过 64 字符（OpenAI function name 上限）；`cmd.h.a.b` 与 `cmd.h.a_b` 会撞名。
2. `content_to_text` 丢弃 `structuredContent`。上游 `content` 只放插件回复文本，P0 仅需文本，判定为“可接受，P4 处理”。
3. 上游命令 deadline 约 30 秒，stella `call_timeout` 需大于它且小于 `COMES_TOOL_TIMEOUT`（60 秒）。
4. Host 重启后命令目录先清空再恢复；stella 需在目录恢复后补回 Provider。

## 4. 配置形态（stella 侧）

`STELLA_HOME/config/mcp.toml` 一个 server 指向 daemon；`allowed_tools` 只列已审阅工具。`STELLA_HOME/config/capabilities/ligamina.toml` 每个命令一条能力，`direct_reply = "tool_output"`。工具名一律从 live `tools/list` 复制（上游对非 ASCII 命令名追加 SHA-256 前 8 位后缀）。凭据只经 `auth_env` 指定的环境变量传入。示例见 [`config/mcp.example.toml`](../../config/mcp.example.toml) 与 [`config/capabilities/ligamina.toml.example`](../../config/capabilities/ligamina.toml.example)，操作见 [三生态插件指南](../guides/ligamina-plugins.md)。

## 5. 验证矩阵

| 层 | 命令 / 方法 | 期望 |
| --- | --- | --- |
| stella 单测 | `pytest tests/capability` | 全部通过，新增命名用例 |
| Ligamina 单测 | 修改涉及的 Python 样例/Rust crate 测试 | 通过 |
| 线上集成 | `STELLA_LIGAMINA_LIVE_URL=... pytest tests/capability/providers/test_mcp_ligamina_live.py` | 三生态各一命令经能力路径调用成功；白名单外不可路由；恢复用例通过 |
| 文档 | `python scripts/check_docs.py` | 0 errors |
| 图检查 | GitNexus upstream impact（编辑前）、`detect-changes --scope all`（提交前） | 结果记录，HIGH/CRITICAL 先提示 |

不在 P0 验收内：真实模型路由（LLM 选择能力）、QQ/WebChat、Windows 干净 VM。这三项保持 **NOT READY**。

## 6. 后续阶段

| 阶段 | 内容 | 关键门禁 |
| --- | --- | --- |
| P1 托管 | Corona/部署层唯一托管 daemon：端口探测、ready/degraded、停止与恢复；固定 Core/Host/插件版本与哈希 | Host 故障只让相关能力 degraded；退出清理 |
| P2 能力目录 | 管理面从 live `tools/list` 生成待审能力草稿，命名冲突检查 | 导入需人工审阅；不自动路由 |
| P3 事件 Gateway | 按上游最新事件/Gateway 合同在 `extensions/` 重写接入，复用统一 Outbound | 租约接管、Core 重启、重复事件、发送后崩溃负例 |
| P4 富媒体/状态 | 消费 `structuredContent` 消息段，资源引用大小/类型校验；受限持久化与网络出口 | 资源越权负例；联网插件单独验收 |
| P5 迁移与认证 | 插件 `backend=compat|ligamina` 唯一归属；旧兼容层迁移；Windows 产品体验 | 代表性插件矩阵、真实模型、QQ/WebChat、Windows VM 分别签收 |

回滚：关闭 `[servers.ligamina] enabled`、移除能力声明并停止 daemon；Stella 对话与记忆不受影响。

## 7. 实施结果

2026-12-06，WSL Ubuntu 24.04（Docker 29.1.3）上一个 Ligamina daemon 运行三 Host（31 个工具），stella 以隔离 `STELLA_HOME`/临时目录连接。产品接入仍 **NOT READY**：真实模型路由、QQ/WebChat、Windows 干净 VM 均未验收；未提交、未发布。

### 7.1 交付物

| WP | 仓库 | 结果 |
| --- | --- | --- |
| WP1 | Ligamina | `configure.py` 可重复 `--host` 生成单 daemon 多 Host 的 combined profile（`--profile`/`--port`），`set_plugin.py --profile`、`mcp_client.py --host combined`；新增 6 项单测；对任意 MCP 客户端通用 |
| WP2 | stella | `config/mcp.example.toml`、`config/capabilities/ligamina.toml.example`，双语指南 `docs/guides/ligamina-plugins*.md` 与指南索引 |
| WP3 | stella | `tests/capability/providers/test_mcp_ligamina_live.py` 7 项（默认 skip）：单端点三生态、能力执行、路由白名单、第三方命令、错误参数、Host 崩溃摘除/恢复、daemon 重启恢复 |
| WP4 | 两侧 | 见 7.2，共 8 个问题，均按归属修改并补回归测试 |

### 7.2 测试暴露的问题与归属

| # | 现象 | 根因 | 修复仓库与位置 | 回归 |
| --- | --- | --- | --- | --- |
| 1 | 装 MCP SDK 2.x 后报“MCP SDK 未安装” | 2.x 删除 `streamablehttp_client` | 联调时在旧基线修复；`main` 已由 9a051dd（#227）独立迁移到 SDK 2.3 only，本 PR 沿用 main 实现，不再保留 1.x 路径 | main 的 `test_mcp_sdk.py` |
| 2 | 2.x 下错误结果被当成功、schema 丢失、协议错误误判 | 字段改 snake_case（`is_error`/`input_schema`），`McpError`→`MCPError`，通知无 `.root` | 同上，main 已覆盖 | 同上 |
| 3 | 回环地址 502 | 用户 HTTP 代理的 `no_proxy` glob 不被 httpx 识别 | stella `client.py`：回环 URL 的 httpx2 客户端 `trust_env=False` | `test_mcp_ligamina_regressions.py` |
| 4 | daemon 重启后 Provider 永不恢复 | `Connection closed`（-32000）被当作工具拒绝；重连链首次失败即终止 | stella `client.py`：断连走传输失败路径并标记 reconnecting；`_schedule_reconnect` 允许当前任务续排 | `test_mcp_ligamina_regressions.py` + live 重启用例 |
| 5 | 非 ASCII 命令名撞名/超长风险 | `mcp_tool_name` 有损替换且无长度上限 | stella `model.py`：合法 ASCII 名保持原样（兼容已持久化的调度策略），否则追加 SHA-256 前 8 位并限 64 字符 | `test_mcp_ligamina_regressions.py` |
| 6 | AstrBot 未写 docstring 的命令描述为 `partial(func, *args...` | 取了 `functools.partial` 的类文档 | Ligamina `hosts/astrbot/.../commands.py` `handler_description` | `bridge_smoke.py` |
| 7 | SIGTERM 不能优雅停止，Worker 残留 | daemon 只监听 Ctrl-C | Ligamina `daemon.rs`：注册 SIGTERM | `sigterm_requests_graceful_shutdown` |
| 8 | 有 MCP 客户端连接时停机挂住（含 `POST /v1/shutdown`） | axum graceful shutdown 等待 SSE 长连接 | Ligamina `http.rs` 会话绑定 shutdown 取消令牌；`daemon.rs` 10 s 排空上限 | daemon 单测 + 不配合客户端实测 1.2 s 退出 |

已知但未修复：rmcp 结束会话返回 202，Python SDK 期望 200/204，日志出现 “Session termination failed: 202”，不影响功能，已写入指南排障。风险 2（`structuredContent` 丢弃）按计划留给 P4。

### 7.3 证据

- stella（PR 分支，基于 main `2045f1d`，mcp 2.3.0）：capability + scheduling 591 passed / 7 skipped；新增回归 18 项与 main 的真实 SDK 用例 3 项通过；live 7/7；`ruff check` 通过；`check_docs.py` 0 errors。联调期间在旧基线 `bc17582` 上另以 mcp 1.30.0 跑通 live 7/7，main 已不支持 1.x。
- Ligamina：`cargo fmt` 通过，ligamina-cli daemon 单测 8/8，Windows `cargo check --all-targets` 通过；Lab 新增 6/6；AstrBot bridge smoke 通过；`init.sh docs` 通过。workspace 全量中 `command_tools` 两项因 WSL 缺 Linux Node 无法构建 Koishi、完整 Lab 22 项 P7 因缺外部 artifact cache 报错，均为环境缺口，未复核；clippy 既有错误未改。
- 实测数据：Host 崩溃恢复约 3–6 s，daemon 重启恢复约 21 s；插件停用/启用 game 工具 2→0→2。

### 7.4 风险记录

- `_schedule_reconnect` 编辑前 upstream impact 为 HIGH，已提示；改动只放宽“当前任务自身续排”的条件，并由重连链/关闭停止用例覆盖。
- `sanitize_name_part` 为 HIGH（WebUI `mcp_create`/`mcp_update` 使用），本轮不改。
