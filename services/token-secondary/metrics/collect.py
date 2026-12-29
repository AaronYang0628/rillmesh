"""Stream numeric host metrics from one pinned SSH target per service."""
import http.client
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
relay_rejected_total relay_inflight relay_peak_hour relay_limit relay_started_ms
""".split())
COUNTERS = {"requests": "relay_requests_total", "failures": "relay_failures_total",
            "encoded": "relay_encoded_total", "plain": "relay_plain_bytes_total",
            "wire": "relay_wire_bytes_total", "rejected": "relay_rejected_total"}
ORIGIN = {"originFailures": "relay_failures_total", "originRejected": "relay_rejected_total",
          "upstream": "relay_upstream_5xx_total", "invalid": "relay_invalid_total",
          "originLimit": "relay_limit", "originActive": "relay_inflight", "originStarted": "relay_started_ms"}
INCIDENTS = RUNTIME / "secondary-incidents.json"
DAY = 86_400_000
EVENT_KEYS = ("at", "requests", "encoded", "failures", "originFailures",
              "rejected", "originRejected", "upstream", "invalid")


def read_previous(path):
    try:
        if path.is_symlink() or path.stat().st_size > 2_000_000:
            return {}
        value = json.loads(path.read_bytes())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


class IncidentHistory:
    """Only interval counters, never individual HTTP requests or error text."""

    def __init__(self, stored, history, now):
        self.since = now
        self.at = 0
        self.rows = []
        if (type(stored.get("since")) is int and type(stored.get("at")) is int
                and 0 < stored["since"] <= stored["at"] <= now
                and isinstance(stored.get("events"), list)):
            self.since = max(now - DAY, stored["since"])
            for row in stored["events"]:
                if (isinstance(row, list) and len(row) == len(EVENT_KEYS)
                        and all(x is None or type(x) is int and 0 <= x <= 2**53-1 for x in row)
                        and row[0] and self.since <= row[0] <= stored["at"]
                        and (not self.rows or row[0] > self.rows[-1][0])):
                    self.rows.append(row)
            self.at = stored["at"]
        for point in history:
            self.add(point)

    def add(self, point):
        at = point["at"]
        if at <= self.at:
            return
        if not self.at:
            self.since = at
        self.at = at
        self.since = max(self.since, at - DAY)
        row = [point[k] for k in EVENT_KEYS]
        # Keep partial samples as evidence of a gap, never as false zeros.
        if any(x != 0 for x in row[3:]):
            self.rows.append(row)
        while self.rows and self.rows[0][0] < self.since:
            self.rows.pop(0)
        if len(self.rows) > 9000:
            self.rows = self.rows[-9000:]
            self.since = self.rows[0][0]

    def export(self):
        return {"since": self.since, "at": self.at, "events": self.rows}


def previous_history(output, now):
    points = read_previous(output).get("history")
    if not isinstance(points, list):
        return []
    keys = set(EVENT_KEYS) | {"available", "edge", "cpu", "rx", "tx", "active", "limit"}
    history = []
    for p in points[-360:]:
        if (isinstance(p, dict) and set(p) == keys and type(p["at"]) is int
                and now - 3_600_000 < p["at"] <= now
                and (not history or history[-1]["at"] < p["at"])
                and all(n is None or type(n) in (int, float) and 0 <= n <= 2**53-1 for n in p.values())
                and all(p[k] is None or type(p[k]) is int for k in EVENT_KEYS)):
            history.append(p)
    return history


def origin_metrics():
    # Only the fixed local peer sees upstream HTTP statuses. Missing values
    # must not turn into a false zero or hide an otherwise healthy edge.
    conn = http.client.HTTPConnection("127.0.0.1", 19842, timeout=2)
    try:
        conn.request("GET", "/metrics")
        response = conn.getresponse()
        raw = response.read(2049)
        if response.status != 200 or len(raw) > 2048:
            raise ValueError()
        pairs = dict(line.split() for line in raw.decode("ascii").splitlines())
        values = {key: int(pairs[name]) for key, name in ORIGIN.items()}
        if any(not 0 <= n <= 2**53 - 1 for n in values.values()):
            raise ValueError()
        return values
    except (ValueError, KeyError, OSError, http.client.HTTPException):
        return dict.fromkeys(ORIGIN)
    finally:
        conn.close()


def check_target(alias, address):
    if socket.gethostname() != "gateway-controller":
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
        point.update(requests=None, encoded=None, failures=None, rejected=None,
                     originRejected=None, originFailures=None, upstream=None, invalid=None,
                     active=v["relay_inflight"], limit=v["relay_limit"])
    if prev:
        seconds = v["uptime"] - prev["uptime"]
        ticks = v["ticks"] - prev["ticks"]
        idle = v["idle"] - prev["idle"]
        if 5 <= seconds <= 30 and ticks > 0 and 0 <= idle <= ticks:
            point["cpu"] = round(100 * (ticks-idle) / ticks, 1)
            for direction in ("rx", "tx"):
                if v[direction] >= prev[direction]:
                    point[direction] = round((v[direction]-prev[direction])*8/seconds/1e6, 3)
            counters = {"connections": "connections", "httpsIn": "bytesIn", "httpsOut": "bytesOut"} if primary else COUNTERS
            if (v["edgeId"] == prev["edgeId"] and (primary or v["relay_started_ms"] == prev["relay_started_ms"])
                    and all(v[k] >= prev[k] for k in counters.values())):
                for name, key in counters.items():
                    if name not in point:
                        continue
                    point[name] = v[key] - prev[key]
            if not primary and v["originStarted"] and v["originStarted"] == prev["originStarted"]:
                for name in ("originRejected", "originFailures", "upstream", "invalid"):
                    if v[name] >= prev[name]:
                        point[name] = v[name] - prev[name]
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
        data["totals"] = {name: v[key] for name, key in COUNTERS.items()}
        data["totals"].update({k: v[k] for k in ORIGIN if k != "originStarted"}, peak=v["relay_peak_hour"])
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
        alias, address, fields = "edge-node1-demo", "198.51.100.11", PRIMARY
        program, output = "sample-primary.py", RUNTIME / "primary-load.json"
        remote = "exec /usr/bin/setpriv --no-new-privs --bounding-set=-all,+dac_override /usr/bin/python3 -IBu -"
    elif not sys.argv[1:]:
        alias, address, fields = "edge-node2-demo", "198.51.100.12", SECONDARY
        program, output = "sample.sh", RUNTIME / "secondary-load.json"
        remote = "exec /usr/bin/setpriv --reuid=nobody --regid=nogroup --clear-groups --no-new-privs /bin/sh -s"
    else:
        raise RuntimeError("unsupported target")
    check_target(alias, address)
    prev, history = None, []
    if fields is SECONDARY:
        now = time.time_ns() // 1_000_000
        history = previous_history(output, now)
        incidents = IncidentHistory(read_previous(INCIDENTS), history, now)
    command = SSH + [alias, remote]
    with (BASE / program).open("rb") as source, subprocess.Popen(
            command, stdin=source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        try:
            while True:
                signal.alarm(35)
                v = read_sample(proc.stdout, fields)
                if fields is SECONDARY:
                    v.update(origin_metrics())
                signal.alarm(0)
                data = snapshot(v, prev, history, time.time_ns() // 1_000_000)
                publish(data, output)
                if fields is SECONDARY:
                    incidents.add(history[-1])
                    publish(incidents.export(), INCIDENTS)
                prev = v
        finally:
            proc.terminate()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        raise SystemExit("Entry metrics unavailable; retrying without publishing partial data")
