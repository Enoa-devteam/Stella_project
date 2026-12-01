# GitNexus 工程计划：Mneme SQLite + Markdown 双存储

> 日期：2026-12-01；状态：IMPLEMENTATION CODE COMPLETE / PR #242 OPEN；最新 head `962cbb7` 的 17 项 hosted checks 全绿，等待 review；未验证的发布包、隔离迁移/恢复与 Rust retrieval parity 已登记到 Issue [#243](https://github.com/Enoa-devteam/Stella_project/issues/243)，真实部署验收仍 NOT READY。
> 计划初始基线：分支 `fix/issue-136-memory-write-path`，HEAD `bc17582`。实施 PR 基线：`origin/main`，HEAD `28c714c1`。
> GitNexus：CLI 1.6.12；计划分析使用别名 `Stella_mdplan_20261201`，实施复核使用 `Stella_mneme_dualstore_exec_20261201`。
> 本计划只建立工程范围和验收合同；没有改业务源码、访问实际 STELLA_HOME 或读写生产数据库。

## 1. 目标与决策

让已晋升的长期记忆既能以 Markdown 在用户数据目录中查看、修改，也能继续由 Stella 当前 SQLite 检索链路使用。一个记忆始终只有一个稳定 ID 和一条逻辑历史；SQLite 与 Markdown 由同步协调器维护，不允许两个独立写入方静默覆盖彼此。

第一版范围限定为 `memories` 中的长期记忆，包括 SPACE 和 PERSON 归属。SQLite 继续持有结构化状态、所有权、受众、来源证据、生命周期和 RAG 索引；Markdown 是可编辑的人类界面。Markdown 的正文修改会作为人工整理的新版本导回 SQLite，不能改写或伪造原聊天证据。

以下内容不导出到 Markdown：原始聊天、`memory_candidates`、证据正文和来源 ID、checkpoint、会话状态、检索缓存、主动参与/配额数据、凭据和配置。它们继续按现有 SQLite 与 STELLA_HOME 边界管理。

## 2. 当前源码合同

| 能力 | 当前事实 | 计划约束 |
| --- | --- | --- |
| 正式包 | `mneme/` 是记忆实现；`memory/*` 为同模块身份兼容别名 | 新模块放入 `mneme/`，并补兼容导入/CLI 跳板 |
| 持久化 | `DB_PATH` 默认指向 `STELLA_HOME/memory/agent_memory.db` | Markdown 位于用户数据根，例如 `STELLA_HOME/memory/notes/`；不放程序安装目录 |
| 记忆写入 | `MemoryManager.process_new_candidates()` 在候选审核后走 Python 或可选 Rust 晋升；Python 路径创建/合并 `memories` 并同步 FTS | 用数据库事务内的 outbox/触发器覆盖两种后端，不只挂在一个 Python 回调上 |
| 检索 | `mneme.retrieval_v2.retrieve_memories()` 经过权限范围、候选取数、Policy 排序和可选 native backend | Markdown 不另造检索器；导入后的记忆仍由现有 SQLite RAG 查询 |
| 缓存/索引 | `memory_scope_versions` 和 `bump_memory_history()` 参与记忆历史版本与缓存失效；FTS 更新在写入路径维护 | 人工修改、归档和恢复必须刷新 FTS、embedding 相关状态及作用域缓存 |
| Backend 合同 | 当前 Python/native 为 schema 24、backend API 4；native 严格校验 schema | 采用同库 outbox 时升 schema 25；同步更新 Python/Rust 常量并重建 wheel。若 API 未变，API 号仍为 4 |
| Markdown 现状 | 搜索未发现记忆 Markdown 同步实现；已有 `.md` 用途包括人格文件、日志和评测材料 | 不复用 `memory/SYSTEM.md`，不把普通日志当作可检索记忆文件 |

事实入口：[Mneme 架构](../architecture/mneme.md)、[记忆系统](../architecture/memory-system.md)、[数据库迁移约定](../development/database.md)、[Python/native 合同](../development/contracts.md)、[Rust 记忆后端](../architecture/memory-rust-backend.md)、[数据边界](../agent/boundaries.md)。

