"""A short, local-only withdrawal lease for a single isolated acceptance front."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat
import time

DIRECTORY = Path.home() / ".local/state/traffic-slb"
CONFIG = Path("/etc/traffic-slb")
LIFETIME = 45000


def now_ms():
    return time.monotonic_ns() // 1_000_000


def lease_path(front):
    return DIRECTORY / f"verify-{front}.lock"


@contextmanager
def hold(front, worker, fleet):
    # The lock, not the mere existence of a file, grants the lease. A killed
    # verifier loses the lock automatically. Never unlink the locked inode.
    path = lease_path(front)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "wb") as out:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077 or meta.st_nlink != 1:
            raise ValueError("invalid verifier lock")
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        expires = now_ms() + LIFETIME
        out.truncate(0)
        out.write(json.dumps([front, worker, fleet, expires]).encode())
        out.flush()
        try:
            yield expires
        finally:
            out.truncate(0)


def restrict(state, front, snapshots):
    """Only remove weight; never override a withdrawal or add a destination."""
    if os.path.lexists(CONFIG / f"production-{front}"):
        return
    try:
        fd = os.open(lease_path(front), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            meta = os.fstat(fd)
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077
                    or meta.st_nlink != 1 or not 0 < meta.st_size <= 256):
                return
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                owner, worker, fleet, expires = json.loads(stream.read(257))
        if (owner != front or worker == front or worker not in state["nodes"] or fleet != state["fleet"]
                or type(expires) is not int or not 0 < expires - now_ms() <= LIFETIME):
            return
        import slb
        live = slb.read(snapshots / f"slb-{front}.json")
        if (live["local"] != front or live["fleet"] != fleet or live["mode"] != "direct"
                or not 0 <= state["at"] - live["at"] <= 35000):
            return
    except (OSError, KeyError, ValueError, TypeError):
        return
    for node, sample in state["nodes"].items():
        if node != worker:
            sample["weight"] = 0
