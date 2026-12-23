"""Sent over pinned SSH; all writes are confined to a new private drill directory."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile


def check(condition):
    if not condition:
        raise ValueError("DRILL_CHECK_FAILED")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def verify(folder, hashes):
    check(not folder.is_symlink() and folder.is_dir())
    check({p.name for p in folder.iterdir()} == set(hashes))
    for name, value in hashes.items():
        file = folder / name
        check(stat.S_ISREG(file.lstat().st_mode) and file.stat().st_mode & 0o777 == 0o500)
        check(sha(file.read_bytes()) == value)


def rehearse(folder, previous, candidate, before, target):
    """No executable is launched. Only a sandbox symlink may change."""
    check(previous.keys() == before.keys() == candidate.keys() == target.keys())
    folder.mkdir(mode=0o700)
    for sub, files, hashes in (("previous", previous, before), ("candidate", candidate, target)):
        base = folder / sub
        base.mkdir(mode=0o700)
        for name, data in files.items():
            check(name in ("origin", "edge", "router", "scheduler"))
            with (base / name).open("xb") as f:
                f.write(data)
                f.flush()
                os.fchmod(f.fileno(), 0o500)
                os.fsync(f.fileno())
        verify(base, hashes)
    for sub, hashes in (("previous", before), ("candidate", target), ("previous", before)):
        link = folder / "next"
        link.symlink_to(sub)
        link.replace(folder / "drill-current")
        check((folder / "drill-current").readlink() == Path(sub))
        verify(folder / sub, hashes)


def verify_restored(folder, before, target):
    check(not folder.is_symlink() and (folder / "drill-current").readlink() == Path("previous"))
    verify(folder / "candidate", target)
    verify(folder / "previous", before)


def receive(spec, root, input_stream, running):
    check(not root.is_symlink())
    if not spec["verify"]:
        root.mkdir(mode=0o700, exist_ok=True)
    check(root.is_dir() and root.stat().st_uid == os.getuid() and stat.S_IMODE(root.stat().st_mode) == 0o700)
    folder = root / spec["id"]
    before, target = spec["before"], spec["target"]

    original = running()
    def running_bytes():
        return {k: Path(f"/proc/{pid}/exe").read_bytes() for k, pid in original.items()}
    old = running_bytes()
    check({k: sha(v) for k,v in old.items()} == before)
    if not spec["verify"]:
        check(shutil.disk_usage(root).free > 512 * 1024**2)
        incoming = {}
        with gzip.GzipFile(fileobj=input_stream, mode="rb") as stream:
            for name in sorted(target):
                size = spec["sizes"][name]
                check(0 < size <= 64 * 1024**2)
                incoming[name] = stream.read(size)
                check(sha(incoming[name]) == target[name])
            check(stream.read(1) == b"")
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            candidate = Path(tmp) / "bundle"
            rehearse(candidate, old, incoming, before, target)
            check(not os.path.lexists(folder))
            candidate.rename(folder)
    verify_restored(folder, before, target)
    check(running() == original and {k: sha(v) for k,v in running_bytes().items()} == before)
    return original


if __name__ == "__main__":
    check(os.getuid() == 0)
    spec = json.loads(sys.argv[1])

    def running():
        result = {}
        for key, unit in spec["units"].items():
            raw = subprocess.check_output(["systemctl", "show", unit, "-p", "MainPID", "--value"], timeout=4)
            pid = int(raw)
            check(pid > 1)
            result[key] = pid
        return result

    print(json.dumps(receive(spec, Path("/opt/rillmesh-stage"), sys.stdin.buffer, running)))