## 3. GitNexus 图分析与源码补证

索引结果：`analyze --index-only --workers 1 --pdg --name Stella_mdplan_20261201 --default-branch main` 成功，81.6 秒；129,381 nodes、326,044 edges、1,298 clusters、782 flows。`status --repo /mnt/e/stella/stella_project` 显示索引 commit 为 `bc17582`。

| upstream impact 目标 | GitNexus 结果 | 直接调用者 / 受影响流程 | 计划含义 |
| --- | --- | --- | --- |
| `MemoryManager.process_new_candidates` | **HIGH**，7 impacted；lower-bound；2 direct、2 processes、3 modules | `MemoryConsolidator._consolidate_group_core`、`scripts/validate_rust_fullchain.py:_run_promotion`；`consolidation_drain_job`、`scripts/eval_memory_replay.py:main`。索引有 6 个因 receiver 类型不明而丢失的调用点 | 不在晋升总入口直接做文件 I/O；数据库 outbox 提交后异步导出 |
| `MemoryManager._create_memory` | **HIGH**，4 impacted；exact；1 direct、3 modules | `_process_new_candidates_python` → `process_new_candidates` → consolidation / fullchain | 新建长期记忆需被同步捕获；不得改变 Gate 1 或晋升门槛 |
| `MemoryManager._merge_into_memory` | **HIGH**，4 impacted；exact；1 direct、3 modules | `_process_new_candidates_python` → `process_new_candidates` → consolidation / fullchain | 内容合并需要递增版本并重写对应 `.md`；保留原 evidence lineage |
| `retrieve_memories` | **CRITICAL**，26 impacted；exact；9 direct、4 processes、6 modules | `memory_eval.runner:run`、`core.planner:maybe_plan`、`scripts/eval_memory_replay:main`、`proactive_eval.b05:run`，另有 preprocessor、capability hook、Python/Rust backend | 尽量不改检索入口；Markdown 同步后只让现有 SQLite RAG 看见新内容。若未来必须改此符号，实施前重新 impact 并提示 CRITICAL |
| `bump_memory_history` | **HIGH**，17 impacted；exact；5 direct、3 modules | Python/Rust 晋升、压缩、db cleaner；间接到 bot 和 WebChat 路径 | 复用现有版本失效合同，不能自行增加一套不一致缓存 |
| `migrate_to_latest` | LOW，3 impacted；exact；1 direct | `deploy.migrate:_migrate_database` → deploy 命令 | schema 25 要经正式迁移入口、备份和旧库夹具回归 |
| `RustMemoryBackend.promote` | **UNKNOWN**，0 resolved callers；index boundary 另报告 1 个 receiver 类型不明的调用点 | 图结果不足以说明未使用；源码搜索确认 `mneme/memory_manager.py` 中有 `backend.promote(request)` 调用 | 按 UNKNOWN 处理；计划要求 native/Python 双后端验证，不能按零调用者豁免 |
| `memory_rust.selector._validate_native` | LOW；1 direct | `RustMemoryBackend.__init__` | schema 25 与旧 wheel 不匹配时继续 fail-closed；发布新 wheel，不跳过合同校验 |

图谱限制必须保留：分析跳过 66 个大文件；流程摘要报告 3,607/3,807 候选入口未进入排序，45 条 walk 被预算截断、25 条 trace 达深度上限、1,169 个 callees 被跳过；跨语言 property linking 有 370 个未连边读写点。GitNexus generic query 返回空 process 列表时，以针对性 `context`/`impact` 和源码检查补证；缺少边不等于没有调用者。HIGH/CRITICAL 风险不因 `riskSharedAxes` 较低而降低。

核心命令与结果：

