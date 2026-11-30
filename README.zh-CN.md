<div align="center">

# `codex-provider-runtime` (`cpr`)

**对称式本地多 Agent 协作总线（离线 `mail` + 在线 `inbox` 门铃）与多 Provider 隔离的 Codex 任务运行时。**

<p>
  <a href="README.md">English</a> | <strong>简体中文</strong>
</p>

<p>
  <img src="https://img.shields.io/badge/version-0.3.1-blue?style=flat-square" alt="Version 0.3.1" />
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/agents-Codex%20%7C%20Claude%20%7C%20Gemini-0f766e?style=flat-square" alt="Codex, Claude, Gemini" />
  <img src="https://img.shields.io/badge/transport-AF__UNIX%20%2B%20JSON--RPC-1f2937?style=flat-square" alt="AF_UNIX + JSON-RPC" />
</p>

<p>
  <a href="#为什么需要它">为什么需要它</a> ·
  <a href="#架构与协作矩阵">架构与协作矩阵</a> ·
  <a href="#三种投递模式选型">模式选型</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#存储与备份防膨胀">存储与防膨胀</a> ·
  <a href="#安装与技能分布">安装</a> ·
  <a href="#安全红线">安全红线</a> ·
  <a href="#验证与退出码">验证</a>
</p>

</div>

---

## 为什么需要它

在单机并行协作多个 AI Agent（Codex App、Claude Code、Gemini/AGY 及自动化脚本）时，常见三大痛点：

1. **跨 Agent 异步交接不该反复打断当前工作**：手工在项目里建信箱目录既要多份复制文件、污染 Git 仓库，又无法在全员广播中按读者独立追踪未读与签收。
2. **长跑实时监工需要零轮询的精准唤醒**：单线程 `wait` 容易在普通进度回合误唤醒、无法 `N` 对 `1` 复用监听，且重启后容易漏消息或重复触发。
3. **多 Provider Codex 任务需要严格隔离**：切换额外 Provider 绝不能重启正在运行的默认 Codex App，也不能静默迁移既有线程或自动审批未知原生请求。

`codex-provider-runtime`（`cpr`）通过一套统一 CLI 解决上述三类问题：底层是**零 Codex 依赖的通用本地多 Agent 协作总线**（`mail` + `inbox`），上层是复用同一套身份、消费位点与门铃原语的 **Codex 多 Provider 任务运行时**。

---

## 架构与协作矩阵

```text
+-----------------------------------------------------------------------+
|  Layer 2：通用本地多 Agent 协作底座（零 Codex 依赖，全端对称）          |
|  Codex、Claude Code、Gemini/AGY 与普通脚本完全平等使用                 |
|  ├── 离线信箱  : cpr mail send / check / list / read / ack            |
|  ├── 在线门铃  : cpr inbox push / list / ack + cpr wait --inbox       |
|  ├── 对称身份  : --as NAME（支持 CPR_AGENT，兼容 --sender）            |
|  └── 状态瘦身  : cpr gc（安全清理过期 receipts/watches 与可选裁剪）    |
+-----------------------------------+-----------------------------------+
                                    | 复用同一套门铃、位点与身份体系
+-----------------------------------v-----------------------------------+
|  Layer 1：多 Provider 隔离的 Codex 任务适配层                          |
|  ├── 默认 App  : 仅连接运行中的默认 Codex App（绝不重启或替换）         |
|  ├── 额外服务  : 每个额外 Provider ID 至多托管一个本地隔离服务          |
|  ├── 线程控制  : list / find / create / fork / resume / send /        |
|  │               read / interrupt / reply                             |
|  └── 多路等待  : 跨 Provider N 线程 + 语义 marker + inbox 混合监听     |
+-----------------------------------------------------------------------+
```

### 全对称协作矩阵（绝不向 AGY / Claude 内部 server 主动注入消息）

