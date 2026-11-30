<div align="center">

# `codex-provider-runtime` (`cpr`)

**A symmetric local multi-agent collaboration bus (`mail` + `inbox` doorbells) and provider-isolated Codex task runtime.**

<p>
  <strong>English</strong> | <a href="README.zh-CN.md">简体中文</a>
</p>

<p>
  <img src="https://img.shields.io/badge/version-0.3.1-blue?style=flat-square" alt="Version 0.3.1" />
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/agents-Codex%20%7C%20Claude%20%7C%20Gemini-0f766e?style=flat-square" alt="Codex, Claude, Gemini" />
  <img src="https://img.shields.io/badge/transport-AF__UNIX%20%2B%20JSON--RPC-1f2937?style=flat-square" alt="AF_UNIX + JSON-RPC" />
</p>

<p>
  <a href="#why-this-exists">Why This Exists</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#delivery-modes">Delivery Modes</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#storage--backup-hygiene">Storage &amp; Hygiene</a> ·
  <a href="#install">Install</a> ·
  <a href="#safety-boundaries">Safety</a> ·
  <a href="#validation">Validation</a>
</p>

</div>

---

## Why This Exists

Running parallel AI agents locally (Codex App, Claude Code, Gemini/AGY, or headless scripts) runs into three recurring gaps:

1. **Cross-agent asynchronous handoffs shouldn't interrupt active work**: Ad-hoc project mailbox folders force manual file copying for multi-recipient handoffs, break per-reader unread tracking on broadcasts, and clutter Git repositories.
2. **Real-time supervision needs zero-polling selective wakeups**: Naive single-thread `wait` wakes on routine progress turns, cannot multiplex `N` parallel workers, and drops or duplicates events across restarts.
3. **Multi-provider Codex tasks need strict isolation**: Switching providers should never restart the user's running default Codex App, silently migrate an existing thread across providers, or auto-approve unknown native requests.

`codex-provider-runtime` (`cpr`) solves all three with one shared CLI: a **zero-Codex-dependency local collaboration bus** (`mail` + `inbox`) at its foundation, and a **provider-isolated Codex App Server runtime** built on top of the exact same identity, cursor, and doorbell primitives.

---

## Architecture

```text
+-----------------------------------------------------------------------+
|  Layer 2: Universal Local Agent Collaboration Bus (Zero Codex Dep)    |
|  Symmetric across Codex, Claude Code, Gemini/AGY, and scripts         |
|  ├── Offline Mail  : cpr mail send / check / list / read / ack        |
|  ├── Online Wake   : cpr inbox push / list / ack + cpr wait --inbox   |
|  ├── Identity      : --as NAME (CPR_AGENT, alias --sender)            |
|  └── Maintenance   : cpr gc (prune expired receipts/watches safely)   |
+-----------------------------------+-----------------------------------+
                                    | shared doorbell, cursor & identity
+-----------------------------------v-----------------------------------+
|  Layer 1: Provider-Isolated Codex Task Runtime                        |
|  ├── Default App   : connects to running Codex App (never restarts)   |
|  ├── Extra Servers : at most one owned local server per provider ID   |
|  ├── Lifecycle     : list / find / create / fork / resume / send /    |
|  │                   read / interrupt / reply                         |
|  └── Multiplex Wait: N threads across providers + markers + inbox     |
+-----------------------------------------------------------------------+
```

### Symmetric Collaboration Matrix

| Direction | Online Wake (Receiver-Armed) | Offline Pull-Only | Native Thread Control |
| --- | --- | --- | --- |
| **Codex <-> Codex** | `inbox push` + `wait --inbox` | `mail send` / `check` | `send` / `--reply-to` |
| **Claude / Gemini -> Codex** | `inbox push` + `wait --inbox` | `mail send` / `check` | `send` (`--external --as`) |
| **Codex -> Claude / Gemini** | `inbox push` wakes `wait` | `mail send` / `check` | Never injects external server |
| **Gemini <-> Gemini / Claude** | `inbox push` wakes `wait` | `mail send` / `check` | Never injects external server |

---

## Delivery Modes

Choose the mode that matches how intrusive the communication should be:

