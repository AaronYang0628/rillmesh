"""Stream numeric host metrics from one pinned SSH target per service."""
import json
import math
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time

BASE = Path(__file__).resolve().parent
RUNTIME = Path("/run/uptime-traffic")
SSH = ["ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=7", "-oStrictHostKeyChecking=yes",
       "-oUpdateHostKeys=no", "-oClearAllForwardings=yes", "-oForwardAgent=no", "-oControlPath=none",
       "-oServerAliveInterval=12", "-oServerAliveCountMax=2", "-oLogLevel=ERROR"]
COMMON = set("""
ticks idle cores MemTotal MemAvailable SwapTotal SwapFree load1 load5 load15 pressure
uptime rx tx tcp edgeId edge_current edge_peak edge_max edge_killed
""".split())
PRIMARY = COMMON | set("""
connections peakConnections bytesIn bytesOut wgUp sshUp wgCurrent sshCurrent
""".split())
SECONDARY = COMMON | set("""
directId
direct_current direct_peak direct_max direct_killed relay_requests_total
relay_failures_total relay_encoded_total relay_plain_bytes_total relay_wire_bytes_total
""".split())
COUNTERS = ("relay_requests_total", "relay_failures_total", "relay_encoded_total",
            "relay_plain_bytes_total", "relay_wire_bytes_total")


def check_target(alias, address):
    if socket.gethostname() != "72602-minipc":
        raise RuntimeError("wrong host")
    cfg = subprocess.check_output(SSH + ["-G", alias], timeout=7, text=True)
    for field, value in (("hostname", address), ("port", "22")):
        if [s.split()[1] for s in cfg.splitlines() if s.startswith(field + " ")] != [value]:
            raise RuntimeError("wrong target")


def read_sample(stream, fields):
    values = {}
    for _ in range(len(fields) + 1):
        line = stream.readline(128)
        if line == b"END\n":
            if set(values) != fields or not values["MemTotal"] or values["MemAvailable"] > values["MemTotal"]:
                raise ValueError("incomplete sample")
            return values
        name, raw = line.decode("ascii").split()
        if name not in fields or name in values:
            raise ValueError("invalid metric")
        value = float(raw) if name in ("load1", "load5", "load15", "pressure", "uptime") else int(raw)
        if not math.isfinite(value) or value < 0 or value > 2**53 - 1:
            raise ValueError("invalid numeric value")
        values[name] = value
    raise ValueError("missing sample boundary")


def snapshot(v, prev, history, at):
    primary = "connections" in v
    point = {"at": at, "available": v["MemAvailable"], "edge": v["edge_current"],
             "cpu": None, "rx": None, "tx": None}
    if primary:
        point.update(connections=None, httpsIn=None, httpsOut=None)
    else:
        point.update(requests=None, encoded=None, failures=None)
    if prev:
        seconds = v["uptime"] - prev["uptime"]
        ticks = v["ticks"] - prev["ticks"]
        idle = v["idle"] - prev["idle"]
        if 5 <= seconds <= 30 and ticks > 0 and 0 <= idle <= ticks:
            point["cpu"] = round(100 * (ticks-idle) / ticks, 1)
            for direction in ("rx", "tx"):
                if v[direction] >= prev[direction]:
                    point[direction] = round((v[direction]-prev[direction])*8/seconds/1e6, 3)
            counters = ("connections", "bytesIn", "bytesOut") if primary else COUNTERS
            names = ("connections", "httpsIn", "httpsOut") if primary else ("requests", "failures", "encoded")
            if v["edgeId"] == prev["edgeId"] and all(v[k] >= prev[k] for k in counters):
                for name, key in zip(names, counters):
                    point[name] = v[key] - prev[key]
    history[:] = [p for p in history if at-3600000 < p["at"] < at][-359:]
    history.append(point)
    data = {
        "at": at, "cores": v["cores"], "load": [v["load1"], v["load5"], v["load15"]],
        "total": v["MemTotal"], "swap": v["SwapTotal"]-v["SwapFree"], "swapTotal": v["SwapTotal"],
        "pressure": v["pressure"], "tcp": v["tcp"],
        "edge": {k: v["edge_"+k] for k in ("current", "peak", "max", "killed")},
        "history": history,
    }
    if primary:
        data["totals"] = {k: v[k] for k in PRIMARY - COMMON}
    else:
        data["totals"] = {name: v[key] for name, key in zip(("requests","failures","encoded","plain","wire"), COUNTERS)}
        data["direct"] = {k: v["direct_"+k] for k in ("current", "peak", "max", "killed")}
    return data


def publish(data, output):
    if output.parent.resolve() != RUNTIME or RUNTIME.stat().st_uid != os.getuid():
        raise RuntimeError("invalid output directory")
    fd, name = tempfile.mkstemp(dir=RUNTIME, prefix=f".{output.stem}-")
    try:
        with os.fdopen(fd, "w", encoding="ascii") as f:
            json.dump(data, f, allow_nan=False, separators=(",", ":"))
        subprocess.run(["/usr/bin/setfacl", "-m", "u:65532:r", name], check=True, timeout=3)
        os.replace(name, output)
    finally:
        Path(name).unlink(missing_ok=True)


def main():
    if sys.argv[1:] == ["--primary"]:
        alias, address, fields = "ecs-99", "47.110.67.161", PRIMARY
        program, output = "sample-primary.py", RUNTIME / "primary-load.json"
        remote = "exec /usr/bin/setpriv --no-new-privs --bounding-set=-all,+dac_override /usr/bin/python3 -IBu -"
    elif not sys.argv[1:]:
        alias, address, fields = "ecs-lc-99", "115.29.224.174", SECONDARY
        program, output = "sample.sh", RUNTIME / "secondary-load.json"
        remote = "exec /usr/bin/setpriv --reuid=nobody --regid=nogroup --clear-groups --no-new-privs /bin/sh -s"
    else:
        raise RuntimeError("unsupported target")
    check_target(alias, address)
    prev, history = None, []
    command = SSH + [alias, remote]
    with (BASE / program).open("rb") as source, subprocess.Popen(
            command, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            while True:
                signal.alarm(35)
                v = read_sample(proc.stdout, fields)
                signal.alarm(0)
                publish(snapshot(v, prev, history, time.time_ns() // 1_000_000), output)
                prev = v
        finally:
            proc.terminate()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Entry metrics unavailable; retrying without publishing partial data")
