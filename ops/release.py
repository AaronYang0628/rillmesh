"""Pinned minipc host release. Never restarts a workload or changes traffic."""
import argparse
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import re
import socket
import subprocess as sp
import sys
import tarfile
import tempfile
import uuid
import venv

REPO = Path(__file__).resolve().parents[1]
ROOT = Path("/opt/rillmesh")
UNITS = Path("/etc/systemd/system")
LEGACY = Path("/home/aaron/Ops/ops-private")
CURRENT = ROOT / "current"
# This handoff accepts exactly the reviewed services tree and dependency set.
REV = "579ae9d73114ebbc553ba219dfc2254db8aa394c"
ARCHIVE = "d2cea95cec9652fb12ec636f6a61ac8e7488513f2726ddb9f774a5746deb120f"
PACKAGES = "e2127f45340e9c2dbb04fad858a4730196a07f6019dc403f4d4ccf6b7ccd9b80"
DEST = ROOT / "releases" / REV
ENV = Path("services/token-secondary/acme/venv")
LIB = Path("lib/python3.14/site-packages")
TIMER = "uptime-traffic-alidns-snapshot.timer"
WANTS = "timers.target.wants/" + TIMER
HOST_FILES = (
    "token-fleet/traffic-slb-feed@.service",
    "token-fleet/traffic-slb-observe@.service",
    "token-secondary/control/token-secondary-control.service",
    "token-secondary/acme/systemd/token-secondary-acme.service",
    "token-secondary/metrics/token-primary-metrics.service",
    "token-secondary/metrics/token-secondary-metrics.service",
    "token-wrq/metrics/token-wrq-metrics.service",
    "token-wrq/token-wrq-cert.service",
    "uptime-traffic/uptime-traffic-alidns-snapshot.service",
    "uptime-traffic/" + TIMER,
)
SLOTS = ("47", "115", "120", "e04", "e05")


def require(ok, code):
    if not ok:
        raise ValueError(code)


def run(*args, **kw):
    return sp.check_output(args, stderr=sp.PIPE, timeout=40, **kw)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def sync_dir(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def replace(path, data):
    """Atomically install a regular file (bytes) or a link (Path)."""
    tmp = path.with_name(".rillmesh-" + uuid.uuid4().hex)
    try:
        if isinstance(data, Path):
            tmp.symlink_to(data)
        else:
            with tmp.open("xb") as out:
                out.write(data)
                out.flush()
                os.fchmod(out.fileno(), 0o644)
                os.fsync(out.fileno())
        tmp.replace(path)
        sync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)


def archive():
    raw = run("git", "archive", "--format=tar", REV, "services", cwd=REPO)
    require(digest(raw) == ARCHIVE, "ARCHIVE_MISMATCH")
    return raw


def source(raw):
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        return {m.name: (tar.extractfile(m).read(), m.mode & 0o755)
                for m in tar if m.isfile()}


def units(files):
    before, after = {}, {}
    for name in HOST_FILES:
        f = Path("services") / name
        data = files[str(f)][0]
        before[f.name] = (LEGACY / f if name.startswith("uptime-traffic/")
                          else data.replace(bytes(CURRENT), bytes(LEGACY)))
        after[f.name] = data
    before[WANTS] = before[TIMER]
    after[WANTS] = UNITS / TIMER
    return before, after


def read_entry(path):
    if path.is_symlink():
        return path.readlink()
    return path.read_bytes() if path.is_file() else None


def check_entries(folder, expected):
    for name, value in expected.items():
        require(read_entry(folder / name) == value, "UNIT_DRIFT:" + name)


def switch(folder, old, new):
    # Safe to resume a partial rollback. Never overwrite a third version.
    for name, value in new.items():
        require(read_entry(folder / name) in (old[name], value), "UNIT_DRIFT:" + name)
    for name, value in new.items():
        found = read_entry(folder / name)
        require(found in (old[name], value), "UNIT_DRIFT:" + name)
        if found != value:
            replace(folder / name, value)
    check_entries(folder, new)


def packages(base, target=None):
    h = hashlib.sha256()
    for item in sorted(base.rglob("*")):
        require(not item.is_symlink(), "VENV_SYMLINK")
        if not item.is_file() or "__pycache__" in item.parts or item.suffix == ".pyc":
            continue
        rel = item.relative_to(base)
        data = item.read_bytes()
        h.update(str(rel).encode() + b"\0" + hashlib.sha256(data).digest())
        if target:
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
    require(h.hexdigest() == PACKAGES, "CERTBOT_DEPENDENCY_DRIFT")