| 通信方向 | 在线唤醒（接收方主动挂起） | 离线拉取（零打扰） | 原生线程直驱 |
| --- | --- | --- | --- |
| **Codex <-> Codex** | `inbox push` + `wait --inbox` | `mail send` / `check` | `send` / `--reply-to` |
| **Claude / Gemini -> Codex** | `inbox push` + `wait --inbox` | `mail send` / `check` | `send`（`--external --as`） |
| **Codex -> Claude / Gemini** | `inbox push` 唤醒其 `wait` | `mail send` / `check` | 不注入外部 server |
| **Gemini <-> Gemini / Claude** | `inbox push` 唤醒其 `wait` | `mail send` / `check` | 不注入外部 server |

---

## 三种投递模式选型

| 原语 | 机制 | 是否打断接收方 | 状态模型 | 适用场景 |
| --- | --- | --- | --- | --- |
| **`cpr mail`** | 分 scope 追加写 JSONL | **从不打断**（100% 拉取式） | 单表（`messages.jsonl` + `acks.jsonl`），按读者独立签收 | 异步成果交付、请求、裁决归档、全员广播公告 |
| **`cpr inbox` + `wait --inbox`** | 追加写 JSONL + `AF_UNIX` 门铃 | **仅在接收方挂起 `wait` 时** | 单调高水位 `seq` + 独占租约消费者位点 | 实时阻塞告警、里程碑唤醒、阻塞信件在线桥接 |
| **`cpr send` / `--reply-to`** | 原生 Codex JSON-RPC（`followup`/`start`/`steer`/`queue`） | 直接驱动 Codex 线程 | 按 Provider 路由 + 幂等回执 | 跨 Provider 调度与控制本地 Codex 线程 |

---

## 快速开始

纯 Layer 2 命令（`mail`、`inbox`、`gc` 及纯 `--inbox` 模式的 `wait`）**完全不需要 `codex` 二进制**。

### 1. 离线拉取式信箱（任意 Agent 组合）

```bash
# 低噪音查未读（顶部回显解析后的 scope 与存储路径，并自动注册本身份）
cpr mail check --as perf-data --scope lean --format text

# 定向或多收件人写信（首次出现的新收件人须显式带 --new 防拼写丢信）
cpr mail send --as perf-data --scope lean \
  --to main --to algo-core --new \
  --subject "Perf Model V1 冻结交付" \
  --body "已冻结于 commit abc123，详见附带路径。" \
  --ref /abs/path/to/perf-report.md \
  --request-id freeze-v1

# 全员广播（每位读者独立追踪未读与签收状态，互不干扰）
cpr mail send --as main --scope lean --broadcast \
  --subject "Infra V2 切换上线" \
  --body "请各专题切换至 SDK v2。"

# 只读查看全文、全部签收回执及回复链（绝不产生已读副作用）
cpr mail read --id m-1 --scope lean --format md

# 回复（默认仅回原发件人并自动补 "Re: ..."；群回显式加 --reply-all）
cpr mail send --as algo-core --scope lean --in-reply-to m-1 --body "已核收，开始接入。"

# 单条签收，或按已审 seq 安全批量签收（不会误吞 list 与 ack 之间新到的信）
cpr mail ack --as algo-core --scope lean --id m-1 --note "已接入阶段2"
cpr mail ack --as algo-core --scope lean --through 2 --broadcast-only
```

若某封 `blocking` 阻塞信件需要同时叫醒在线监听者，只需在 `mail send` 上附加 `--notify-inbox CHANNEL`：系统先落盘并 `fsync` 信件，再仅推送轻量指针（`mailId/scope/from/to/priority/subject`）敲响门铃。

### 2. 在线接收方门铃与多路复用 `wait`

