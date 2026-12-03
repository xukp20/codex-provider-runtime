"""Tests for multi-node config, security validation, JSON-RPC stdio, two-phase wait, presence, and shared bus."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from codex_provider_runtime import cli, rpc as rpc_mod
from codex_provider_runtime.config import (
    ConfigUsageError,
    save_config_fields,
    save_node_config,
    validate_ssh_options,
)
from codex_provider_runtime.inbox import ConsumerBusyError, CursorStore, InboxDoorbell, InboxStore
from codex_provider_runtime.nodes import NodeRegistry, NodeSpec
from codex_provider_runtime.presence import PresenceStore
from codex_provider_runtime.rpc import DeliveryUnknownError, PROTO_VERSION, SshTransport, build_ssh_argv


ROOT = Path(__file__).resolve().parents[1]
RUN_PY = ROOT / "scripts" / "run.py"


def _run_cli(argv: list[str], capsys) -> tuple[int, str, str]:
    code = cli.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_node_config_security_and_cross_platform_ssh_argv(tmp_path: Path, monkeypatch, capsys):
    cfg_file = tmp_path / "cfg" / "config.json"
    monkeypatch.setenv("CPR_CONFIG_FILE", str(cfg_file))

    # Reject dangerous SSH options
    for bad in (
        ["ProxyCommand=nc evil 22"],
        ["StrictHostKeyChecking=no"],
        ["UserKnownHostsFile=/dev/null"],
        ["LocalCommand=whoami"],
        ["PermitLocalCommand=yes"],
        ["RemoteCommand=sh"],
    ):
        with pytest.raises(ConfigUsageError):
            validate_ssh_options(bad)

    # Reserved names rejected
    code, _, err = _run_cli(["node", "add", "local", "--ssh", "h1"], capsys)
    assert code == 2
    assert "reserved" in json.loads(err)["error"]
    code, _, err = _run_cli(["node", "add", "all", "--ssh", "h1"], capsys)
    assert code == 2

    # Valid Linux & Windows node additions
    code, out, err = _run_cli(
        [
            "node", "add", "cpu05", "--ssh", "cpu05.internal",
            "--remote-cpr", "python3 /opt/cpr/scripts/run.py",
            "--ssh-option", "ConnectTimeout=10",
        ],
        capsys,
    )
    assert code == 0, err
    assert json.loads(out)["added"] is True

    code, out, err = _run_cli(
        [
            "node", "add", "win-pc", "--ssh", "my-win",
            "--remote-os", "windows",
            "--remote-cpr", "python C:/Users/alice/cpr/scripts/run.py",
        ],
        capsys,
    )
    assert code == 0, err

    # List nodes in text format
    code, out, err = _run_cli(["node", "list", "--format", "text"], capsys)
    assert code == 0, err
    assert "cpu05" in out and "win-pc" in out

    # POSIX client includes ControlMaster; Windows client cleanly omits ControlMaster
    reg = NodeRegistry.load(config_path=cfg_file)
    spec_posix = reg.get("cpu05")
    spec_win = reg.get("win-pc")

    monkeypatch.setattr(rpc_mod.sys, "platform", "linux")
    argv_linux = build_ssh_argv(spec_posix)
    assert "ControlMaster=auto" in argv_linux
    assert "--" in argv_linux
    assert argv_linux[-2] == "cpu05.internal"
    assert argv_linux[-1].endswith("rpc")

    monkeypatch.setattr(rpc_mod.sys, "platform", "win32")
    argv_win_client = build_ssh_argv(spec_win)
    assert "ControlMaster=auto" not in argv_win_client
    assert argv_win_client[-2] == "my-win"
    assert "rpc" in argv_win_client[-1]

    # Remove node cleans up config
    code, out, err = _run_cli(["node", "remove", "win-pc"], capsys)
    assert code == 0, err
    assert json.loads(out)["removed"] is True


def test_object_ownership_node_vs_bus_and_qualified_refs(tmp_path: Path, monkeypatch):
    cfg_file = tmp_path / "cfg" / "config.json"
    bus_dir = tmp_path / "shared-ceph-bus"
    monkeypatch.setenv("CPR_CONFIG_FILE", str(cfg_file))

    save_config_fields(node_id="cpu04", bus="ceph-a", bus_dir=bus_dir, config_path=cfg_file)
    save_node_config("cpu05", {"transport": "ssh", "target": "host5", "bus": "ceph-a"}, config_path=cfg_file)
    save_node_config("win-pc", {"transport": "ssh", "target": "my-win"}, config_path=cfg_file)

    reg = NodeRegistry.load(config_path=cfg_file)

    # Layer 1 always routes remote nodes via SSH even when sharing a bus
    assert reg.resolve_layer1(None) is None
    assert reg.resolve_layer1("local") is None
    assert reg.resolve_layer1("cpu04") is None
    assert reg.resolve_layer1("cpu05").name == "cpu05"
    assert reg.resolve_layer1("win-pc").name == "win-pc"

    # Layer 2 routes same-bus nodes directly to local busDir (None), different-bus via SSH
    assert reg.resolve_layer2("cpu05") is None
    assert reg.resolve_layer2("win-pc").name == "win-pc"

    # Qualified ref parser never misparses Windows drive letters, markers, or unconfigured prefixes
    assert reg.parse_qualified_ref("cpu05:thr-123") == ("cpu05", "thr-123")
    assert reg.parse_qualified_ref("local:lead") == (None, "lead")
    assert reg.parse_qualified_ref("cpu04:lead") == (None, "lead")
    assert reg.parse_qualified_ref("C:\\Users\\alice\\file.txt") == (None, "C:\\Users\\alice\\file.txt")
    assert reg.parse_qualified_ref("::cpr:escalate") == (None, "::cpr:escalate")
    assert reg.parse_qualified_ref("proj:subchannel") == (None, "proj:subchannel")


def test_rpc_stdio_utf8_two_phase_wait_and_stdin_eof(tmp_path: Path):
    state_dir = tmp_path / "remote-state"
    bus_dir = tmp_path / "remote-bus"
    env = {
        **os.environ,
        "CPR_CONFIG_FILE": str(tmp_path / "remote-cfg.json"),
        "CPR_STATE_DIR": str(state_dir),
        "CPR_BUS_DIR": str(bus_dir),
        "CPR_NODE_ID": "cpu05",
    }

    def call_rpc(envelope: dict) -> dict:
        proc = subprocess.run(
            [sys.executable, str(RUN_PY), "rpc"],
            input=(json.dumps(envelope, ensure_ascii=False) + "\n").encode("utf-8"),
            capture_output=True,
            env=env,
            timeout=15,
        )
        assert proc.returncode == 0, proc.stderr.decode(errors="replace")
        payload = json.loads(proc.stdout.decode("utf-8"))
        assert payload["ok"] is True
        return payload["result"]

    # 1. Handshake ping
    ping = call_rpc({"protoVersion": PROTO_VERSION, "op": "ping", "args": {}})
    assert ping["protoVersion"] == PROTO_VERSION
    assert ping["node"] == "cpu05"

    # 2. UTF-8 Chinese mail roundtrip via stdin JSON envelope
    sent = call_rpc({
        "protoVersion": PROTO_VERSION,
        "op": "mail.send",
        "sender": "gemini@cpu04",
        "requestId": "req-zh-1",
        "args": {
            "scope": "cluster",
            "to": ["astra@cpu05"],
            "allowNew": True,
            "subject": "跨机中文测试",
            "body": "支持 Windows / macOS / Linux 异构协作！",
        },
    })
    assert sent["message"]["id"] == "m-1"

    checked = call_rpc({
        "protoVersion": PROTO_VERSION,
        "op": "mail.check",
        "sender": "astra@cpu05",
        "args": {"scope": "cluster"},
    })
    assert checked["unreadCount"] == 1
    assert checked["previews"][0]["subject"] == "跨机中文测试"

    # 3. Push inbox event, then remote peek-only wait returns commitToken without advancing cursor
    call_rpc({
        "protoVersion": PROTO_VERSION,
        "op": "inbox.push",
        "sender": "astra@cpu05",
        "requestId": "req-ibx-1",
        "args": {"channel": "coord", "kind": "milestone", "summary": "远端节点就绪"},
    })
    peeked = call_rpc({
        "protoVersion": PROTO_VERSION,
        "op": "wait",
        "sender": "gemini@cpu04",
        "args": {"inbox": ["coord"], "consumer": "lead@cpu04", "peek": True, "timeout": 5},
    })
    assert peeked["status"] == "events"
    assert peeked["cursor"]["advanced"] is False
    assert peeked["cursor"]["peek"] is True
    token = peeked["commitToken"]
    assert token.startswith("cmt-")

    # Before commit, unread list still shows seq 1 (at-least-once!)
    listed_before = call_rpc({
        "protoVersion": PROTO_VERSION,
        "op": "inbox.list",
        "args": {"channel": "coord", "consumer": "lead@cpu04", "unreadOnly": True},
    })
    assert len(listed_before["messages"]) == 1

    # Commit advances cursor; re-committing same token is idempotent
    c1 = call_rpc({"protoVersion": PROTO_VERSION, "op": "commit", "args": {"token": token}})
    assert c1["committed"] is True and c1["alreadyCommitted"] is False
    c2 = call_rpc({"protoVersion": PROTO_VERSION, "op": "commit", "args": {"token": token}})
    assert c2["committed"] is True and c2["alreadyCommitted"] is True

    listed_after = call_rpc({
        "protoVersion": PROTO_VERSION,
        "op": "inbox.list",
        "args": {"channel": "coord", "consumer": "lead@cpu04", "unreadOnly": True},
    })
    assert len(listed_after["messages"]) == 0

    # 4. Stdin-EOF cancels remote wait immediately without hanging for timeout
    proc = subprocess.Popen(
        [sys.executable, str(RUN_PY), "rpc"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None
    req = {
        "protoVersion": PROTO_VERSION,
        "op": "wait",
        "sender": "gemini@cpu04",
        "exitOnStdinEof": True,
        "args": {"inbox": ["coord"], "consumer": "lead@cpu04", "peek": True, "timeout": 60},
    }
    proc.stdin.write((json.dumps(req) + "\n").encode("utf-8"))
    proc.stdin.flush()
    time.sleep(0.35)
    t0 = time.monotonic()
    proc.stdin.close()
    assert proc.stdout is not None and proc.stderr is not None
    out_bytes = proc.stdout.read()
    err_bytes = proc.stderr.read()
    proc.wait(timeout=5)
    elapsed = time.monotonic() - t0
    assert elapsed < 3.0
    assert proc.returncode == 0, err_bytes.decode(errors="replace")
    payload = json.loads(out_bytes.decode("utf-8"))
    assert payload["ok"] is True
    assert payload["result"]["status"] == "cancelled"


def test_delivery_unknown_on_ssh_exit_255():
    spec = NodeSpec(name="cpu05", target="host5")
    transport = SshTransport(spec)
    with pytest.raises(DeliveryUnknownError) as exc_info:
        transport._parse_response(b"", b"Connection reset by peer", 255, mutating=True, request_id="req-99")
    err_dict = exc_info.value.to_dict()
    assert err_dict["status"] == "delivery_unknown"
    assert err_dict["requestId"] == "req-99"
    assert err_dict["retryable"] is True


@pytest.mark.asyncio
async def test_epoch_lease_preemption_and_shared_bus_hybrid_wake(tmp_path: Path):
    bus_dir = tmp_path / "shared-bus"
    run_a = tmp_path / "run-a"
    run_b = tmp_path / "run-b"

    # 1. Epoch-based lease preemption (same logical consumer with higher epoch wins cleanly)
    cursors_a = CursorStore(bus_dir, run_a, shared_fs=True, node_id="cpu04")
    cursors_b = CursorStore(bus_dir, run_b, shared_fs=True, node_id="cpu05")

    async with cursors_a.lease("lead", epoch=100):
        # Equal or lower epoch rejected
        with pytest.raises(ConsumerBusyError):
            async with cursors_b.lease("lead", epoch=100):
                pass
        # Strictly higher epoch preempts stale/half-open lease
        async with cursors_b.lease("lead", epoch=200):
            pass

    # 2. Hybrid wake: Node B writes to shared busDir with a DIFFERENT /tmp run_dir (no AF_UNIX poke to Node A!)
    store_b = InboxStore(bus_dir, run_b, shared_fs=True)
    async with InboxDoorbell(run_a, bus_dir, ["shared-ch"], poll_interval=0.1, hybrid_poll=True) as bell_a:
        async def _push_from_b():
            await asyncio.sleep(0.15)
            await store_b.push("shared-ch", kind="milestone", summary="Cross-host CephFS write", sender="b@cpu05")

        pusher = asyncio.create_task(_push_from_b())
        woken = await bell_a.wait(timeout=3.0)
        await pusher
        assert woken is True


def test_daemon_free_presence_states_and_gc(tmp_path: Path):
    bus_dir = tmp_path / "bus"
    state_dir = tmp_path / "state"
    run_dir = tmp_path / "run"

    store = PresenceStore(bus_dir, node_id="cpu04")
    rec = store.touch("gemini", channels=["lead"], armed=True, harness="gemini", instance_id="gemini:cpu04:s1", ttl=300)
    assert rec is not None

    items = store.list_instances()
    assert len(items) == 1
    assert items[0]["status"] == "armed"
    assert items[0]["harness"] == "gemini"

    store.disarm(instance_id="gemini:cpu04:s1", harness="gemini")
    items2 = store.list_instances()
    assert items2[0]["status"] == "recent"

    # Simulate stale presence older than TTL
    p_file = store.path("gemini:cpu04:s1")
    data = json.loads(p_file.read_text(encoding="utf-8"))
    data["lastSeen"] = time.time() - 999999
    p_file.write_text(json.dumps(data), encoding="utf-8")
    assert store.list_instances()[0]["status"] == "stale"

    from codex_provider_runtime.gc import run_gc
    gc_res = run_gc(state_dir, run_dir, bus_dir=bus_dir, max_age_days=1.0)
    assert gc_res["presenceFilesRemoved"] == 1
    assert store.list_instances() == []


def test_cross_node_multiplexed_wait_over_mock_ssh(tmp_path: Path, monkeypatch, capsys):
    """Verify real local-vs-remote wait orchestration + two-phase commit after stdout flush."""
    cfg_file = tmp_path / "local-cfg.json"
    local_state = tmp_path / "local-state"
    remote_state = tmp_path / "remote-state"

    monkeypatch.setenv("CPR_CONFIG_FILE", str(cfg_file))
    monkeypatch.setenv("CPR_STATE_DIR", str(local_state))
    monkeypatch.delenv("CPR_BUS_DIR", raising=False)

    # Register fake remote node whose transport command is patched to invoke local `python run.py rpc` with remote stateDir
    save_node_config(
        "cpu05",
        {
            "transport": "ssh",
            "target": "mock-cpu05",
            "stateDir": str(remote_state),
            "busDir": str(remote_state),
        },
        config_path=cfg_file,
    )

    monkeypatch.setattr(
        rpc_mod,
        "build_ssh_argv",
        lambda spec, **kw: [sys.executable, str(RUN_PY), "rpc"],
    )

    # Push an event AFTER wait has armed (proving call_wait keeps stdin open until an event arrives)
    import threading

    def _delayed_push():
        time.sleep(0.35)
        subprocess.run(
            [
                sys.executable, str(RUN_PY), "--state-dir", str(remote_state),
                "inbox", "push", "--as", "worker",
                "--channel", "remote-ch", "--kind", "milestone", "--summary", "Remote task done",
            ],
            check=True,
            capture_output=True,
            env={**os.environ, "CPR_CONFIG_FILE": str(tmp_path / "other-cfg.json")},
        )

    t_push = threading.Thread(target=_delayed_push, daemon=True)
    t_push.start()

    # Multiplexed wait watching both local inbox and remote inbox (`cpu05:remote-ch`)
    code, out, err = _run_cli(
        [
            "wait", "--inbox", "local-ch", "--inbox", "cpu05:remote-ch",
            "--consumer", "lead", "--timeout", "10",
        ],
        capsys,
    )
    t_push.join(timeout=5)
    assert code == 0, err
    waited = json.loads(out)
    assert waited["status"] == "events"
    assert waited["node"] == "cpu05"
    assert waited["cursor"]["twoPhaseCommit"] is True
    assert waited["events"][0]["node"] == "cpu05"
    assert waited["events"][0]["summary"] == "Remote task done"

    # Verify subcommand-level --as works identically on `wait` (matches mail/inbox UX)
    code, out, err = _run_cli(
        [
            "wait", "--inbox", "local-ch", "--consumer", "lead-sub-as",
            "--as", "lead-sub-as", "--timeout", "0.1",
        ],
        capsys,
    )
    assert code == 5, err
    assert json.loads(out)["status"] == "timeout"

    # Confirm two-phase commit actually advanced the remote cursor after stdout flush!
    code, out, err = _run_cli(
        [
            "--node", "cpu05", "inbox", "list", "--channel", "remote-ch",
            "--consumer", "lead", "--unread-only",
        ],
        capsys,
    )
    assert code == 0, err
    assert json.loads(out)["messages"] == []