```text
node .gitnexus/run.cjs analyze --index-only --workers 1 --pdg --name Stella_mdplan_20261201 --default-branch main
node .gitnexus/run.cjs context process_new_candidates --repo Stella_mdplan_20261201 --file mneme/memory_manager.py
node .gitnexus/run.cjs impact process_new_candidates --direction upstream --repo Stella_mdplan_20261201 --file mneme/memory_manager.py
node .gitnexus/run.cjs impact _create_memory --direction upstream --repo Stella_mdplan_20261201 --file mneme/memory_manager.py
node .gitnexus/run.cjs impact _merge_into_memory --direction upstream --repo Stella_mdplan_20261201 --file mneme/memory_manager.py
node .gitnexus/run.cjs context retrieve_memories --repo Stella_mdplan_20261201
node .gitnexus/run.cjs impact retrieve_memories --direction upstream --repo Stella_mdplan_20261201 --file mneme/retrieval_v2.py
node .gitnexus/run.cjs impact bump_memory_history --direction upstream --repo Stella_mdplan_20261201 --file mneme/cache_keys.py
node .gitnexus/run.cjs impact migrate_to_latest --direction upstream --repo Stella_mdplan_20261201 --file mneme/schema.py
node .gitnexus/run.cjs impact promote --direction upstream --repo Stella_mdplan_20261201 --file memory_rust/selector.py
```

第一次分析尝试使用既有别名 `Stella_project`，因另一 checkout 占用该注册名而在注册阶段失败；没有据此使用失败索引，改用唯一别名完整重建成功。分析器身份/PDG 模式变化触发全量重建。

### 实施基线复核（2026-12-01）

新 PR 从 `origin/main` `28c714c1aacd571fa34273b016611832172b437a` 开始。相较初始计划基线，94 个已合并提交中，`mneme/` 和 `memory/` 记忆业务源码无差异；Rust memory crate 更新了 MSRV 与依赖锁文件。针对新基线重新索引：130,160 nodes、327,653 edges、1,288 clusters、788 flows，index status 为 current、无 incomplete reason。

新基线 upstream impact 复核：`process_new_candidates` HIGH / 7 impacted / lower-bound / 2 direct / 2 processes / 3 modules（6 个 receiver 类型不明的调用未连边）；`_create_memory` 与 `_merge_into_memory` 均 HIGH / 4 impacted / exact / 1 direct / 3 modules；`retrieve_memories` CRITICAL / 26 impacted / exact / 9 direct / 4 processes / 6 modules（`memory_eval.runner:run`、`core.planner:maybe_plan`、`scripts/eval_memory_replay:main`、`proactive_eval.b05:run`）；`bump_memory_history` HIGH / 17 impacted / exact / 5 direct / 3 modules；`migrate_to_latest` LOW / 3 impacted / exact / 1 direct；Rust `promote` UNKNOWN / 0 resolved，另有 1 个 receiver 类型不明的调用点，源码核实 `mneme/memory_manager.py:587` 仍通过 `backend.promote(request)` 调用。另对 `_migrate`、`run_migrations` 和 `create_memories_table` 分别取 impact：均 HIGH（8、8、24 impacted）；`_validate_native` 与 native `ensure_supported` 均 LOW。schema / backend schema 常量与迁移 registry 的 impact 为 UNKNOWN，源码搜索确认 Python schema v24、Python/Rust native schema v24、API 4 和 selector 引用均存在。HIGH/CRITICAL 不用低 `riskSharedAxes` 抵消。

执行基线图限制：跳过 67 个大文件；3,636/3,836 个候选入口未被流程排序选中，45 条 walk 被预算截断，33 条 trace 达深度上限，1,169 个 callees 被跳过；379 个跨语言字段读写未连边。`query` 对 memory write/schema 概念返回空或无关流程，故以 `context` / `impact` 和上述源码搜索补证；图中无边不当作未使用证明。实现继续避免修改高风险检索入口与晋升闸门。

## 4. Markdown 文件与同步合同

拟定文件布局：

```text
STELLA_HOME/memory/notes/<opaque-scope-key>/<memory-id>.md
```