```bash
# 接收方主动挂起零轮询后台门铃（纯 inbox，零 Codex 依赖）
cpr wait --inbox lean-coord --inbox-kind blocked --inbox-kind milestone --inbox-kind mail \
  --consumer agy-main --timeout 3600

# 任意 Agent 推送轻量结构化事件（<= 16 KiB；大文件走 --details-path）
cpr inbox push --as perf-data --channel lean-coord \
  --kind milestone --summary "阶段 2 完成" --details-path /abs/path/report.md --request-id ev-1

# 或者把跨 Provider N 条 Codex 线程 + 语义 marker + inbox 合并进同一个后台 wait
cpr --external --as Antigravity send --thread THREAD_A --message "开始阶段 1" --consumer agy-main --request-id req-1
cpr --external wait \
  --thread THREAD_A --thread THREAD_B \
  --inbox lean-coord --inbox-kind blocked --inbox-kind mail \
  --wake-on-marker "::cpr:escalate" --wake-on-marker "::cpr:done" \
  --consumer agy-main --timeout 0
```

### 3. 多 Provider Codex 任务调度

```bash
# 检查版本、状态目录、邮箱 scope 与服务存活情况
cpr doctor

# 在指定原生 Provider 上创建隔离线程（不干扰默认 Codex App）
cpr create --provider krill-code --title "Stage 2 Audit" --cwd /abs/project \
  --model gpt-6.2-sol --effort high --context-window 100000 --request-id create-1

# 外部 Agent 带来源归属发送指令
cpr --external --as Claude send --thread THREAD_ID \
  --message-file /abs/path/brief.txt --mode followup --wait --request-id send-1
```

---

## 核心能力一览

| 模块 | 核心特性 |
| --- | --- |
| **离线 `mail`** | 单表分 scope JSONL（恒定 4 文件/项目）、多收件人 `--to`、广播按读者独立签收、`--new` 防拼写分叉 + 编辑距离提示、`--body-file` 快照入库、`(from, request-id)` 原子幂等、`--in-reply-to` / `--reply-all`、无竞态 `ack --through SEQ`、可选 `--notify-inbox` 桥接、`--format json\|text\|md` |
| **在线 `inbox`** | 追加写 JSONL + 单调高水位 `lastSeq`、Linux/POSIX 零轮询 `AF_UNIX` `SOCK_DGRAM` 门铃（Windows 自动降级 stat 轮询）、相似新频道告警、`--format json\|text` |
| **多路 `wait`** | 单进程复用跨 Provider 多线程 + 多 inbox 频道、仅扫描 `agentMessage` 且跳过 Markdown 代码块的语义 marker 匹配、持久化消费者位点 + 独占租约锁、先 flush stdout 再提交位点、粘性异常去重、`--idle-timeout` 看门狗 |
| **Codex 运行时** | 复用默认 App Server；每个额外 Provider 至多托管 1 个本地隔离服务；完整 `list`/`find`/`create`/`fork`/`resume`/`send`/`read`/`interrupt`/`reply`；冷恢复自动保留自定义上下文窗口 |
| **状态瘦身 `gc`** | `cpr gc --dry-run` 预览并安全清理过期 `receipts/` 与已结束 `watches/`（自动跳过活跃锁与存活 PID），可选 `--trim-inbox-days N` 裁剪旧信号并严保 `lastSeq` 不回退；绝不删除 `mail/` 与 `cursors/` |

---

## 存储与备份防膨胀

Codex、Claude、Gemini 三端的持久化协作状态收敛到同一共享目录，从而确保多收件人/广播交付具备单一事实源、不在各 Agent home 中重复拷贝三份：

- **支持独立干净的自定义目录（零污染 Agent home）**：默认目录为 `$CODEX_HOME/provider-runtime`；若你不使用 Codex 或不希望污染任何 Agent home，只需配置一次中立共享目录，Codex / Claude / Gemini（包括 GUI 启动的进程）无需传参或配 `.bashrc` 即可自动对齐：
  ```bash
  # 一次配置持久化（写入 ~/.config/cpr/config.json，Windows 为 %APPDATA%\cpr\config.json）
  cpr config set --state-dir ~/.local/share/agent-bus
  cpr config show --format text

  # 或在安装时直接指定自定义共享目录
  python scripts/install.py --target both --external-home ~/.gemini/config --state-dir ~/.local/share/agent-bus
  ```
  路径解析优先级：`--state-dir` > `CPR_STATE_DIR` > 显式 `--home` > 用户配置（`~/.config/cpr/config.json`，支持 `CPR_CONFIG_FILE` 覆盖）> 默认 `$CODEX_HOME/provider-runtime`。启用自定义目录后，纯 Layer 2 命令不会创建或写入 `~/.codex`。