CERTBOT = b'''#!/bin/sh
exec "$(dirname "$0")/python" -IB -c 'from certbot.main import main; import sys; sys.exit(main())' "$@"
'''


def validate_release(root, files):
    paths = {str(p.relative_to(root)) for p in (root / "services").rglob("*")
             if not p.is_relative_to(root / ENV) and (p.is_symlink() or not p.is_dir())}
    require(paths == set(files), "RELEASE_MEMBERSHIP_DRIFT")
    for name, (data, mode) in files.items():
        path = root / name
        require(read_entry(path) == data and path.stat().st_mode & 0o777 == mode, "RELEASE_DRIFT")
    packages(root / ENV / LIB)
    require(read_entry(root / ENV / "bin/certbot") == CERTBOT, "CERTBOT_DRIFT")
    require((root / ENV / "bin/python").resolve() == Path("/usr/bin/python3").resolve(), "PYTHON_DRIFT")


def stage(files):
    require(sys.version_info[:2] == (3, 14), "PYTHON_VERSION")
    if not DEST.exists():
        DEST.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=DEST.parent) as tmp:
            root = Path(tmp)
            for name, (data, mode) in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                path.chmod(mode)
            # Rebuild the venv's absolute entrypoints, not its private runtime state.
            venv.EnvBuilder(symlinks=True, with_pip=False).create(root / ENV)
            packages(LEGACY / ENV / LIB, root / ENV / LIB)
            replace(root / ENV / "bin/certbot", CERTBOT)
            (root / ENV / "bin/certbot").chmod(0o755)
            root.chmod(0o755)
            validate_release(root, files)
            root.rename(DEST)
            sync_dir(DEST.parent)
    validate_release(DEST, files)
    require(run("runuser", "-u", "aaron", "--", DEST / ENV / "bin/certbot", "--version").strip()
            == b"certbot 5.12.1", "CERTBOT_VERSION")
    # Validate the staged executable paths before current exists.
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        paths = []
        for f in HOST_FILES:
            path = Path(tmp) / Path(f).name
            path.write_bytes(files["services/" + f][0].replace(bytes(CURRENT), bytes(DEST)))
            paths.append(path)
        run("systemd-analyze", "verify", "--man=no", *paths)


def states():
    names = [Path(f).name for f in HOST_FILES]
    expanded = [unit for name in names for unit in
                ([name.replace("@.", f"@{n}.") for n in SLOTS] if "@" in name else [name])]
    props = "Id,ActiveState,SubState,Result,InvocationID,MainPID,NeedDaemonReload,DropInPaths,ExecStart,BindReadOnlyPaths"
    data = run("systemctl", "show", "-p", props, *expanded).decode()
    rows = {}
    for block in data.strip().split("\n\n"):
        values = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        rows[values["Id"]] = values
    require(set(rows) == set(expanded), "UNIT_MISSING")
    return rows


def check_running(rows, prefix):
    for name, row in rows.items():
        require(not row.get("DropInPaths") and row.get("NeedDaemonReload") == "no", "UNIT_OVERRIDE:" + name)
        if name != TIMER:
            require(str(prefix) + "/services/" in (row.get("ExecStart", "") + row.get("BindReadOnlyPaths", "")),
                    "NOT_LOADED:" + name)
        oneshot = name in ("token-secondary-acme.service", "token-wrq-cert.service",
                           "uptime-traffic-alidns-snapshot.service", "token-secondary-control.service")
        require(row.get("Result") == "success" and
                (row["ActiveState"] == "active" or (oneshot and row["ActiveState"] == "inactive")),
                "NOT_READY:" + name)


def plan(files):
    old, new = units(files)
    check_entries(UNITS, old)
    require(not os.path.lexists(CURRENT), "CURRENT_EXISTS")
    check_running(states(), LEGACY)
    check_links(old, new)
    require((LEGACY / "services/token-secondary/control/fleet.json").read_bytes()
            == files["services/token-secondary/control/fleet.json"][0], "FLEET_DRIFT")
    data = dict(scope="host", revision=REV, archive=ARCHIVE, packages=PACKAGES,
                units=sorted(new), restart=False, dnsChange=False)
    return dict(data, planId=digest(encoded(data)))


def check_links(old, new):
    for name, value in old.items():
        if isinstance(value, Path):
            original = new[TIMER if name == WANTS else name].replace(bytes(CURRENT), bytes(LEGACY))
            require(read_entry(value) == original, "LINK_DRIFT")


