"""Correlate numeric relay intervals with *candidate* shared Ingress failures.

Read only the pinned controller's CRI stdout. No raw lines, paths, headers,
client addresses or request bodies go into the output. No HTTP or cloud client.
"""
import bisect
from collections import Counter
import datetime
import gzip
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time


SOURCE = Path("/run/traffic-ingress-log")
ROOT = Path("/run/uptime-traffic")
OUTPUT = ROOT / "incident-evidence" / "candidates.json"
HOUR = 3600000
WINDOW = 10000
ROUTES = {
    b"/v1/chat/completions": "chat", b"/chat/completions": "chat",
    b"/v1/responses": "responses", b"/responses": "responses",
    b"/v1/messages": "messages",
    b"/v1/embeddings": "embeddings", b"/embeddings": "embeddings",
    b"/v1/images/generations": "images", b"/v1/images/edits": "images",
}
ACCESS = re.compile(
    rb'^\S+ stdout F \S+ - \S+ \[[^]]+\] "POST ([^ ?"]+)(?:\?[^ "]+)? HTTP/1\.1" '
    rb'(499|5[0-9]{2}) \d+ "[^"]*" "[^"]*" \d+ (\d{1,5}\.\d{3}) '
    rb'\[application-upstreamapp-8080\] \[\] \S+ \S+ \S+ (\S+) (\S+)$'
)
REQUEST_ID = re.compile(rb"[0-9a-f]{32}")


def parse(line):
    if b"HTTP/1.1\" 499 " not in line and b"HTTP/1.1\" 5" not in line:
        return None
    match = ACCESS.fullmatch(line.rstrip(b"\r\n"))
    if not match:
        return None
    path, status, duration, upstream, rid = match.groups()
    protocol = ROUTES.get(path)
    if not protocol and path.startswith(b"/v1beta/models/"):
        protocol = "gemini"
    # Only known model routes are eligible. An unrecognized ID still makes
    # the window ambiguous when another failure occurred in the same window.
    timestamp = datetime.datetime.fromisoformat(line.split(b" ", 1)[0].decode("ascii"))
    at = int(timestamp.timestamp() * 1000)
    return (at, protocol, int(status), round(float(duration) * 1000),
            rid.decode("ascii") if REQUEST_ID.fullmatch(rid) else None, upstream != b"-")


def correlate(windows, lines):
    """Never select the nearest success, a 400, a duplicate ID or a tie."""
    ends = sorted(windows)
    hits = {end: [] for end in ends}
    ids = Counter()
    for line in lines:
        event = parse(line)
        if not event:
            continue
        at, _, status, _, rid, _ = event
        if rid:
            ids[rid] += 1
        index = bisect.bisect_left(ends, at)
        while index < len(ends) and ends[index] - at < WINDOW:
            end = ends[index]
            row = windows[end]
            # A Go transport failure is not a normal upstream HTTP 5xx.
            # Only attribute a 499 candidate if the origin saw a failure.
            if (status == 499 and row[4]) or (status >= 500 and row[7]):
                hits[end].append(event)
            index += 1
    results = {}
    for end, possible in hits.items():
        if len(possible) != 1:
            results[str(end)] = "multiple" if possible else "none"
            continue
        at, protocol, status, elapsed, rid, responded = possible[0]
        row = windows[end]
        if not rid or not protocol or ids[rid] != 1 or (row[4] if status == 499 else row[7]) != 1:
            results[str(end)] = "unconfirmed"
            continue
        results[str(end)] = [at, protocol, status, elapsed, rid, responded]
    return results


def controller_lines(oldest):
    paths = sorted(p for p in SOURCE.iterdir()
                   if re.fullmatch(r"\d+\.log(?:\.\d{8}-\d{6}(?:\.gz)?)?", p.name)
                   and not p.is_symlink() and p.stat().st_mtime * 1000 >= oldest - WINDOW)
    if not paths:
        raise RuntimeError("missing log coverage")
    for path in paths:
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rb") as log:
            for line in log:
                if len(line) <= 32768:
                    yield line


def update(now):
    source = json.loads((ROOT / "secondary-incidents.json").read_bytes())
    if not now - 90000 <= source["at"] <= now + 5000:
        raise RuntimeError("stale source")
    try:
        previous = json.loads(OUTPUT.read_bytes())["matches"]
    except (OSError, ValueError, KeyError):
        previous = {}
    # Wait for CRI flush; finalize only closed intervals. Older rows survive
    # controller rotation but expire with the original numeric incident.
    eligible = {r[0]: r for r in source["events"]
                if now - 24 * HOUR <= r[0] < now - 15000 and (r[4] or r[7])}
    matches = {str(k): previous[str(k)] for k in eligible if str(k) in previous}
    pending = {k: r for k, r in eligible.items() if str(k) not in matches}
    if pending:
        matches.update(correlate(pending, controller_lines(min(pending))))
    if not OUTPUT.exists() or matches != previous:
        fd, name = tempfile.mkstemp(dir=OUTPUT.parent)
        try:
            with os.fdopen(fd, "w", encoding="ascii") as f:
                json.dump({"matches": matches}, f, separators=(",", ":"))
            subprocess.run(["/usr/bin/setfacl", "-m", "u:65532:r", name],
                           check=True, timeout=3, stderr=subprocess.DEVNULL)
            os.replace(name, OUTPUT)
        finally:
            Path(name).unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        update(time.time_ns() // 1000000)
    except Exception:
        raise SystemExit("Incident correlation unavailable; no log data emitted.") from None