scope 目录和文件名不得暴露 QQ/WebChat 原始用户 ID；文件只包含该记忆当前可展示的陈述，不包含原文证据或可回查的消息 ID。文件头由 Stella 生成，例如：

```yaml
---
stella:
  format: 1
  memory_id: "<stable-opaque-id>"
  revision: 12
  scope_ref: "<opaque-scope-key>"
  type: PREFERENCE
  content_sha256: "<sha256>"
---
```

正文是长期记忆的当前内容。第一版只接受正文修改和显式归档动作；ID、scope、owner、subject、audience、source/evidence、verification 状态和版本字段为受保护字段。未知格式、重复 ID、路径越界、符号链接逃逸、冲突 scope 或坏 front matter 一律隔离并报告，不猜测修复。

同步语义：

1. SQLite 提交一个影响可见记忆的变更时，事务同时写入 outbox；后台 worker 再以临时文件 + 原子替换更新 Markdown。只改 `last_accessed_at` 不应触发导出。
2. 导入时比较上次共同确认的 revision/hash、SQLite 当前内容和 Markdown 正文。单侧变化可幂等应用；两侧均变化时进入 conflict，不采用 last-write-wins。
3. Markdown 正文应用为带来源标记的人工整理版本。保留原 evidence、作者、来源消息和授权记录；通过受控数据库服务更新，不直接重建或伪造候选。
4. 文件删除只形成待确认的 archive 操作；apply 后在 SQLite 归档并写 tombstone，保留可恢复历史，阻止下一次扫描复活。
5. outbox 重试按 memory ID + revision 去重。进程中断、文件写失败、SQLite 锁冲突或部分同步之后，下一轮扫描可继续收敛；错误状态保留，禁止静默丢弃。
6. 默认模式为 `off`。建议配置 `MEMORY_MARKDOWN_SYNC_MODE=off|export|sync`，其中 `sync` 必须显式启用；CLI 默认 dry-run，写入需 `--apply`。首版以显式命令为主，自动启动扫描/轮询作为受配置控制的后续能力。

推荐在 schema 25 中增加 `memory_markdown_sync_state`、`memory_markdown_outbox`、`memory_markdown_revision_log` 与单行同步租约表：state 保存共同 revision/hash 与相对路径，outbox 每个 memory ID 合并为一个待处理事件，revision log 仅留 old/new hash、revision、操作来源和时间，不保存正文、原始消息或平台 ID。SQLite trigger 捕获 `memories` 的 insert、正文/类型/状态/归属列更新和 delete；trigger 在同一数据库事务提交，覆盖 Python 与 Rust 写入。同步命令完整扫描当前 active rows 作为正确性兜底，以发现 scope/audience 等字段变更及漏掉的事件。启用状态默认关闭。人工导入由新 `mneme/markdown_sync.py` 服务做 revision/CAS、人工来源审计、FTS/embedding/cache 更新。同步器不得插入 `memory_candidates`，也不得降低晋升门槛。

## 5. 工作包与依赖

