# Stella 接入 Ligamina 三生态插件研究

日期：2026-12-02。Stella 源码基线：`bc17582e88360252b4dfd32cd59f6faa865cee79`，分支 `fix/issue-136-memory-write-path`；包含既有未提交修改。Ligamina 源码基线：`5fead30abe8ebc2c4061f35fab2bcc2fd0bf51be`，从上游 main 克隆到隔离的 `/tmp` 目录。

## 结论与接入范围

可以把 Ligamina 作为 Stella 托管的可选插件运行时：Stella 保持消息接入、人格、记忆、能力选择和最终发送的所有权；Ligamina 管理独立的 AstrBot、Koishi、NoneBot 原生 Host。首期复用 Stella 已有 MCP Provider，把插件命令接成能力。需要真实群身份、消息监听、交互状态或定时推送的插件，再接事件与 Gateway 合同。

这里的“内嵌”适合落在安装包、生命周期和管理界面层。独立进程可避免 AstrBot 模块树与 Stella 的 `astrbot_compat` shim 冲突，也能隔离不同 Python、Node 和依赖锁。不要把三个框架装进 Stella 同一个解释器，也不要把 Ligamina Core 当作进程内 Python 库。上游架构采用 Rust Core 通过 stdio NDJSON 监督原生 Host，见[架构](https://github.com/Enoa-devteam/Ligamina/blob/5fead30abe8ebc2c4061f35fab2bcc2fd0bf51be/docs/guides/architecture.md)。

源码与接口足以支持这一设计；三生态在 Stella 中同时运行、目标第三方插件行为、模型调用和真实平台投递均待验收，产品接入状态为 **NOT READY**。

## 已核实的接入基础

### Stella

| 现有模块 | 可复用能力 | 接入时的边界 |
| --- | --- | --- |
| `capability/providers/mcp/model.py` | stdio、Streamable HTTP、Bearer 环境变量名、超时与工具白名单 | `allowed_tools` 是精确匹配的路由白名单，不是执行授权边界 |
| `capability/providers/mcp/client.py` | initialize、目录发现、调用、会话终止后的重建、工具变化通知 | 返回值被 `content_to_text` 转成字符串，丢弃 `structuredContent` |
| `capability/adapters/mcp.py` | 启停、Provider 接线、已声明工具的目录同步 | 新发现的 MCP 工具不会自动获得可路由声明 |
| `capability/loader.py` | `kind=mcp`、server/tool 映射、中文 examples/keywords | 要明确声明能力；不能把整份插件目录灌进模型上下文 |
| `core/runtime/facade.py`、`core/transport/` | 轮次所有权、统一平台发送与回执 | 未来 Gateway 复用发送链路；业务入口遵守 RuntimeFacade 合同 |
| `astrbot_compat/` | 现有 AstrBot 命令与 `@llm_tool` 工具 | 迁移按插件进行；同一插件只能有一个活动归属 |

启动接线已在 `bot.py::_bootstrap_capabilities`；WebUI 的 `webui/services/mcpmanage.py::apply_runtime` 也能管理 MCP runtime。配置和能力正文见[能力系统](../architecture/capability-system.md)。`McpBackend.is_live` 检查路由白名单，但 `resolve` 不检查，因此真正限制插件命令还需 Ligamina 服务端 allowlist；不能把 Stella 白名单描述成完整的权限沙箱。

### Ligamina

| 路径 | 已有合同 | 覆盖范围 |
| --- | --- | --- |
| MCP 命令 | `cmd.<host-id>.<command-id>`，通常输入 `{"arguments":"原生命令参数"}` | 每次建立独立临时私聊、普通权限、保留身份；结果收集在 Core 内闭环 |
| HTTP 事件 | `POST /v1/events`，显式 `target_host` | 原生 Host 收到映射后的平台事件 |
| Gateway | 注册、租约、claim、operation result | 客户端领取平台操作、执行并回写回执；未知结果不重放 |
| Host 生命周期 | 原生框架依赖锁、子进程监督、Host generation 目录替换 | 一个 Core 可配置多个 Host；插件配置更改需停启，不能假设热加载 |

三 Host 的锁定环境为 Python 3.12.14、Node 24.20.0、NoneBot 2.5.0、OneBot adapter 2.4.6、Koishi core 4.18.11、AstrBot 4.29.1。Stella 支持 Python 3.10 起，不能据此要求 Stella 主解释器跟随 Host 升级。[接入合同](https://github.com/Enoa-devteam/Ligamina/blob/5fead30abe8ebc2c4061f35fab2bcc2fd0bf51be/docs/guides/bot-integration.md)与[安装指南](https://github.com/Enoa-devteam/Ligamina/blob/5fead30abe8ebc2c4061f35fab2bcc2fd0bf51be/docs/guides/plugin-installation.md)分别定义调用和安装边界。

## 推荐结构

```mermaid
flowchart TD
  In[QQ 或 WebChat] --> Stella[Stella 接入与 RuntimeFacade]
  Stella --> Route[Router 与 Comes]
  Route --> MCP[现有 MCP Provider]
  MCP --> Core[Ligamina daemon]
  Core --> AB[AstrBot 原生 Host]
  Core --> KS[Koishi 原生 Host]
  Core --> NB[NoneBot 原生 Host]
  Core --> Result[文本工具结果]
  Result --> Stella
  Stella --> Out[统一 OutboundService]
  Stella -.显式插件事件.-> Core
  Core -.平台 operation.-> GW[Stella Gateway 扩展]
  GW --> Out
```

实线为首期能力工具路径；虚线为后续事件路径。两条路径共享可用的原生 Host，但各自保有调用、身份和结果合同。

Stella 继续独占 NapCat/OneBot 平台连接。工具调用只传完成任务所需的参数，不下发人格、完整聊天上下文、Mneme 数据库或模型密钥。事件路径按命令和订阅规则分发；一个事件先选定归属 Host，避免同时广播给三个框架、旧兼容层和 Stella 对话引擎造成重复回复。插件命令可用显式前缀或管理页映射解决重名，名称不能仅按显示名去重。

### 首期配置形态

使用常驻 daemon 的 `http://127.0.0.1:<port>/mcp`，由 Corona 或部署层唯一托管。Stella 的 MCP Manager 只连接端点，不再启动第二个 stdio Core。开发原型可以先手动启动 daemon；交付时增加进程所有权、端口探测、ready/degraded、停止与恢复合同。

以下是 **Stella 端配置草案**，不是可直接执行的三生态安装包。工具名必须替换为实际 `tools/list` 结果；中文命令经上游清洗并带摘要，不能自行猜名字。

`STELLA_HOME/config/mcp.toml`：

```toml
[servers.ligamina]
enabled = true
transport = "streamable_http"
url = "http://127.0.0.1:26780/mcp"
auth_env = "LIGAMINA_STELLA_CLIENT_TOKEN"
allowed_tools = ["cmd.koishi.echo"]
connect_timeout = 10.0
call_timeout = 40.0
max_output_chars = 12000
```

另外显式开启 Stella `MCP_ENABLED=true`，并提供客户端 token 环境变量。凭据值不写进能力声明。40 秒是相对于上游命令路径约 30 秒 deadline 留出传输余量的初始选择；还需与 Comes 单工具和总任务超时共同验收。

`STELLA_HOME/config/capabilities/ligamina.toml`：

```toml
[[capability]]
id = "ligamina.echo"
description = "使用已安装插件回显指定文本"
examples = ["用插件回显你好"]
keywords = ["插件回显"]
direct_reply = "tool_output"
providers = [{ kind = "mcp", server = "ligamina", tool = "cmd.koishi.echo" }]
```

`koishi` 是此例的 Host ID；实际可配置 `astrbot`、`koishi`、`nonebot` 三个 Host，并在一个 MCP server 下选择各自工具。插件本身必须先安装、锁依赖、加载成功并注册命令；这份 TOML 不安装插件。上游 daemon 还要配置 `mcp_client_id`、client Bearer 凭据、hosts 和 `command_tools.enabled/allow`；当前 schema 的样例也包含惰性的 Gateway 注册项，MCP 调用不需要启动平台 Gateway。完整 daemon schema 以[configure.py](https://github.com/Enoa-devteam/Ligamina/blob/5fead30abe8ebc2c4061f35fab2bcc2fd0bf51be/samples/plugin-installation/configure.py)为准。

Stella 内部会把远程工具名中的点改成下划线，因此 `cmd.koishi.foo.bar` 与 `cmd.koishi.foo_bar` 会产生相同的清洗结果；拼接 server 名后也可能超过模型工具名长度。P0 选择短且不冲突的工具名，P2 建立稳定且可逆查找的唯一映射与冲突检查。插件之间依赖冲突时拆成多个 Host/profile，不要求一个生态的全部插件共用一份依赖环境。

## 插件兼容性与缺口

| 插件行为 | MCP 首期 | 后续工作 |
| --- | --- | --- |
| 普通文本命令、计算、离线小游戏 | 适合优先验证 | 每生态选择精确版本，验证参数、结果与三 Host 同时运行 |
| NoneBot `on_message`、正则、关键词 matcher | 不自动成为命令工具 | 使用事件路径；上游只发现 `on_command/on_shell_command` |
| 群权限、成员信息、引用消息、跨轮交互 | 虚拟临时私聊不能还原真实群身份和持续会话 | 可信身份映射、所需平台只读操作与会话生命周期 |
| 图片、语音、文件、合并转发 | 现有 Stella MCP 链路只消费文本 | 结构化结果、受限资源引用、大小/类型校验和 Outbound 消息映射 |
| 订阅推送、定时器、命令结束后发送 | 不计入本次工具调用结果 | Gateway、持久化目标、重启恢复与投递账本 |
| AstrBot 仅 `@llm_tool` 的插件 | 不保证成为 `cmd.*` | Host 的命令发现只扫描 command filter；工具 inventory 不等于可调用 MCP tool |
| 依赖 AstrBot 自带 LLM、远程 t2i、完整 Dashboard | 当前 headless profile 不提供完整应用环境 | 按插件单独设计服务；Host 强制关闭 provider、远程 t2i、遥测与 Dashboard |
| Koishi 依赖 database、browser、console 等服务 | 不能由安装 npm 包推导可用 | 明确 profile 的服务依赖；必要时拆分 Host |
| 天气、搜索、HTTP/API、远程渲染类第三方插件 | 当前禁网 Worker 会阻止直接联网 | 网络代理/授权出口是独立工程；不能默默关闭隔离或把目录插件改 trusted |
| 需要持久化本地状态的第三方插件 | 当前样例的 tmpfs 状态可在退出后消失 | 在上游隔离合同内设计持久化通道；只指定 STELLA_HOME 目录不能解决 Worker 写权限 |

命令发现依据：[NoneBot commands.py](https://github.com/Enoa-devteam/Ligamina/blob/5fead30abe8ebc2c4061f35fab2bcc2fd0bf51be/hosts/nonebot/ligamina_nonebot/commands.py)、[AstrBot commands.py](https://github.com/Enoa-devteam/Ligamina/blob/5fead30abe8ebc2c4061f35fab2bcc2fd0bf51be/hosts/astrbot/ligamina_astrbot/commands.py)。AstrBot 运行限制见[lifecycle.py](https://github.com/Enoa-devteam/Ligamina/blob/5fead30abe8ebc2c4061f35fab2bcc2fd0bf51be/hosts/astrbot/ligamina_astrbot/lifecycle.py)。MCP 返回既有插件文本也有结构化结果，见[mcp.rs](https://github.com/Enoa-devteam/Ligamina/blob/5fead30abe8ebc2c4061f35fab2bcc2fd0bf51be/crates/ligamina-cli/src/mcp.rs)；Stella 当前只保留前者。

“三生态”应表示能运行三种原生 Host，并有逐插件验收清单，不能表示三个插件商店全集兼容。上游全目录兼容和真实平台投递尚未声明；0.1.0 发布包仅包含 NoneBot/Koishi，AstrBot 需源码 Host。Linux 发布容器没有 Docker socket，不能据其启动内部 fixture 推断能够创建第三方隔离 Worker；Windows 原生第三方隔离准入仍阻塞。初期完整三生态验证选择 Linux/WSL 源码 Core 加独立 Docker Worker，Windows 产品体验另行验收。[发布范围](https://github.com/Enoa-devteam/Ligamina/blob/5fead30abe8ebc2c4061f35fab2bcc2fd0bf51be/docs/releases/0.1.0.md)、[隔离合同](https://github.com/Enoa-devteam/Ligamina/blob/5fead30abe8ebc2c4061f35fab2bcc2fd0bf51be/docs/adr/0003-host-trust-and-isolation.md)。

## 现有桥接原型的处理

`extensions/ligamina_bridge/__init__.py` 是本轮开始前已有的未跟踪文件，保持原样。源码显示它默认关闭，只允许一个账号、一个 `target_host`、群白名单与文本发送；触发 `!ligamina` 后把输入改成 `echo <payload>`，属于旧 smoke 接线，不是通用插件分发器。它使用 `priority=1, block=True`，启用后会占有匹配事件；当前 claim/result 轮询也不能直接当成已完成的故障恢复方案。

上游 [ADR 0002](https://github.com/Enoa-devteam/Ligamina/blob/5fead30abe8ebc2c4061f35fab2bcc2fd0bf51be/docs/adr/0002-plugins-as-tools.md)已记录 2026-11-07 退役 Stella 专用 bridge，改为通用 MCP 命令与事件/Gateway 协议。首期不启用旧桥。以后做 Gateway 时可以参考其稳定事件 ID、群/账号约束、统一发送和 unknown 回执设计，但必须重新按最新协议实现并测试，尤其是发送完成但回写失败时只能重写同一回执，不能重新发送。

旧 `astrbot_compat` 保留现有插件，新增插件优先进入 Ligamina；对同一插件登记 `backend=compat|ligamina` 和唯一活动归属。停旧实例、备份并转换配置/状态、启新实例、行为验收后才算迁移完成。不要在同一个 `data/plugins` 目录上启动两个加载器。

## 分阶段实施与验收

| 阶段 | Stella 侧候选改动 | 完成条件 |
| --- | --- | --- |
| P0 三 Host 原型 | 隔离配置和能力 TOML；原则上无需改 Router/Comes | 一个 daemon 同时加载三 Host；每生态一个固定版本离线文本插件；发现、调用、停用和重启恢复通过 |
| P1 托管与交付 | Corona/部署层、发布清单、WebUI MCP 管理复用 | 固定 Core/Host/插件版本及哈希；安装、升级、数据恢复、退出清理；Host 故障只使相关能力 degraded |
| P2 能力目录 | `capability/loader.py`、inventory、管理面中的显式导入 | 中文语义声明、白名单、命令重名/中文名/超长名、目录变化与失效工具验证；导入需审阅，不自动路由全部插件 |
| P3 事件 Gateway | `extensions/`、`core/transport/`、必要的接入归属合同 | 群/私聊可信身份、单次处理与发送；租约接管、Core 重启、重复事件、发送后崩溃与回执重试负例通过 |
| P4 富媒体与状态服务 | MCP Result/消息资源映射、受限持久化与网络服务 | 图片/文件端到端；资源失效与越权负例；持久化恢复与联网插件分别验收 |
| P5 迁移与产品认证 | 插件后台归属与管理、旧兼容层迁移工具、发布资产 | 代表性插件矩阵、真实模型路由、QQ/WebChat 收发、Windows 干净 VM 各自签收 |

P0 的 fixture 只能证明协议和接线；至少再选择每生态一个真实第三方插件，并单独标明命令型/事件型。`nonebot-plugin-autohelp` 是上游现成的事件验证样例，不适合充当 `tools/list` 命令工具。联网插件不能用离线 echo 的通过替代。上游样例见[三 Host 安装样例](https://github.com/Enoa-devteam/Ligamina/blob/5fead30abe8ebc2c4061f35fab2bcc2fd0bf51be/samples/plugin-installation/README.md)。

数据布局建议把程序包与 `STELLA_HOME/ligamina/` 下的 Core 账本、受控配置、插件 profile 元数据分开；每 Host/插件有独立状态。此布局是 Stella 侧设计，不意味着上游 untrusted Worker 已支持可写持久化。首期不改 Mneme schema。回滚时关闭 MCP server/能力声明并停止托管 Core；Stella 对话和记忆继续运行，已发生的平台副作用不通过重发“回滚”。

## 图分析与验证证据

使用 GitNexus 1.6.12。Linux runner 无法接受现有 Windows 绝对路径元数据，回退 Windows Node 与已安装 CLI；没有重写 `.gitnexus` 路径。Windows query 已执行，但 FTS 扩展加载失败并返回空，随后使用 context/impact 和源码补证。

| 分析目标 | upstream 结果 | 直接调用或引用与流程 |
| --- | --- | --- |
| `start_mcp_runtime` | LOW，3 impacted，2 direct | `bot.py::_bootstrap_capabilities`、`mcpmanage.py::apply_runtime`；影响 `mcp_apply` 流程族 |
| `McpServerManager` | LOW，10 impacted，4 direct | 类级引用结果不代替其动态方法调用审查 |
| `content_to_text` | LOW，3 impacted，1 direct | `_call_once` → `call_tool` → `McpFunctionTool.call` 上游链；图流程数为零，源码与调用边补证 |
| `feature_list.json`、`session-handoff.md` | 各 LOW，19 impacted，2 direct，0 processes | `AGENTS.md`、`docs/agent/workflow.md` |
| `progress.md` | MEDIUM，29 impacted，5 direct，0 processes | `AGENTS.md`、workflow、两份 AstrBot 多平台计划、文档整理报告 |
| 本研究报告新路径 | UNKNOWN | 图中尚不存在；文本检索无既有引用，创建后核对链接 |

索引提交与 Stella HEAD 均为 `bc17582`，初次 status 报 9 changed/2 added 的内容漂移，集中于既有文档、授权和状态文件。首次刷新完成图构建后因 `Stella_project` 别名已被另一 worktree 占用而退出 1；改用 `analyze --index-only --workers 1 --pdg --name Stella_project_root` 重跑成功，退出 0：2281 files / 129410 nodes / 326089 edges / 1298 clusters / 782 flows。后续明确用仓库绝对路径选择本工作区，复查 `start_mcp_runtime` 仍为 LOW / 3 impacted / 2 direct。

图本身保留提取限制：66 个大文件跳过，3607 个候选入口未进入排名，45 个 walk 受预算截断，25 条 trace 达深度上限，1169 个 callee 被分支上限排除；FTS 仍不可用。这些是索引覆盖限制，不能由下述变更检查的完整输出消除。

`detect_changes(scope=all)` 得到 13 files / 21 symbols / 0 affected processes / LOW；`scope=compare, base_ref=main` 得到 28 / 86 / 11 / HIGH，后者包含分支既有业务差异。CLI 格式化器固定只显示前 15 个符号，因此另用其同一个 `LocalBackend.callTool` 接口重跑并保留结构化结果：21/21 与 86/86 符号、0/0 与 11/11 流程清单齐全，无 error、partial 或 truncated 标记。未跟踪的新报告不由该 Git diff 扫描覆盖，另行校验配置与链接；没有把零流程当作没有风险。上述结果不外推为尚未实施代码的安全结论，后续每个代码包编辑前重跑精确 upstream impact。

文档基线：Windows `.venv/Scripts/python.exe scripts/check_docs.py` 为 131 files / 1423 local links / 577 migration anchors / 0 errors。两个 TOML 草案解析通过；现有 `load_mcp_configs` 接受示例配置，校验无问题，允许/拒绝工具及 40 秒超时断言通过；能力 provider 结构通过检查，未加载到运行时。报告两条本地链接另行检查通过。尝试运行三个现有 MCP 定向测试文件时，当前 `.venv` 缺少 pytest，命令退出 1，未执行测试；未为文档研究安装项目依赖。通过 `stella_bootstrap.home.resolve(create=False)` 确认当前便携数据根为项目内 `StellaData`，验证只用临时文件。本轮没有运行 Ligamina Hosts、模型、QQ、WebChat 或 Windows VM，也没有访问生产聊天、数据库或配置内容。

本轮仅新增研究报告与任务状态记录，保留原有修改和旧桥接原型。最终文档、JSON、diff 和图变更检查结果记录在 [progress.md](../../progress.md) 的同日条目。
