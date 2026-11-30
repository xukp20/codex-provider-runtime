# Architecture & Storage Design

`codex-provider-runtime` (`cpr`) is organized into two orthogonal layers sharing a single local state directory, symmetric identity model, and zero-polling doorbell primitive:

```text
+-----------------------------------------------------------------------+
|  Layer 2: Universal Local Agent Collaboration Bus (Zero Codex Dep)    |
|  Works symmetrically across Codex, Claude Code, Gemini/AGY, scripts   |
|  - Identity: --as / --sender / CPR_AGENT                              |
|  - Offline Mail: cpr mail (scoped single-table JSONL + per-reader ack)|
|  - Online Wake:  cpr inbox + cpr wait --inbox (AF_UNIX DGRAM doorbell)|
|  - Maintenance:  cpr gc (prune stale receipts/watches, optional trim) |
+-----------------------------------+-----------------------------------+
                                    | shares doorbell, cursor, & identity
+-----------------------------------v-----------------------------------+
|  Layer 1: Provider-Isolated Codex Task Runtime                        |
|  - Connects to default Codex App Server (never restarts/replaces it)  |
|  - Manages at most one owned local App Server per extra provider ID   |
|  - Thread lifecycle: list/find/create/fork/resume/send/read/interrupt |
|  - Multiplexed wait: N threads across providers + markers + inbox     |
|  - External write guardrail: --external requires explicit attribution |
+-----------------------------------------------------------------------+
```

## Collaboration Matrix

| Direction | Online Wake (Receiver-Armed) | Offline Pull-Only | Native Thread Control |
| --- | --- | --- | --- |
| Codex <-> Codex | `inbox push` + `wait --inbox` | `mail send` / `check` | `send` / `--reply-to` |
| Claude / Gemini -> Codex | `inbox push` + `wait --inbox` | `mail send` / `check` | `send` (`--external --as`) |
| Codex -> Claude / Gemini | `inbox push` wakes `wait` | `mail send` / `check` | Never injects external server |
| Gemini <-> Gemini / Claude | `inbox push` wakes `wait` | `mail send` / `check` | Never injects external server |

## Storage & Backup Layout

By default, all persistent state across Codex, Claude, and Gemini converges into a single directory (`$CODEX_HOME/provider-runtime`, overridable with `--state-dir` / `CPR_STATE_DIR`) so host backup jobs archive every agent's collaboration history once without duplicating data across agent homes:

```text
$CODEX_HOME/provider-runtime/      # Persistent state (included in CODEX_HOME backups)
├── mail/<scope>/                  # Constant 4 files per project scope
│   ├── messages.jsonl             #   Append-only canonical mail (m-<seq>)
│   ├── acks.jsonl                 #   Append-only per-reader ack receipts
│   ├── readers.json               #   Known participant identities in scope
│   └── .lock                      #   Scope-wide FileLock
├── inboxes/                       # Constant 3 files per channel
│   ├── <ch_hash>.jsonl            #   Append-only event log (<= 16 KiB/event)
│   ├── <ch_hash>.meta.json        #   Monotonic high-watermark lastSeq
│   └── <ch_hash>.lock             #   Channel FileLock
├── cursors/                       # Constant 2 files per consumer
│   ├── <consumer_hash>.json       #   Inbox & thread watermarks + sticky state
│   └── <consumer_hash>.lock       #   Cursor FileLock
├── contexts/                      # Saved custom context-window limits
├── initial/                       # Unstarted thread settings before turn 1
├── receipts/                      # Idempotency receipts (prune with `cpr gc`)
└── watches/                       # --reply-to watcher logs (prune with `cpr gc`)

/tmp/cpr-<hash>/                   # Transient local sockets (excluded from backups)
├── ibx-<ch8>-<pid>-<rand>.sock    # Active AF_UNIX DGRAM inbox doorbells
├── consumer-<hash>.lock           # Single-owner non-blocking consumer lease
└── <key(provider)[:12]>.sock / <key(provider)>.json  # Owned extra-provider App Server sockets & metadata
```

## Safety Boundaries

1. **No external server injection**: `cpr` never pushes or injects messages into AGY/Gemini or Claude internal servers. Online wakeups happen strictly via receiver-armed `wait --inbox` doorbells; offline `mail` is 100% pull-only.
2. **Default Codex App preservation**: `cpr` connects to the user's running default Codex App Server and never stops, restarts, or replaces it.
3. **No silent provider switching**: existing Codex threads always route to the provider recorded in their metadata; conflicting `--provider` flags fail before delivery.
4. **No auto-approval of unknown reverse requests**: unknown Codex server-to-client requests remain unanswered and surface as `waitingForInput`.
5. **Explicit external attribution**: `--external` mutations require explicit `--as` or `--sender` attribution and prefix outbound Codex messages with origin metadata.
6. **Flush-before-commit cursors**: multi-target `wait` flushes stdout before committing consumer cursor advancement, preventing event loss if stdout is broken.
