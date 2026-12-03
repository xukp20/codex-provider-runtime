"""Daemon-free agent presence records stored in the Layer 2 bus directory.

Presence files are written opportunistically whenever an agent arms/disarms a
wait listener or invokes a CPR command. No background heartbeat thread is used.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import time

import psutil

from .state import atomic_json, key, private_dir, read_json


DEFAULT_PRESENCE_TTL = 300.0
VALID_HARNESSES = frozenset({"codex", "claude", "gemini", "script"})


def infer_harness(explicit: str | None = None) -> str:
    raw = (explicit or os.environ.get("CPR_HARNESS") or "").strip().lower()
    if raw in VALID_HARNESSES:
        return raw
    if os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SANDBOX"):
        return "codex"
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude"
    if os.environ.get("ANTIGRAVITY_AGENT") or os.environ.get("AGY_CONVERSATION_ID") or os.environ.get("GEMINI_CLI"):
        return "gemini"
    return "script"


def infer_instance_id(harness: str, node_id: str, explicit: str | None = None) -> str:
    raw = (
        explicit
        or os.environ.get("CPR_INSTANCE_ID")
        or os.environ.get("CODEX_THREAD_ID")
        or os.environ.get("AGY_CONVERSATION_ID")
        or ""
    ).strip()
    if raw:
        return f"{harness}:{node_id}:{raw}" if ":" not in raw else raw
    return f"{harness}:{node_id}:pid-{os.getpid()}"


def current_boot_time() -> float:
    try:
        return float(psutil.boot_time())
    except Exception:
        return 0.0


class PresenceStore:
    """Opportunistic, daemon-free presence registry inside `<bus_dir>/presence/`."""

    def __init__(self, bus_dir: Path, node_id: str, *, shared_fs: bool = False):
        self.bus_dir = bus_dir
        self.node_id = node_id
        self.shared_fs = bool(shared_fs)
        self.root = bus_dir / "presence"

    def path(self, instance_id: str) -> Path:
        return self.root / f"{key(instance_id)}.json"

    def touch(
        self,
        agent: str | None,
        *,
        channels: list[str] | None = None,
        armed: bool = False,
        socket_paths: list[str] | None = None,
        harness: str | None = None,
        instance_id: str | None = None,
        ttl: float = DEFAULT_PRESENCE_TTL,
    ) -> dict | None:
        """Best-effort atomic update of this instance's presence record."""
        if not agent and not channels:
            return None
        resolved_harness = infer_harness(harness)
        resolved_instance = infer_instance_id(resolved_harness, self.node_id, instance_id)
        now = time.time()
        record_path = self.path(resolved_instance)
        prev = read_json(record_path) if record_path.is_file() else None
        prev_channels = (prev.get("channels") or []) if isinstance(prev, dict) else []
        merged_channels = list(dict.fromkeys([*prev_channels, *(channels or [])]))
        record = {
            "agent": agent or (prev.get("agent") if isinstance(prev, dict) else None),
            "instanceId": resolved_instance,
            "node": self.node_id,
            "harness": resolved_harness,
            "pid": os.getpid(),
            "bootTime": current_boot_time(),
            "channels": merged_channels,
            "armed": bool(armed),
            "socketPaths": list(socket_paths or []),
            "lastSeen": now,
            "ttl": float(ttl),
        }
        try:
            private_dir(self.root)
            atomic_json(record_path, record)
            return record
        except OSError:
            return None

    def disarm(self, instance_id: str | None = None, *, harness: str | None = None) -> None:
        resolved_harness = infer_harness(harness)
        resolved_instance = infer_instance_id(resolved_harness, self.node_id, instance_id)
        record_path = self.path(resolved_instance)
        prev = read_json(record_path)
        if not isinstance(prev, dict):
            return
        prev["armed"] = False
        prev["socketPaths"] = []
        prev["lastSeen"] = time.time()
        try:
            atomic_json(record_path, prev)
        except OSError:
            pass

    def list_instances(self, *, now: float | None = None) -> list[dict]:
        if not self.root.is_dir():
            return []
        current_now = time.time() if now is None else now
        local_boot = current_boot_time()
        items: list[dict] = []
        for path in sorted(self.root.glob("*.json")):
            try:
                rec = read_json(path)
            except (json.JSONDecodeError, OSError):
                continue
            if not isinstance(rec, dict) or not rec.get("instanceId"):
                continue
            last_seen = float(rec.get("lastSeen") or 0.0)
            ttl = float(rec.get("ttl") or DEFAULT_PRESENCE_TTL)
            age = max(0.0, current_now - last_seen)
            is_local = rec.get("node") == self.node_id
            status = "stale"
            if is_local and rec.get("armed"):
                pid = rec.get("pid")
                rec_boot = float(rec.get("bootTime") or 0.0)
                same_boot = local_boot == 0.0 or rec_boot == 0.0 or abs(local_boot - rec_boot) < 5.0
                pid_alive = isinstance(pid, int) and pid > 0 and psutil.pid_exists(pid)
                sockets = rec.get("socketPaths") or []
                sock_ok = (not sockets) or any(Path(p).exists() for p in sockets)
                if same_boot and pid_alive and sock_ok:
                    status = "armed"
                elif age <= ttl:
                    status = "recent"
            elif rec.get("armed") and age <= ttl:
                status = "armed"
            elif age <= ttl:
                status = "recent"
            items.append({
                "agent": rec.get("agent"),
                "instanceId": rec.get("instanceId"),
                "node": rec.get("node"),
                "harness": rec.get("harness", "script"),
                "channels": rec.get("channels") or [],
                "status": status,
                "armed": status == "armed",
                "lastSeen": last_seen,
                "ageSeconds": round(age, 1),
                "ttl": ttl,
            })
        items.sort(key=lambda x: (0 if x["status"] == "armed" else (1 if x["status"] == "recent" else 2), -x["lastSeen"]))
        return items

    def prune_stale(self, max_age_seconds: float, *, dry_run: bool = False) -> tuple[int, int]:
        if not self.root.is_dir():
            return 0, 0
        cutoff = time.time() - max_age_seconds
        removed = 0
        bytes_freed = 0
        for path in list(self.root.glob("*.json")):
            try:
                rec = read_json(path)
                last_seen = float(rec.get("lastSeen") or 0.0) if isinstance(rec, dict) else path.stat().st_mtime
                if last_seen < cutoff:
                    size = path.stat().st_size
                    if not dry_run:
                        path.unlink(missing_ok=True)
                    removed += 1
                    bytes_freed += size
            except OSError:
                continue
        return removed, bytes_freed