def job_path(request):
    require(str(uuid.UUID(request)) == request, "INVALID_REQUEST_ID")
    return ROOT / "jobs" / (request + ".json")


def save(job, phase):
    job["phase"] = phase
    replace(job_path(job["requestId"]), encoded(job))


def report(job=None):
    rows = states()
    pending, failed = [], []
    for name, row in rows.items():
        if job and row.get("MainPID", "0") != "0" and row.get("InvocationID") == job["original"].get(name):
            pending.append(name)
        if row["ActiveState"] == "failed" or row.get("Result") != "success":
            failed.append(name)
    current = read_entry(CURRENT) if CURRENT.is_symlink() else None
    loaded = [name for name, row in rows.items() if str(CURRENT) in
              row.get("ExecStart", "") + row.get("BindReadOnlyPaths", "")]
    drift = []
    if job and job["phase"] == "configured":
        if current != DEST:
            drift.append("current")
        else:
            for path in HOST_FILES:
                name = Path(path).name
                installed = read_entry(UNITS / name)
                if not isinstance(installed, bytes) or installed != read_entry(DEST / "services" / path):
                    drift.append(name)
            if read_entry(UNITS / WANTS) != UNITS / TIMER:
                drift.append(WANTS)
        if set(loaded) != set(rows) - {TIMER} or any(
                row.get("DropInPaths") or row.get("NeedDaemonReload") != "no" for row in rows.values()):
            drift.append("systemd")
    return dict(scope="host", revision=REV if current == DEST else None, loaded=sorted(loaded), drift=drift,
                phase=job["phase"] if job else "unmanaged", requestId=job["requestId"] if job else None,
                preHandoffProcesses=sorted(pending), failed=sorted(failed))


def restore(job, old, new):
    require(job["phase"] in ("applying", "configured", "restoring", "review"), "NOT_REVERSIBLE")
    require(not os.path.lexists(CURRENT) or (CURRENT.is_symlink() and CURRENT.readlink() == DEST), "CURRENT_DRIFT")
    check_entries(ROOT / "backup", old)
    check_links(old, new)
    save(job, "restoring")
    switch(UNITS, new, old)
    run("systemctl", "daemon-reload")
    check_running(states(), LEGACY)
    # The release directory remains available for pinned in-process references.
    CURRENT.unlink(missing_ok=True)
    save(job, "rolled_back")


def operate(action, files, request, plan_id):
    path = job_path(request) if request else None
    old, new = units(files)
    if action == "stage":
        require(plan(files)["planId"] == plan_id, "PLAN_MISMATCH")
        stage(files)
        return dict(phase="staged", revision=REV, planId=plan_id)
    if path.exists():
        job = json.loads(path.read_bytes())
        if action == "apply":
            require(job["planId"] == plan_id, "REQUEST_CONFLICT")
        elif job["phase"] != "rolled_back":
            require((ROOT / "last").read_text() == request, "JOB_SUPERSEDED")
            restore(job, old, new)
        return report(job)
    require(action == "apply", "JOB_NOT_FOUND")
    require(plan(files)["planId"] == plan_id, "PLAN_MISMATCH")
    validate_release(DEST, files)
    for name, data in old.items():
        dest = ROOT / "backup" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not os.path.lexists(dest):
            replace(dest, data)
    check_entries(ROOT / "backup", old)
    rows = states()
    check_running(rows, LEGACY)
    job = {"requestId": request, "planId": plan_id,
           "original": {k: v.get("InvocationID") for k, v in rows.items()}}
    save(job, "applying")
    replace(ROOT / "last", request.encode())
    try:
        replace(CURRENT, DEST)
        switch(UNITS, old, new)
        run("systemctl", "daemon-reload")
        check_running(states(), CURRENT)
        save(job, "configured")
    except Exception:
        save(job, "review")
        restore(job, old, new)
        raise
    return report(job)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        if "--json" in sys.argv:
            print(json.dumps(dict(schemaVersion=1, status="error", code="INVALID_ARGUMENTS")))
            sys.exit(2)
        super().error(message)