- **文件数恒定 O(1)**：每个 `mail/<scope>/` 永远只有 **4 个文件**（`messages.jsonl`、`acks.jsonl`、`readers.json`、`.lock`）；每个 inbox 频道恒定 **3 个文件**。
- **单条体积硬护栏**：`mail` 正文上限 **64 KiB**（整条 80 KiB），`inbox` 事件上限 **16 KiB**；长文档与日志统一放项目目录，仅通过 `--ref` 或 `--details-path` 传精确路径。
- **临时门铃不进备份**：所有 `AF_UNIX` 门铃与服务 socket 均落在 `/tmp/cpr-<hash>/`。
- **内置一键瘦身**：使用 `cpr gc --dry-run --format text` 预览并用 `cpr gc --max-age-days 14` 清理历史 Layer 1 幂等回执与 watch 碎文件。

完整设计见 [docs/architecture.md](docs/architecture.md) 与 [docs/messaging.md](docs/messaging.md)。

---

## 安装与技能分布

使用 [scripts/install.py](scripts/install.py) 一次性向多端安装自包含代码树、内置依赖（不依赖可编辑源码目录）及相对路径 skill 软链，且绝不改动 Codex 配置文件：

```bash
# 一次同步安装到 Codex、Claude 与 Gemini/AGY 三端
python scripts/install.py \
  --target both \
  --external-home ~/.gemini/config \
  --python /path/to/python3

# 验收已安装版本与状态
python -I -B ~/.codex/tool-sources/codex-provider-runtime/scripts/run.py doctor
```

### 4 个职责边界清晰的技能

| 技能名 | 安装端 | 职责边界 |
| --- | --- | --- |
| **`agent-mailbox`** | Codex、Claude、Gemini/AGY | Layer 2 通用协作：离线 `mail`、在线 `inbox`、`wait --inbox` 与 `gc` |
| **`codex-provider-external`** | Claude、Gemini/AGY、Codex | Layer 1：非 Codex Agent 检查、调度与监听本地 Codex 线程 |
| **`codex-provider-tasks`** | Codex | Layer 1：Codex 管理多 Provider 任务与单任务配置 |
| **`codex-delegation`** | Codex | Layer 0：Codex 原生 `spawn_agent` 子任务分工参考 |

---

## 安全红线

- **绝不向外部 Agent server 主动注入消息**：永不向 AGY/Gemini 或 Claude 内部 server 推送消息；在线唤醒只能由接收方主动挂起 `wait --inbox`，离线 `mail` 100% 拉取式零打扰。
- **绝不重启或替换默认 Codex App**：默认 App 不可达时直接报错，不会另起冲突进程。
- **绝不静默切换 Provider**：既有 Codex 线程严格按其记录的 Provider 路由，显式传入冲突 `--provider` 会在投递前拦截。
- **绝不自动审批未知原生请求**：未知 server-to-client 请求保持未应答并明确回报 `waitingForInput`。
- **`--external` 写操作强制来源归属**：外部写必须显式携带 `--as` 或 `--sender`，并在发往 Codex 的正文中附加来源头。
- **独占消费租约与先 flush 后提交**：重复 `--consumer` 监听立即退出 `2`；唤醒输出先刷新至 stdout 再推进磁盘位点。

---

## 仓库目录结构