| WP | 交付与目标边界 | 验收 / 依赖 |
| --- | --- | --- |
| WP00 合同冻结 | 锁定 v1 范围、front matter、可编辑字段、archive/conflict 行为、文件权限、开关和备份恢复；文件：本计划及后续 architecture/development 文档 | 决策已记录；不读生产库。按用户新指令开启独立 worktree/PR，`MNEME-MARKDOWN-DUAL-STORE-IMPL` 成为唯一 active feature；AOEDE benchmark 因调用预算/评分设计/平台授权缺口保持 `blocked` |
| WP01 格式与只读导出 | 新建 `mneme/markdown_sync.py` 的规范化序列化、scope 路径解析、dry-run/export；补 `memory/markdown_sync.py` 兼容入口和隔离夹具 | 从临时 schema 24 库导出 active memories；同库两次结果字节稳定；不改 SQLite 业务数据 |
| WP02 v25 outbox/ledger | `mneme/schema.py`、`mneme/migrations.py` 增加迁移、sync state/outbox/revision log/租约与受限 trigger；更新 migration fixture | v24→25 dry-run/backup/apply/重跑/失败回滚；旧行数量、ID、owner/audience 不变；无正文和 raw ID 写入账本 |
| WP03 双向同步 | 解析与验证 Markdown 正文，revision/CAS、人工整理来源、冲突文件、删除待归档、恢复与重试 | 编辑单条 md 后导入 exactly-once；双侧并发编辑保留两边；坏文件不污染 DB；重复运行零重复行 |
| WP04 RAG 与生命周期接线 | 更新导入记录的 FTS、embedding 内容版本、`bump_memory_history`/scope cache；确保晋升、合并、压缩、配额归档、人工归档都能生成正确 outbox 状态 | 导入结果可经 Python/Rust 检索；变更/归档不残留旧 FTS/缓存、不跨 scope 泄漏 |
| WP05 操作入口与文档 | 提供 `python -m mneme.markdown_sync export|sync|conflicts|resolve`，dry-run 默认；配置样例和中英文架构/数据库/源码合同更新 | 配置默认 off；命令路径、退出码、恢复说明经文档门禁 |
| WP06 Native/release 兼容 | 同步 `mneme/schema.py`、`memory_rust/backend.py`、`memory_rust/native/src/schema.rs` 的 schema 25；API 只有实际变更才升号；重建 wheel/发布负载 | Python 与 Rust schema 常量相等；当前 wheel 导出新 schema；auto/strict/旧 wheel mismatch 行为明确；临时库 native fullchain/parity 通过 |
| WP07 隔离验收与渐进启用 | 临时 `STELLA_HOME` 实测；导出旧库前先 preview/backup；实现按 home opt-in 和可恢复关闭 | 文档、pytest、Ruff、cargo、migration、parity、package 验收全有记录；真实 QQ/模型不作为同步单测替代 |

依赖顺序：WP00 → WP01；WP00 → WP02；WP01 + WP02 → WP03；WP03 → WP04；WP02/WP04 → WP05/WP06；WP01–WP06 → WP07。每个代码包开始前重新运行目标符号 upstream impact，HIGH/CRITICAL 须先提示并拆出可审查工作包；UNKNOWN/零边必须源码补查。每个包结束后运行 GitNexus `detect-changes --scope all`，回归审查使用 `--scope compare --base-ref main`；若 partial/truncated 则重跑，不把 0 当作干净结果。

## 6. 迁移、兼容与回滚

- schema 24→25 只新增同步状态/outbox/revision log/租约/trigger，不搬移既有记忆；遵守每次 schema +1 都新增版本化 `migrate_v25` 与旧库夹具的项目规则。
- schema 25 必须同步 `memory_rust/backend.py` 与 Rust `schema.rs`。当前 API 4 可保持不变的前提是 native 请求/响应协议不变；wheel 必须重建并核验导出常量。旧 wheel 在 `auto` 下按现有规则回退 Python，在 `rust/strict` 下拒绝加载，不能放松 selector 检查。
- 默认 mode=off，不自动生成 Markdown，不导入修改。schema migration 是应用升级的一部分，仍需先在 v24 fixture 和隔离副本演练，保留自动备份和可校验恢复点。
- 关闭功能时停止 worker，不删除 `.md`、outbox 或历史。SQLite 是完整操作状态的恢复来源；恢复时可从 DB 重新导出，但已应用的人工正文版本必须仍在 DB 中。
- schema 不做盲目降级。若发布回退到不识别 schema 25 的旧程序，按备份恢复演练决策；不得用删除主库或覆盖文件解决兼容问题。

## 7. 验收矩阵

