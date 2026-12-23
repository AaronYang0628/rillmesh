"""Project local fleet telemetry for the experimental L7 front. No networking."""
import argparse
import ipaddress
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time

CONTROL = Path(__file__).resolve().parents[1] / "token-secondary/control"
sys.path.insert(0, str(CONTROL))
from fleet import load, unique


def read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
        raise ValueError("invalid input")
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def members(inventory, primary=False):
    # 47 requires explicit onboarding, independent of its DNS recovery role.
    return [n for n in inventory.nodes if n.recordId is not None and
            (primary if n.id == "47" else n.mode == "relay")]


def routes(inventory, local, primary=False, network=None):
    ids = [n.id for n in members(inventory, primary)]
    if len(ids) < 2 or (local and local not in ids):
        raise ValueError("unknown local gateway")
    result = {"fleet": inventory.revision, "members": ids, "local": local}
    if network is not None:
        private = [ipaddress.ip_network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
        if (not local or type(network) is not dict or set(network) != set(ids) or
                len(set(network.values())) != len(ids) or
                not all(type(ip) is str and any(ipaddress.IPv4Address(ip) in subnet for subnet in private)
                        for ip in network.values())):
            raise ValueError("expected one verified private address per member")
        result["network"] = network
    return result


def measure(data, now):
    at = data["at"]
    row = data["history"][-1]
    totals = data["totals"]
    if (type(at) is not int or not 0 <= now - at <= 35000 or row["at"] != at
            or type(row["tx"]) not in (float, int) or not math.isfinite(row["tx"])
            or not 0 <= row["tx"] <= 1000000):
        raise ValueError("unavailable measurement")
    limits = [row["limit"], totals["originLimit"]]
    active = [row["active"], totals["originActive"]]
    if (not all(type(v) is int and 8 <= v <= 24 for v in limits) or limits[0] != limits[1]
            or not all(type(v) is int and 0 <= v <= 24 for v in active)):
        raise ValueError("incomplete or unsynchronized relay")
    return {"at": at, "limit": limits[0], "active": max(active), "txKbps": math.ceil(row["tx"] * 1000)}


def project(inventory, policy, directory, now, primary=False):
    gateways = members(inventory, primary)
    if (type(policy) is not dict or set(policy) != {"fleet", "weights"}
            or policy["fleet"] != inventory.revision or type(policy["weights"]) is not dict
            or policy["weights"].keys() != {n.id for n in gateways}
            or not all(type(w) is int and 0 <= w <= 100 for w in policy["weights"].values())):
        raise ValueError("stale or incomplete request policy")
    nodes = {}
    for node in gateways:
        prefix = {"47": "p47", "115": "secondary", "120": "wrq"}.get(node.id, node.id)
        try:
            values = measure(read(directory / f"{prefix}-load.json"), now)
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            # Missing telemetry is a per-node withdrawal, not an idle node.
            values = {"at": 0, "limit": 0, "active": 0, "txKbps": 0}
        nodes[node.id] = dict(values, weight=policy["weights"][node.id], budgetKbps=node.plannedMbps * 1000)
    return {"fleet": inventory.revision, "at": now, "nodes": nodes}


def publish(path, value):
    # A complete, local atomic replacement only. The caller owns the private
    # directory; this program never transfers it to an ECS or manages units.
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            json.dump(value, f, allow_nan=False, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, default=CONTROL / "fleet.json")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--include-p47", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)
    route = commands.add_parser("routes")
    route.add_argument("--local", default="")
    route.add_argument("--network", type=Path)
    state = commands.add_parser("state")
    state.add_argument("--policy", type=Path, required=True)
    state.add_argument("--metrics", type=Path, required=True)
    args = parser.parse_args()
    inventory = load(args.inventory)
    if args.command == "routes":
        result = routes(inventory, args.local, args.include_p47, read(args.network) if args.network else None)
    else:
        result = project(inventory, read(args.policy), args.metrics, time.time_ns() // 1_000_000, args.include_p47)
    publish(args.output, result)


if __name__ == "__main__":
    main()
