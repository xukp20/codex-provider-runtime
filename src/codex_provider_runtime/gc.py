"""Safe garbage collection for stale mutation receipts, finished watches, and optional inbox trimming."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager, suppress
import json
import os
from pathlib import Path
import time

import psutil

from .inbox import InboxStore
from .presence import PresenceStore
from .state import read_json


def _safe_read_json(path: Path):
    try:
        return read_json(path), True
    except (json.JSONDecodeError, OSError):
        return None, False


@contextmanager
def _try_hold_existing_lock(lock_path: Path):
    """Non-blocking lock probe on an existing lock file without mutating its contents or mtime.

    Yields True if the lock was acquired (or did not exist), False if busy.
    On POSIX, the lock remains held across the caller's unlink() to eliminate TOCTOU races.
    """
    if not lock_path.exists():
        yield True
        return
    if os.name == "nt":
        import msvcrt

        try:
            stream = lock_path.open("r+b")
        except FileNotFoundError:
            yield True
            return
        except OSError:
            yield False
            return
        try:
            stream.seek(0, 2)
            size = stream.tell()
            if size == 0:
                stream.close()
                yield True
                return
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                yield False
                return
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            stream.close()
            yield True
        finally:
            if not stream.closed:
                stream.close()
        return

    import fcntl

    try:
        fd = os.open(str(lock_path), os.O_RDONLY)
    except FileNotFoundError:
        yield True
        return
    except OSError:
        yield False
        return
    acquired = False
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except (BlockingIOError, OSError):
            yield False
            return
        yield True
    finally:
        if acquired:
            with suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
        with suppress(OSError):
            os.close(fd)


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _pid_alive(pid: int | None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    return psutil.pid_exists(pid)


def run_gc(
    state_dir: Path,
    run_dir: Path,
    *,
    bus_dir: Path | None = None,
    shared_fs: bool = False,
    max_age_days: float = 14.0,
    trim_inbox_days: float | None = None,
    dry_run: bool = False,
    now: float | None = None,
) -> dict:
    """Clean expired receipts/watches without touching mail, cursors, or active locks."""
    if max_age_days < 0:
        raise ValueError("--max-age-days must be nonnegative")
    if trim_inbox_days is not None and trim_inbox_days < 0:
        raise ValueError("--trim-inbox-days must be nonnegative")

    current_time = time.time() if now is None else now
    cutoff = current_time - max_age_days * 86400.0

    receipts_removed = 0
    watches_removed = 0
    bytes_freed = 0
    skipped_active = 0

    receipts_dir = state_dir / "receipts"
    if receipts_dir.is_dir():
        seen_stems: set[str] = set()
        for path in sorted(receipts_dir.glob("*.json")):
            stem = path.stem
            seen_stems.add(stem)
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if mtime > cutoff:
                continue
            lock_path = receipts_dir / f"{stem}.lock"
            with _try_hold_existing_lock(lock_path) as free:
                if not free:
                    skipped_active += 1
                    continue
                data, ok = _safe_read_json(path)
                if not ok or (isinstance(data, dict) and data.get("state") == "pending"):
                    skipped_active += 1
                    continue
                for target in (path, lock_path):
                    if target.exists():
                        bytes_freed += _file_size(target)
                        receipts_removed += 1
                        if not dry_run:
                            with suppress(OSError):
                                target.unlink()
        for lock_path in sorted(receipts_dir.glob("*.lock")):
            if lock_path.stem in seen_stems:
                continue
            try:
                if lock_path.stat().st_mtime > cutoff:
                    continue
            except OSError:
                continue
            with _try_hold_existing_lock(lock_path) as free:
                if not free:
                    skipped_active += 1
                    continue
                bytes_freed += _file_size(lock_path)
                receipts_removed += 1
                if not dry_run:
                    with suppress(OSError):
                        lock_path.unlink()

    watches_dir = state_dir / "watches"
    if watches_dir.is_dir():
        seen_watch_stems: set[str] = set()
        for path in sorted(watches_dir.glob("*.json")):
            stem = path.stem
            seen_watch_stems.add(stem)
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if mtime > cutoff:
                continue
            lock_path = watches_dir / f"{stem}.lock"
            launch_lock = watches_dir / f"{stem}.launch.lock"
            with ExitStack() as stack:
                free_main = stack.enter_context(_try_hold_existing_lock(lock_path))
                free_launch = stack.enter_context(_try_hold_existing_lock(launch_lock)) if free_main else False
                if not (free_main and free_launch):
                    skipped_active += 1
                    continue
                data, ok = _safe_read_json(path)
                if not ok:
                    skipped_active += 1
                    continue
                if isinstance(data, dict):
                    state = data.get("state")
                    if state == "pending" or (state == "running" and _pid_alive(data.get("pid"))):
                        skipped_active += 1
                        continue
                for target in (path, watches_dir / f"{stem}.log", lock_path, launch_lock):
                    if target.exists():
                        bytes_freed += _file_size(target)
                        watches_removed += 1
                        if not dry_run:
                            with suppress(OSError):
                                target.unlink()
        for extra in sorted(watches_dir.iterdir()):
            if not extra.is_file():
                continue
            stem = extra.name.removesuffix(".launch.lock").removesuffix(".lock").removesuffix(".log")
            if stem in seen_watch_stems or extra.suffix == ".json":
                continue
            try:
                if extra.stat().st_mtime > cutoff:
                    continue
            except OSError:
                continue
            if extra.name.endswith(".lock"):
                with _try_hold_existing_lock(extra) as free:
                    if not free:
                        skipped_active += 1
                        continue
                    bytes_freed += _file_size(extra)
                    watches_removed += 1
                    if not dry_run:
                        with suppress(OSError):
                            extra.unlink()
            else:
                bytes_freed += _file_size(extra)
                watches_removed += 1
                if not dry_run:
                    with suppress(OSError):
                        extra.unlink()

    effective_bus_dir = bus_dir or state_dir

    commits_removed = 0
    commits_dir = state_dir / "commits"
    if commits_dir.is_dir():
        for path in sorted(commits_dir.iterdir()):
            if not path.is_file():
                continue
            try:
                if path.stat().st_mtime > cutoff:
                    continue
                bytes_freed += _file_size(path)
                commits_removed += 1
                if not dry_run:
                    with suppress(OSError):
                        path.unlink()
            except OSError:
                continue

    presence_removed, presence_bytes = PresenceStore(effective_bus_dir, "gc", shared_fs=shared_fs).prune_stale(
        max_age_seconds=max_age_days * 86400.0,
        dry_run=dry_run,
    )
    bytes_freed += presence_bytes

    inbox_trimmed_events = 0
    inbox_channels_trimmed = 0
    if trim_inbox_days is not None:
        inbox_cutoff = current_time - trim_inbox_days * 86400.0
        store = InboxStore(effective_bus_dir, run_dir, shared_fs=shared_fs)
        for channel in store.known_channels():
            res = store.trim_before(channel, inbox_cutoff, dry_run=dry_run)
            if res["removedEvents"] > 0:
                inbox_channels_trimmed += 1
                inbox_trimmed_events += res["removedEvents"]
                bytes_freed += res["bytesFreed"]

    return {
        "stateDir": str(state_dir),
        "busDir": str(effective_bus_dir),
        "dryRun": dry_run,
        "maxAgeDays": max_age_days,
        "trimInboxDays": trim_inbox_days,
        "receiptsFilesRemoved": receipts_removed,
        "watchesFilesRemoved": watches_removed,
        "commitsFilesRemoved": commits_removed,
        "presenceFilesRemoved": presence_removed,
        "inboxChannelsTrimmed": inbox_channels_trimmed,
        "inboxEventsTrimmed": inbox_trimmed_events,
        "bytesFreed": bytes_freed,
        "skippedActive": skipped_active,
        "preserved": ["mail", "cursors", "initial", "contexts"],
    }


def format_gc_text(data: dict) -> str:
    mode = "DRY RUN" if data["dryRun"] else "APPLIED"
    kb = data["bytesFreed"] / 1024.0
    lines = [
        f"GC [{mode}] | state={data['stateDir']} | maxAgeDays={data['maxAgeDays']}",
        f"- Receipts files removed: {data['receiptsFilesRemoved']}",
        f"- Watches files removed: {data['watchesFilesRemoved']}",
        f"- Inbox events trimmed: {data['inboxEventsTrimmed']} (across {data['inboxChannelsTrimmed']} channels)",
        f"- Space freed: {kb:.1f} KiB ({data['bytesFreed']} bytes) | skippedActive={data['skippedActive']}",
        f"- Preserved untouched: {', '.join(data['preserved'])}",
    ]
    return "\n".join(lines)