1. **格式**：UTF-8/中文、CRLF/LF、正文包含 Markdown 标记、front matter 非法、重复 ID、路径遍历和 symlink 逃逸；非法项可定位、可隔离。
2. **幂等与冲突**：初始 export、未改动 sync、md-only edit、DB-only promotion/merge、两边并发修改、删除/重建文件、重复 apply、失败后恢复。
3. **归属与隐私**：SPACE/PERSON、private-only/shared audience、同 ID 不同 owner、scope 文件隔离；无 raw platform ID、原聊天、证据正文泄漏到文件名/元数据/outbox/日志。
4. **RAG 一致性**：人工修改经 `retrieve_memories` 与 FTS 查询返回更新内容；旧内容不再返回；embedding/content cache 版本正确；查询 scope 与现有权限合同一致。
5. **生命周期**：新晋升、相似合并、压缩/改写、quota archive、显式恢复、用户归档、取消同步后重新启用，均不会重复、复活或误删。
6. **迁移/backend**：v24→25 老库 fixture、dry-run/apply/重复迁移/故障回滚、Python backend、Rust backend、旧 wheel mismatch、重建 wheel 的 schema 导出、fullchain 与 parity。
7. **门禁**：`python3 scripts/check_docs.py`、`git diff --check`、新模块/相关 Python tests、Ruff、native cargo tests、隔离 wheel fullchain、RAG benchmark/parity；目标提交 CI 和真实部署验收分开记录。

## 8. 完成标准与未覆盖范围

计划本身完成标准：实现边界、图证据、风险、迁移合同、工作包依赖、隔离验证、回滚和明确验收均已写入本页；`feature_list.json`、`progress.md`、`session-handoff.md` 链接一致；文档与状态检查通过。计划完成不代表代码或产品效果完成。

实现完成标准：默认关闭且不触碰用户文件；显式同步可重复、可审计、可恢复；用户可直接修改长期记忆正文，修改能经过权限核验回到 SQLite 并保留证据 lineage；既有 RAG 仍以 SQLite 为检索输入；所有个人/空间隔离、native 合同、迁移、包和回滚门禁均通过。未完成任一必要门禁时保留 NOT READY。

WP00 冻结决定（2026-12-01）：v1 提供显式 CLI `export` / `sync` / `conflicts`，默认 dry-run 且 `MEMORY_MARKDOWN_SYNC_MODE=off`；不增加 WebUI 编辑器或常驻后台轮询，部署者可自行安排 `sync --apply`。Markdown 只允许编辑正文或提交显式 archive 动作；`user_profiles` / `atomic_facts` 不同步。文件放在 `STELLA_HOME/memory/notes/<scope-hash>/<memory-id-hash>.md`，scope 与文件名不暴露平台 ID。单实例命令通过数据库租约串行；过期租约可恢复。完整扫描 DB 是正确性兜底，trigger/outbox 负责降低待同步识别成本。冲突保留两侧原文并生成冲突记录，不采用 last-write-wins。

## 实施记录（2026-12-01）

执行分支 `codex/mneme-markdown-dual-storage` 基于 `origin/main` `28c714c1`，使用独立 Codex worktree；AOEDE benchmark 的代码、数据和报告所有权未改变。实现将同步保持为显式 CLI，不增加启动时文件 I/O 或后台轮询。

| WP | 实施状态与证据 |
| --- | --- |
| WP01 格式与导出 | 已完成：Markdown front matter、opaque scope/file key、私有目录/文件权限、默认 dry-run、幂等 export；兼容入口 `memory/markdown_sync.py`。临时库/目录覆盖于 `tests/test_markdown_sync.py`。 |
| WP02 schema/outbox | 已完成：schema 25 migration 新增 state、outbox、hash-only revision log、租约和记忆变更触发器；隔离 v24 fixture 验证原记忆数据保留与事件记录。 |
| WP03 双向同步 | 已完成：正文导入采用 CAS；并发两边变化写冲突副本，可用 `resolve` 显式接受 SQLite 或 Markdown；删除需显式 archive，保留文件；导出中断有恢复处理。SQLite 行被删除后，归档前校验 Markdown memory ID，且归档目标冲突时保留两边文件。 |
| WP04 RAG 接线 | 已完成 Python 路径：更新 FTS、scope/history cache 并通过 `retrieve_memories` 断言编辑后的正文可被现有 RAG 返回。native cargo 测试通过；Markdown 写入后的 Rust 检索 parity 尚未独立测量。 |
| WP05 CLI/文档 | 已完成：`export`、`sync`、`conflicts`、`resolve`；写入需 `--apply`，支持 `MEMORY_MARKDOWN_SYNC_MODE=off|export|sync`；中英文 Mneme、数据库、backend、配置和部署文档已更新。 |
| WP06 native 合同 | 已完成本地合同：Python/native schema=25、API=4；`cargo test --locked` 26 项通过；maturin 1.15.0 release wheel 构建后独立安装并确认导出 API 4/schema 25。Windows 发布 payload 与干净 VM 未验收。 |
| WP07 隔离验收 | 已完成本地隔离测试范围；未读取真实 `STELLA_HOME`、用户数据库、模型或 QQ。真实部署、发布包和 RAG benchmark/parity 仍是外部验收缺口。 |