```text
codex-provider-runtime/
├── README.md                        # 英文总览
├── README.zh-CN.md                  # 简体中文总览
├── pyproject.toml                   # 包配置与 `cpr` 入口
├── docs/
│   ├── messaging.md                 # Layer 2 文档：mail、inbox、wait --inbox、gc
│   ├── architecture.md              # 双层架构、磁盘布局与安全边界
│   └── usage.md                     # 完整 CLI 手册（Layer 1 + Layer 2）
├── scripts/
│   ├── run.py                       # 免 venv 启动器（自动加载内置 runtime-deps）
│   └── install.py                   # 多端原子切换安装与 skill 链接器
├── skills/
│   ├── agent-mailbox/               # 全端对称 Layer 2 技能
│   ├── codex-provider-external/     # 外部 Agent -> Codex Layer 1 技能
│   ├── codex-provider-tasks/        # Codex -> Codex Layer 1 技能
│   └── codex-delegation/            # Codex 原生子任务参考技能
├── src/codex_provider_runtime/
│   ├── config.py                    # 中立持久化 stateDir 配置与优先级解析
│   ├── mail.py                      # 单表分 scope 离线信箱
│   ├── inbox.py                     # 追加写 inbox、AF_UNIX 门铃、位点、marker 匹配
│   ├── gc.py                        # receipts / watches / inbox 安全垃圾回收
│   ├── state.py                     # FileLock 与原子 JSON 落盘
│   ├── transport.py                 # 原生 JSON-RPC WebSocket / Windows 代理传输
│   ├── runtime.py                   # 默认 App 探测与额外 Provider 进程注册表
│   ├── tasks.py                     # 线程操作、单次回复 watcher 与多路 wait_multi
│   └── cli.py                       # 统一 CLI、--as 身份解析、config 与 text/md 格式化
└── tests/
    ├── test_config.py               # 持久化配置、优先级与零污染单测
    ├── test_mail.py                 # 离线信箱、身份、体积护栏、格式化与 GC 单测
    ├── test_inbox_and_multi_wait.py # inbox 门铃、marker、位点与多路 wait 单测
    ├── test_tasks.py                # 幂等回执、标题查找与退出码单测
    ├── test_transport.py            # JSON-RPC 传输与代理单测
    ├── test_install.py              # 多端安装、回滚与白名单单测
    └── test_native.py               # 原生 Codex 二进制 Mock App Server 集成测试
```

---

## 验证与退出码

```bash
# 运行全部核心单测、离线信箱、在线门铃、多路 wait 与安装测试
pytest -v tests/test_mail.py tests/test_inbox_and_multi_wait.py tests/test_tasks.py tests/test_transport.py tests/test_install.py

# 运行完整套件（含原生 Codex 二进制 Mock App Server 端到端测试）
CPR_TEST_BINARY=/path/to/codex pytest -v
```

| 退出码 | 含义 |
| --- | --- |
| `0` | 操作成功；单线 `wait` 完成/空闲；多路 `wait` 收到事件（检查 `worst`: `info` \| `warning` \| `error`） |
| `1` | 运行时、传输层或原生 RPC 错误 |
| `2` | 参数用法错误、未带 `--new` 的未知收件人、越权签收、身份参数冲突或重复 `--consumer` 租约冲突 |
| `3` / `4` / `6` | 单线 `wait` 目标处于 `failed` / `interrupted` / `waitingForInput` |
| `5` | 等待超时 |
| `130` | 客户端被中断（远端任务可能仍在运行） |

---

## 兼容性

- **Python**：`3.11+`
- **系统**：Linux / macOS（原生 `AF_UNIX` `SOCK_DGRAM` 门铃 + 直连 WebSocket RPC）、Windows（stat 轮询降级 + Codex 字节代理传输 + ACL 私有 socket 目录）
- **向后兼容**：完整保留仓库名 `codex-provider-runtime`、CLI `cpr`、`--sender` 别名、单线 `wait` 返回结构与退出码，以及全部既有技能名（`codex-provider-tasks`、`codex-provider-external`、`codex-delegation`），从 v0.1 / v0.2 无缝升级。
