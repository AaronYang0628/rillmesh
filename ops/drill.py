"""Stage and verify only. Never install units, run candidates or switch serving paths."""
import fcntl
import gzip
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import uuid

from fleet_release import TARGETS, inspect
from sandbox import check, rehearse, sha, verify_restored

HERE = Path(__file__).resolve().parent
STATE = Path.home() / ".local/state/rillmesh/drills"
SNAPSHOT = Path("/run/uptime-traffic/rillmesh-release.json")


def build(rev):
    env = dict(os.environ, GOOS="linux", GOARCH="amd64", CGO_ENABLED="0", GOPROXY="off",
               GOTOOLCHAIN="local", GOWORK="off", GOFLAGS="")
    out = {}
    with tempfile.TemporaryDirectory(dir="/tmp/opencode") as tmp:
        src = Path(tmp) / "scripts/token-gateway"
        raw = subprocess.check_output(["git", "archive", rev, "scripts/token-gateway"],
                                      cwd=HERE.parent, stderr=subprocess.PIPE)
        subprocess.run(["tar", "xf", "-", "-C", tmp], input=raw, check=True, stderr=subprocess.PIPE)
        for key, pkg in (("edge", "."), ("router", "./cmd/ingress"), ("scheduler", "./cmd/traffic-slb")):
            binary = Path(tmp) / key
            subprocess.run(["go", "build", "-mod=readonly", "-buildvcs=false", "-trimpath",
                            "-o", binary, pkg], env=env, cwd=src, check=True, timeout=120, capture_output=True)
            out[key] = binary.read_bytes()
            check(sha(out[key]) == TARGETS[key])
    return out


def store(path, value, public=False):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(json.dumps(value, separators=(",", ":")).encode())
            file.flush()
            os.fsync(file.fileno())
            if public:
                os.fchmod(file.fileno(), 0o644)
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def project(job):
    # This is the only data shared with the read-only dashboard mount.
    return dict(schema=1, fleet=job["fleet"], revision=job["revision"], at=job["at"], host=job.get("host"),
                phase=job["phase"], nodes=[dict(id=n["id"], paired=n["paired"],
                different=n["different"], result=job["results"].get(n["id"], "pending"))
                for n in job["nodes"]])


def publish_audit(comparison):
    """Separate fresh production comparisons from the immutable drill results."""
    at = int(time.time() * 1000)
    store(SNAPSHOT.with_name("rillmesh-versions.json"), dict(
        schema=1, at=at, fleet=comparison["fleet"], revision=comparison["revision"],
        nodes=[dict(id=n["id"], paired=n["paired"], different=n["different"])
               for n in comparison["nodes"]]), public=True)
    return at


def receipt(slots, request):
    check(str(uuid.UUID(request)) == request)
    job = json.loads((STATE / request / "receipt.json").read_bytes())
    check(job["requestId"] == request and [n["id"] for n in job["nodes"]] == list(slots))
    return job


def check_node(stage, node, request, candidate, folder):
    slot = node["id"]
    service = stage.NODES[slot][3]
    units = {"scheduler": "traffic-slb.service", "edge": service + "-edge.service"}
    if slot != "47":
        units["router"] = service + "-direct.service"
    before = node["running"]
    def origin_pid():
        pid = int(stage.run("systemctl", "show", service + "-origin.service", "-p", "MainPID", "--value"))
        check(pid > 1)
        return pid
    pid = origin_pid()
    local = folder / slot
    local_before, local_target = {"origin": before["origin"]}, {"origin": TARGETS["origin"]}
    spec = dict(id=request, verify=candidate is None, units=units,
                before={k: before[k] for k in units}, target={k: TARGETS[k] for k in units})
    payload = None
    if candidate:
        origin = stage.admin("cat", f"/proc/{pid}/exe")
        rehearse(local, {"origin": origin}, {"origin": candidate["edge"]}, local_before, local_target)
        spec["sizes"] = {k: len(candidate[k]) for k in units}
        payload = gzip.compress(b"".join(candidate[k] for k in sorted(units)), compresslevel=1, mtime=0)
    verify_restored(local, local_before, local_target)
    code = (HERE / "sandbox.py").read_text()
    result = stage.remote(slot, "python3 -IB -c " + shlex.quote(code) + " " + shlex.quote(json.dumps(spec)), payload)
    pids = json.loads(result)
    check(set(pids) == set(units) and all(type(i) is int and i > 1 for i in pids.values()))
    check(origin_pid() == pid)
    return dict(origin=pid, **pids)


def execute(root, slots, request, plan):
    check(str(uuid.UUID(request)) == request)
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    folder = STATE / request
    record = folder / "receipt.json"
    with (STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if record.exists():
            job = receipt(slots, request)
            if plan:
                check(plan == job["comparisonId"])
                return job
            check(job["phase"] in ("rehearsed", "verified"))
        else:
            check(plan and not folder.exists())
        comparison = inspect(root, slots, root.name)
        check(comparison["comparisonId"] == (plan or job["comparisonId"]))
        check(all(n["paired"] for n in comparison["nodes"]))
        import slb_stage as stage
        if plan:
            folder.mkdir(mode=0o700)
            job = dict(**comparison, requestId=request, phase="distributing", results={}, processes={})
            job["readOnly"] = False
        else:
            job["phase"] = "verifying"
            job["results"] = {}
        host = json.loads(subprocess.check_output([sys.executable, "-IB", HERE / "release.py",
                          "status", "--host", "--json"], timeout=30))
        check(host["phase"] == "configured" and host["revision"] == root.name)
        job["host"] = dict(loaded=len(host["loaded"]), prior=len(host["preHandoffProcesses"]),
                           at=int(time.time() * 1000))
        def save():
            job["at"] = int(time.time() * 1000)
            store(record, job)
            if len(slots) == len(stage.NODES):
                store(SNAPSHOT, project(job), public=True)
        save()
        try:
            candidate = build(root.name) if plan else None
            for node in job["nodes"]:
                slot = node["id"]
                job["results"][slot] = "checking"
                save()
                pids = check_node(stage, node, request, candidate, folder)
                if plan:
                    job["processes"][slot] = pids
                else:
                    check(job["processes"][slot] == pids)
                job["results"][slot] = "restored" if plan else "verified"
                save()
            check(inspect(root, slots, root.name)["comparisonId"] == comparison["comparisonId"])
            job["phase"] = "rehearsed" if plan else "verified"
        except Exception:
            job["phase"] = "review"
            save()
            raise
        save()
        return job