| Primitive | Mechanism | Interrupts Receiver? | State Model | Best For |
| --- | --- | --- | --- | --- |
| **`cpr mail`** | Append-only scoped JSONL | **Never** (100% pull-only) | Single table (`messages.jsonl` + `acks.jsonl`), per-reader ack | Async deliveries, requests, decisions, multi-reader broadcasts |
| **`cpr inbox` + `wait --inbox`** | Append-only JSONL + `AF_UNIX` DGRAM doorbell | **Only when receiver arms `wait`** | Monotonic high-watermark `seq` + leased consumer cursor | Real-time blockers, escalations, milestones, mail wake bridges |
| **`cpr send` / `--reply-to`** | Native Codex JSON-RPC (`followup`/`start`/`steer`/`queue`) | Direct Codex turn input | Provider-routed thread + idempotency receipt | Driving local Codex threads across providers |

---

## Quick Start

Pure Layer 2 commands (`mail`, `inbox`, `gc`, and inbox-only `wait`) require **no Codex binary**.

### 1. Offline Pull-Only Mail (Any Agents)

```bash
# Check unread mail (echoes resolved scope & storePath; registers your identity automatically)
cpr mail check --as perf-data --scope lean --format text

# Send direct or multi-recipient mail (--new required once for unseen recipients to prevent typos)
cpr mail send --as perf-data --scope lean \
  --to main --to algo-core --new \
  --subject "Perf Model V1 frozen" \
  --body "Frozen at commit abc123." \
  --ref /abs/path/to/perf-report.md \
  --request-id freeze-v1

# Broadcast to everyone in the scope (each reader tracks unread/ack independently)
cpr mail send --as main --scope lean --broadcast \
  --subject "Infra V2 cutover live" \
  --body "Please switch build scripts to SDK v2."

# Read full letter + ack receipts + replies (strictly read-only)
cpr mail read --id m-1 --scope lean --format md

# Reply (defaults to original sender only + auto-fills "Re: ..."; add --reply-all for group reply)
cpr mail send --as algo-core --scope lean --in-reply-to m-1 --body "Confirmed, integrating now."

# Acknowledge one letter, or safely catch up through a reviewed seq without swallowing newer arrivals
cpr mail ack --as algo-core --scope lean --id m-1 --note "Integrated"
cpr mail ack --as algo-core --scope lean --through 2 --broadcast-only
```

Need a blocking letter to also wake an online listener? Add `--notify-inbox CHANNEL` to `mail send` — `cpr` fsyncs the letter first, then pushes a pointer-only event (`mailId`, `scope`, `from`, `to`, `priority`, `subject`) to the inbox doorbell.

### 2. Online Receiver-Armed Inbox & Multiplexed Wait

```bash
# Receiver arms a zero-polling background doorbell listener (pure inbox, no Codex required)
cpr wait --inbox lean-coord --inbox-kind blocked --inbox-kind milestone --inbox-kind mail \
  --consumer agy-main --timeout 3600

# Any agent pushes a lightweight structured event (<= 16 KiB; use --details-path for large files)
cpr inbox push --as perf-data --channel lean-coord \
  --kind milestone --summary "Stage 2 complete" --details-path /abs/path/report.md --request-id ev-1

# Or multiplex N Codex threads across providers + semantic markers + inbox in one wait process
cpr --external --as Antigravity send --thread THREAD_A --message "Start stage 1" --consumer agy-main --request-id req-1
cpr --external wait \
  --thread THREAD_A --thread THREAD_B \
  --inbox lean-coord --inbox-kind blocked --inbox-kind mail \
  --wake-on-marker "::cpr:escalate" --wake-on-marker "::cpr:done" \
  --consumer agy-main --timeout 0
```

### 3. Provider-Isolated Codex Tasks

```bash
# Inspect environment, state paths, and active servers
cpr doctor

# Create a thread on an explicit native provider (does not disturb default Codex App)
cpr create --provider krill-code --title "Stage 2 Audit" --cwd /abs/project \
  --model gpt-6.2-sol --effort high --context-window 100000 --request-id create-1

# Send from an external agent with explicit attribution
cpr --external --as Claude send --thread THREAD_ID \
  --message-file /abs/path/brief.txt --mode followup --wait --request-id send-1
```

---

## Capabilities