def main():
    parser = Parser(prog="rillmesh release", description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("plan", "stage", "apply", "status", "rollback", "rehearse", "verify", "audit"))
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--host", action="store_true", help="minipc host units only")
    scope.add_argument("--node", choices=SLOTS, help="inspect or rehearse one ECS pair")
    scope.add_argument("--all", action="store_true", help="inspect or rehearse all five ECS pairs")
    parser.add_argument("--revision")
    parser.add_argument("--plan")
    parser.add_argument("--request-id")
    parser.add_argument("--json", action="store_true")
    a = parser.parse_args()
    if a.action in ("rehearse", "verify") or (a.action == "status" and not a.host and a.request_id):
        if (a.host or not a.request_id or a.revision or
                (a.action == "rehearse") != bool(a.plan)):
            parser.error("rehearse requires a comparison ID and request UUID; verify requires the UUID")
        require(socket.gethostname() == "72602-minipc" and os.getuid() == pwd.getpwnam("aaron").pw_uid
                and CURRENT.is_symlink() and CURRENT.readlink() == DEST, "HOST_RELEASE_REQUIRED")
        job_path(a.request_id)
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from drill import execute, receipt
        if a.action == "status":
            return receipt(SLOTS if a.all else (a.node,), a.request_id)
        return execute(DEST, SLOTS if a.all else (a.node,), a.request_id, a.plan)
    if a.action == "audit" and not a.all:
        parser.error("audit requires --all")
    if ((a.revision is not None) != (a.action in ("plan", "audit")) or
            (a.plan is not None) != (a.action in ("stage", "apply")) or
            (a.request_id is not None and a.action not in ("apply", "rollback", "status"))):
        parser.error("unexpected or missing release options")
    require(socket.gethostname() == "72602-minipc", "WRONG_HOST")
    if not a.host:
        if a.action not in ("status", "plan", "audit") or a.request_id:
            parser.error("unsupported ECS operation")
        if a.action in ("plan", "audit"):
            require(a.revision == REV, "UNREVIEWED_REVISION")
        require(os.getuid() == pwd.getpwnam("aaron").pw_uid and CURRENT.is_symlink()
                and CURRENT.readlink() == DEST, "HOST_RELEASE_REQUIRED")
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from fleet_release import inspect
        result = inspect(DEST, SLOTS if a.all else (a.node,), a.revision)
        if a.action == "audit":
            from drill import publish_audit
            result["auditAt"] = publish_audit(result)
        return result
    if a.action == "status":
        last = ROOT / "last"
        request = a.request_id or (last.read_text() if last.exists() else None)
        return report(json.loads(job_path(request).read_bytes()) if request else None)
    if a.action == "plan":
        require(a.revision == REV, "UNREVIEWED_REVISION")
        return plan(source(archive()))
    require(a.action == "rollback" or (a.plan and re.fullmatch("[0-9a-f]{64}", a.plan)), "PLAN_REQUIRED")
    require(a.action == "stage" or a.request_id, "REQUEST_ID_REQUIRED")
    if os.geteuid() != 0:
        # Git and the working tree are never evaluated by privileged git.
        result = sp.run(["sudo", "-n", "/usr/bin/python3", "-IB", __file__, *sys.argv[1:]],
                        input=archive(), capture_output=True)
        require(result.stdout, "PRIVILEGED_RUN_FAILED")
        sys.stdout.buffer.write(result.stdout)
        raise SystemExit(result.returncode)
    os.umask(0o022)
    raw = sys.stdin.buffer.read(2_000_000)
    require(digest(raw) == ARCHIVE, "ARCHIVE_MISMATCH")
    if not ROOT.exists():
        ROOT.mkdir(mode=0o750)
        os.chown(ROOT, 0, pwd.getpwnam("aaron").pw_gid)
    require(not ROOT.is_symlink() and ROOT.stat().st_uid == 0 and not ROOT.stat().st_mode & 0o022, "UNSAFE_ROOT")
    (ROOT / "jobs").mkdir(exist_ok=True)
    with (ROOT / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return operate(a.action, source(raw), a.request_id, a.plan)


if __name__ == "__main__":
    try:
        data = main()
        print(json.dumps(dict(schemaVersion=1, **data), indent=None if "--json" in sys.argv else 2))
        if data.get("failed") or data.get("drift") or data.get("phase") in ("applying", "review", "restoring", "distributing", "verifying"):
            sys.exit(3)
    except Exception as exc:
        reason = str(exc) if isinstance(exc, ValueError) and re.fullmatch("[A-Z_]+(:[a-z0-9@.-]+)?", str(exc)) else type(exc).__name__
        print(json.dumps(dict(schemaVersion=1, status="error", code=reason)))
        sys.exit(1)