本地门禁记录：定向 Python 回归 63 passed；包含 SQLite 行删除后的 Markdown identity mismatch 和 archive collision 保留用例。Rust `cargo test --manifest-path memory_rust/native/Cargo.toml --locked` 26 passed；Ruff、`scripts/check_docs.py`（131 files / 1460 local links / 577 migration anchors / 0 errors）、Rust fmt、message-flow `--check`、`git diff --check` 均通过。全量 Python 首次运行结果为 4,542 passed / 42 skipped / 2 failed：消息流 manifest 漂移已重生成并单独验证通过；另一个 `test_onebot_v11_real_group_event_routes_reply_to_same_bot_and_group` 受临时环境中 `arclet-alconna` / `nepattern` 类型不兼容影响。整套全量测试在 manifest 修复后未重跑，故全量 gate 仍 NOT READY。独立 wheel 检查确认构建和导出常量，不等同于 Windows payload/package 或 native RAG parity 验收。

GitNexus pre-edit impacts 与计划 §3 保持约束；实现未改 `retrieve_memories` 或晋升门槛。新 helper `_sync_deleted_database_rows` 的 GitNexus impact 返回 UNKNOWN/target not found；源码搜索确认它仅在 `mneme/markdown_sync.py` 的 `_run` 中调用，已由 identity mismatch 与 archive collision 回归覆盖。GitNexus 1.6.12 最终 `detect-changes --scope all`：33 files / 70 symbols / 0 affected processes / LOW；`--scope compare --base-ref origin/main`：同为 33 / 70 / 0 / LOW。均未返回 partial/truncated。按仓库门禁额外运行的 `--scope compare --base-ref main` 返回 191 files / 589 symbols / 34 affected processes / CRITICAL；核对发现本 worktree 的 PR 基线 `origin/main` / HEAD 为 `28c714c1`，本地 `main` 停在 `53fcbb6`，该结果含此前已合并的 173 个文件、325256 行新增差异，因此按 PR 实际目标再比 `origin/main` 作为范围判断依据，仍保留本地 `main` 累积风险结果供审阅。PR #242 提交 a539396 上的 GitHub CI 与 Dashboard CI（17 项 checks）全通过，含三版全量 Python、所有 Rust crates、Windows native reliability、公开 memory benchmark、文档、flow 与安全门禁。PR 等待 review；真实 QQ/model、Windows release payload/干净 VM 和 Markdown write-after-Rust retrieval parity 仍需后续验收。


跟进记录（2026-12-01）：为可执行地收敛剩余外部验收，提交 GitHub Issue [#243](https://github.com/Enoa-devteam/Stella_project/issues/243)，逐项要求干净 Windows VM 发布包核验、临时隔离 `STELLA_HOME` 的 v24→25 备份/恢复与同步操作演练，以及 Markdown 编辑后 Rust/native 检索与 scope 隔离验证。完成证据需回填 Issue；任何环境不可用项仍标为 NOT READY。该验收明确不读取生产用户目录或数据库。