| Area | Highlights |
| --- | --- |
| **Offline `mail`** | Single-table scoped JSONL (4 fixed files/scope), multi-recipient `--to`, independent per-reader broadcast acks, `--new` typo protection with Levenshtein hints, `--body-file` snapshotting, `(from, request-id)` atomic idempotency, `--in-reply-to` / `--reply-all`, race-free `ack --through SEQ`, optional `--notify-inbox` bridge, `--format json\|text\|md` |
| **Online `inbox`** | Append-only JSONL + monotonic high-watermark `lastSeq`, zero-polling `AF_UNIX` `SOCK_DGRAM` doorbells on POSIX (stat-polling fallback on Windows), similar-channel typo warnings, `--format json\|text` |
| **Multiplexed `wait`** | N Codex threads across providers + inbox channels in one process, `agentMessage`-only marker matching outside Markdown code fences, persistent consumer cursors with single-owner lease locks, flush-before-commit delivery, sticky anomaly deduplication, `--idle-timeout` watchdog |
| **Codex Runtime** | Reuses running default App Server; spawns at most one owned server per extra provider; `list`/`find`/`create`/`fork`/`resume`/`send`/`read`/`interrupt`/`reply`; preserves custom context-window limits across cold resumes |
| **State Hygiene (`gc`)** | `cpr gc --dry-run` previews and cleans expired `receipts/` and finished `watches/` safely (skipping active locks/PIDs) with optional `--trim-inbox-days N` preserving `lastSeq`; never touches `mail/` or `cursors/` |

---

## Storage & Backup Hygiene

All persistent state from Codex, Claude, and Gemini converges into one shared state directory so every agent sees the same bus without duplicating data across agent homes or splitting multi-recipient / broadcast deliveries.

- **Clean custom state directory (optional)**: By default, state lives at `$CODEX_HOME/provider-runtime`. If you do not use Codex or want to keep agent homes completely clean, configure a neutral shared directory once — all agents (Codex, Claude, Gemini/AGY, including GUI apps) automatically align without passing flags or shell env vars:
  ```bash
  # Configure once (persisted in ~/.config/cpr/config.json, or %APPDATA%\cpr\config.json on Windows)
  cpr config set --state-dir ~/.local/share/agent-bus
  cpr config show --format text

  # Or set it directly during installation
  python scripts/install.py --target both --external-home ~/.gemini/config --state-dir ~/.local/share/agent-bus
  ```
  Resolution precedence: `--state-dir` > `CPR_STATE_DIR` > explicit `--home` > user config (`~/.config/cpr/config.json`, overridable via `CPR_CONFIG_FILE`) > default `$CODEX_HOME/provider-runtime`. When a custom state directory is configured, Layer 2 commands never create or write to `~/.codex`.
- **Constant `O(1)` file counts**: `mail/<scope>/` always stays at **4 files** (`messages.jsonl`, `acks.jsonl`, `readers.json`, `.lock`); each inbox channel stays at **3 files**.
- **Payload size guardrails**: `mail` body is capped at **64 KiB** (record 80 KiB) and `inbox` events at **16 KiB** — store large reports/logs in workspace files and pass paths via `--ref` or `--details-path`.
- **Transient sockets excluded from backups**: `AF_UNIX` doorbells and server sockets live in `/tmp/cpr-<hash>/`.
- **Built-in pruning**: run `cpr gc --dry-run --format text` and `cpr gc --max-age-days 14` to clean stale Layer 1 mutation receipts and watcher logs.

See [docs/architecture.md](docs/architecture.md) and [docs/messaging.md](docs/messaging.md) for full details.

---

## Install

Use [scripts/install.py](scripts/install.py) to install self-contained real source trees with vendored dependencies (no editable checkout dependency) and relative skill symlinks without modifying Codex config:

```bash
# Install to Codex, Claude, and Gemini/AGY homes in one transaction
python scripts/install.py \
  --target both \
  --external-home ~/.gemini/config \
  --python /path/to/python3

# Verify an installed runtime
python -I -B ~/.codex/tool-sources/codex-provider-runtime/scripts/run.py doctor
```

### Installed Skills (4 Cleanly Scoped Skills)

| Skill | Installed Targets | Responsibility Boundary |
| --- | --- | --- |
| **`agent-mailbox`** | Codex, Claude, Gemini/AGY | Layer 2 symmetric messaging: offline `mail`, online `inbox`, `wait --inbox`, `gc` |
| **`codex-provider-external`** | Claude, Gemini/AGY, Codex | Layer 1: non-Codex agent inspecting, operating, and waiting on Codex threads |
| **`codex-provider-tasks`** | Codex | Layer 1: Codex managing multi-provider tasks and per-task settings |
| **`codex-delegation`** | Codex | Layer 0: native Codex `spawn_agent` delegation reference |

For local development inside this repository:

```bash
python -m pip install -e ".[test]"
```

---

## Safety Boundaries

