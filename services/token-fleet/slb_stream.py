#!/usr/bin/env python3
"""Bounded, one-way telemetry stream. Never accepts addresses or commands."""
import argparse
import json
import os
from pathlib import Path
import re
import signal
import socket
import sys
import time


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def numbers(state, fleet, members, now, previous):
    if (set(state) != {"fleet", "at", "nodes"} or state["fleet"] != fleet or
            type(state["at"]) is not int or not -2000 <= now - state["at"] <= 35000 or
            state["at"] <= previous or set(state["nodes"]) != set(members)):
        raise ValueError("stale or partial state")
    for row in state["nodes"].values():
        if (set(row) != {"at", "weight", "active", "limit", "budgetKbps", "txKbps"} or
                any(type(v) is not int or v < 0 for v in row.values()) or
                row["weight"] > 100 or row["active"] > 24 or
                not 1 <= row["budgetKbps"] <= 10000000 or row["txKbps"] > 1000000000):
            raise ValueError("invalid counters")
        if row["at"] == 0:
            if row["active"] or row["limit"] or row["txKbps"]:
                raise ValueError("invalid withdrawal")
        elif not (0 <= state["at"] - row["at"] <= 35000 and 8 <= row["limit"] <= 24):
            raise ValueError("invalid sample")
    return state["at"]


def frame(stream, timeout=20):
    # A half-open SSH channel may never deliver EOF. Bound a complete line,
    # not each byte, so even a partial frame cannot hold the writer lock.
    def expired(*_):
        raise TimeoutError("telemetry stalled")
    previous = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, timeout)
        return stream.readline(8193)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def receive(stream, routes, destination, clock, timeout=20):
    import fcntl
    import tempfile
    fleet, members = routes["fleet"], routes["members"]
    if (not re.fullmatch("[0-9a-f]{64}", fleet) or not 2 <= len(members) <= 10 or
            len(set(members)) != len(members) or routes["local"] not in members):
        raise ValueError("invalid routes")
    with (destination.parent / "receiver.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        previous = 0
        if destination.exists():
            previous = json.loads(destination.read_bytes(), object_pairs_hook=unique)["at"]
        while line := frame(stream, timeout):
            if len(line) > 8192 or not line.endswith(b"\n"):
                raise ValueError("invalid frame")
            value = json.loads(line, object_pairs_hook=unique)
            previous = numbers(value, fleet, members, clock(), previous)
            with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as tmp:
                try:
                    tmp.write(line)
                    tmp.flush()
                    os.fchmod(tmp.fileno(), 0o640)
                    os.replace(tmp.name, destination)
                finally:
                    Path(tmp.name).unlink(missing_ok=True)


def narrow(state, routes, front):
    """Only send samples for the exact local set of verified direct peers."""
    ids = routes["members"]
    if (routes["fleet"] != state["fleet"] or routes["local"] != front or front not in ids
            or not 2 <= len(ids) <= 10 or len(ids) != len(set(ids))
            or not set(ids) <= state["nodes"].keys() or set(ids) != set(routes["network"])):
        raise ValueError("unverified direct peer list")
    return {"fleet": state["fleet"], "at": state["at"], "nodes": {k: state["nodes"][k] for k in ids}}


def dispatch_scope(inventory, folder, now, front):
    # Only a structurally valid publication may authorize local fallback.
    # Collector read errors leave this file untouched, including observedAt.
    import slb
    try:
        status = slb.read(folder / "status.json")
        if (status["error"] is None and status["fleet"] == inventory.revision
                and status["weighted"] is True and status["ttl"] == 600
                and type(status["observedAt"]) is int and 0 < status["observedAt"] <= now + 2000
                and inventory.valid_weights(status["weights"]) and status["weights"] == status["shares"]
                and status["enabled"].keys() == status["weights"].keys()
                and all(status["enabled"][k] is (v > 0) for k, v in status["weights"].items())):
            active = {k for k, v in status["enabled"].items() if v is True}
            if now - status["observedAt"] > 360000:
                return "local", active.intersection({front})
            return "pool", active
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        pass
    return "withdrawn", set()


def enabled_nodes(inventory, folder, now):
    return dispatch_scope(inventory, folder, now, None)[1]


def project_dispatch(inventory, policy, folder, now, front):
    import slb
    mode, enabled = dispatch_scope(inventory, folder, now, front)
    state = slb.project(inventory, policy, folder, now, primary=front is not None and "47" in policy["weights"])
    for key, sample in state["nodes"].items():
        if key not in enabled:
            sample["weight"] = 0
    return mode, state


def send(policy_path, front=None):
    if socket.gethostname() != "gateway-controller" or os.getuid() == 0:
        raise RuntimeError("wrong sender")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import slb
    import slb_trial
    folder = Path("/run/uptime-traffic")
    inventory = slb.load()
    previous_mode = None
    while True:
        now = time.time_ns() // 1000000
        policy = slb.read(policy_path)
        if slb.load().revision != inventory.revision:
            raise ValueError("verify fleet before resuming")
        mode, state = project_dispatch(inventory, policy, folder, now, front)
        if mode != previous_mode:
            print(f"dispatch scope={mode}", file=sys.stderr, flush=True)
            previous_mode = mode
        if front is not None:
            if front not in inventory.ids:
                raise ValueError("unknown front")
            routes = slb.read(policy_path.parent / f"routes-{front}.json")
            state = narrow(state, routes, front)
            slb_trial.restrict(state, front, folder)
        print(json.dumps(state, separators=(",", ":"), sort_keys=True, allow_nan=False), flush=True)
        time.sleep(5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("send").add_argument("--policy", required=True, type=Path)
    commands.choices["send"].add_argument("--front", choices=("47","115","120","e04","e05"))
    commands.add_parser("receive")
    args = parser.parse_args()
    if args.action == "send":
        send(args.policy, args.front)
    else:
        if os.getuid() == 0 or os.environ.get("SSH_ORIGINAL_COMMAND"):
            sys.exit("dedicated restricted receiver required")
        conf = json.loads(Path("/etc/traffic-slb/routes.json").read_bytes(), object_pairs_hook=unique)
        try:
            receive(sys.stdin.buffer, conf, Path("/run/traffic-slb/state.json"), lambda: time.time_ns() // 1000000)
        except (TimeoutError, BlockingIOError):
            sys.exit("telemetry timeout or active writer")
