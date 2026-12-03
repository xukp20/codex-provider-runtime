"""Small atomic records and cross-process locks, without a second database."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time


_NETWORK_FS_TYPES = frozenset({
    "ceph",
    "nfs",
    "nfs4",
    "cifs",
    "smb",
    "smb2",
    "smb3",
    "smbfs",
    "lustre",
    "glusterfs",
    "fuse.sshfs",
    "fuse.ceph",
    "fuse.glusterfs",
    "fuse.s3fs",
    "fuse.rclone",
    "afs",
    "gpfs",
    "panfs",
    "beegfs",
})


def key(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:24]


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def atomic_json(path: Path, value) -> None:
    private_dir(path.parent)
    fd, name = tempfile.mkstemp(prefix=".new-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def detect_network_fs(path: Path) -> str | None:
    """Best-effort diagnostic check for network filesystems on Linux (/proc/mounts).

    Used strictly for doctor diagnostics and guardrails — never to silently switch
    locking semantics without explicit configuration.
    """
    if os.name == "nt" or not Path("/proc/mounts").is_file():
        return None
    try:
        target = path.expanduser().resolve()
    except OSError:
        target = path.expanduser()
    # Walk up until an existing parent is found so mounts match even before creation.
    probe = target
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    probe_str = str(probe)
    best_mount = ""
    best_fstype: str | None = None
    try:
        lines = Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mount_point = parts[1].replace("\\040", " ")
        fstype = parts[2].lower()
        if mount_point == "/" or probe_str == mount_point or probe_str.startswith(mount_point.rstrip("/") + "/"):
            if len(mount_point) > len(best_mount):
                best_mount = mount_point
                best_fstype = fstype
    if best_fstype in _NETWORK_FS_TYPES:
        return best_fstype
    return None


class FileLock:
    def __init__(self, path: Path, timeout: float = 30, *, shared_fs: bool = False):
        self.path = path
        self.timeout = timeout
        self.shared_fs = bool(shared_fs)
        self.stream = None

    def acquire(self):
        private_dir(self.path.parent)
        self.stream = self.path.open("a+b")
        self.stream.seek(0, 2)
        if self.stream.tell() == 0:
            self.stream.write(b"\0")
            self.stream.flush()
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self.stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    if self.shared_fs:
                        # POSIX F_SETLK record lock propagates across NFSv4 / CephFS clients.
                        fcntl.lockf(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    else:
                        fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except (BlockingIOError, OSError):
                if time.monotonic() >= deadline:
                    self.stream.close()
                    self.stream = None
                    raise TimeoutError(f"Lock is busy: {self.path}")
                time.sleep(.05)

    def release(self):
        if self.stream is None:
            return
        if os.name == "nt":
            import msvcrt
            self.stream.seek(0)
            msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            if self.shared_fs:
                fcntl.lockf(self.stream.fileno(), fcntl.LOCK_UN)
            else:
                fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
        self.stream.close()
        self.stream = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_):
        self.release()


@asynccontextmanager
async def locked(path: Path, timeout: float = 30, *, shared_fs: bool = False):
    lock = FileLock(path, timeout, shared_fs=shared_fs)
    # Shield acquisition: cancellation must not leave a later acquired lock open.
    task = asyncio.create_task(asyncio.to_thread(lock.acquire))
    try:
        await asyncio.shield(task)
    except BaseException:
        await task
        lock.release()
        raise
    try:
        yield
    finally:
        lock.release()