- **Never injects into external agent servers**: `cpr` never pushes messages into AGY/Gemini or Claude internal servers; online wakeups require the receiver to arm `wait --inbox`, and `mail` is strictly pull-only.
- **Never restarts or replaces the default Codex App**: if the default App socket is unavailable, `cpr` reports an error rather than spawning a conflicting server.
- **No silent provider switching**: existing Codex threads always route to their recorded provider; a mismatched `--provider` fails before delivery.
- **No automatic approval of unknown native requests**: unanswered server-to-client requests surface explicitly as `waitingForInput`.
- **Explicit attribution for `--external` writes**: external mutations require `--as` or `--sender` (exit `1` if missing) and prefix outbound Codex messages with origin metadata.
- **Single-owner consumer leases & flush-before-commit**: duplicate `wait --consumer` processes exit `2`; output is flushed to stdout before consumer cursors advance on disk.

---

## Repository Layout

```text
codex-provider-runtime/
├── README.md                        # English overview
├── README.zh-CN.md                  # Simplified Chinese overview
├── pyproject.toml                   # Package metadata & `cpr` entry point
├── docs/
│   ├── messaging.md                 # Layer 2 reference: mail, inbox, wait --inbox, gc
│   ├── architecture.md              # Dual-layer architecture, disk layout, safety boundaries
│   └── usage.md                     # Full CLI reference (Layer 1 + Layer 2)
├── scripts/
│   ├── run.py                       # Zero-venv launcher (adds vendored runtime-deps)
│   └── install.py                   # Multi-home atomic-swap installer & skill linker
├── skills/
│   ├── agent-mailbox/               # Symmetric Layer 2 skill (all agents)
│   ├── codex-provider-external/     # External -> Codex Layer 1 skill
│   ├── codex-provider-tasks/        # Codex -> Codex Layer 1 skill
│   └── codex-delegation/            # Native Codex subagent reference
├── src/codex_provider_runtime/
│   ├── config.py                    # Neutral persistent stateDir config & precedence resolver
│   ├── mail.py                      # Single-table scoped offline mailbox
│   ├── inbox.py                     # Append-only inbox, AF_UNIX doorbells, cursors, markers
│   ├── gc.py                        # Safe receipt/watch/inbox garbage collector
│   ├── state.py                     # FileLock & atomic JSON helpers
│   ├── transport.py                 # Native JSON-RPC WebSocket / Windows proxy transport
│   ├── runtime.py                   # App discovery & per-provider server registry
│   ├── tasks.py                     # Thread operations, watchers, multiplexed wait_multi
│   └── cli.py                       # Unified CLI, --as identity, config, text/md formatters
└── tests/
    ├── test_config.py               # Persistent config, precedence & zero-pollution tests
    ├── test_mail.py                 # Mail, identity, size limits, formatting, GC tests
    ├── test_inbox_and_multi_wait.py # Inbox doorbells, markers, cursors, multi-wait tests
    ├── test_tasks.py                # Receipt idempotency, name lookup, exit code tests
    ├── test_transport.py            # JSON-RPC transport & proxy tests
    ├── test_install.py              # Multi-home install, rollback, allowlist tests
    └── test_native.py               # Native Codex mock App Server E2E tests
```

---

## Validation

```bash
# Run unit, mail, inbox, multi-wait, transport, and installer tests
pytest -v tests/test_mail.py tests/test_inbox_and_multi_wait.py tests/test_tasks.py tests/test_transport.py tests/test_install.py

# Run full suite including native Codex binary mock App Server tests
CPR_TEST_BINARY=/path/to/codex pytest -v
```

### Exit Codes

| Exit | Meaning |
| --- | --- |
| `0` | Success; single-thread `wait` completed/idle; multi-target `wait` delivered events (`worst`: `info` \| `warning` \| `error`) |
| `1` | Runtime, transport, or native RPC error |
| `2` | Usage error, unknown mail recipient without `--new`, unauthorized ack, conflicting identity flags, or duplicate `--consumer` lease |
| `3` / `4` / `6` | Single-thread `wait` target `failed` / `interrupted` / `waitingForInput` |
| `5` | Wait timed out |
| `130` | Client interrupted (remote task may still be running) |

---

## Compatibility

- **Python**: `3.11+`
- **OS**: Linux / macOS (native `AF_UNIX` `SOCK_DGRAM` doorbells + direct WebSocket RPC), Windows (stat-polling inbox fallback + Codex byte-proxy transport + ACL-hardened socket dir)
- **Backward compatibility**: Preserves repository name `codex-provider-runtime`, CLI `cpr`, `--sender` flag, single-thread `wait` JSON schema & exit codes, and existing skill names (`codex-provider-tasks`, `codex-provider-external`, `codex-delegation`) across upgrades from v0.1 / v0.2.
