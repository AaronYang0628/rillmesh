#!/usr/bin/env python3
"""Generate a private removal proposal. Never delete a record, node or service."""
import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from prepare import Fleet, SERVICES, load
from fleet import unique


def proposal(inventory, slot, address, first, latest, sample, now):
    node, = [n for n in inventory.nodes if n.id == slot and n.address == address]
    if not re.fullmatch(r"e(?:0[4-9]|[1-9][0-9])", slot):
        raise ValueError("only dedicated expansion slots can be removed")
    for snapshot in (first, latest):
        weights = snapshot["weights"]
        if (snapshot["fleet"] != inventory.revision or snapshot["error"] is not None
                or snapshot["weighted"] is not True or snapshot["ttl"] != 600
                or not inventory.valid_weights(weights) or snapshot["shares"] != weights
                or snapshot["enabled"] != {k: v > 0 for k, v in weights.items()}
                or weights.get(slot, 0) or type(snapshot["observedAt"]) is not int):
            raise ValueError("need matching, paused provider snapshots")
    if not (0 <= now - latest["observedAt"] <= 180000
            and latest["observedAt"] - first["observedAt"] >= 600000):
        raise ValueError("need fresh readback and at least one TTL since pause")
    end = sample["at"]
    rows = sample["history"]
    if not (0 <= now - end <= 35000 and end >= latest["observedAt"]
            and rows and rows[-1]["at"] == end and rows[0]["at"] <= end - 600000
            and sample["tcp"] == sample["totals"]["originActive"] == 0
            and sample["totals"]["originLimit"] == rows[-1]["limit"]):
        raise ValueError("need fresh paired readings and no edge connections")
    for a, b in zip(rows, rows[1:]):
        if b["at"] <= a["at"] or (b["at"] > end - 600000 and b["at"] - a["at"] > 20000):
            raise ValueError("discontinuous sampling")
    if any(type(row[k]) is not int or row[k] != 0 for row in rows if row["at"] >= end - 600000
           for k in ("requests", "active", "rejected", "originRejected")):
        raise ValueError("slot not quiet for one TTL")
    return Fleet([asdict(n) for n in inventory.nodes if n.id != node.id])


def read(path):
    return json.loads(path.read_bytes(), object_pairs_hook=unique)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, default=SERVICES / "token-secondary/control/fleet.json")
    parser.add_argument("--slot", required=True, type=str, choices=[f"e{i:02}" for i in range(4, 100)], metavar="eNN")
    parser.add_argument("--address", required=True)
    parser.add_argument("--paused", type=Path, required=True, help="saved provider snapshot after pause")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    live = Path("/run/uptime-traffic")
    candidate = proposal(load(args.inventory), args.slot, args.address, read(args.paused),
                         read(live / "status.json"), read(live / f"{args.slot}-load.json"),
                         time.time_ns() // 1_000_000)
    with os.fdopen(os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        json.dump([asdict(n) for n in candidate.nodes], out, indent=2)
        out.write("\n")
    print(f"{args.slot}: proposal only; verify DNS record removal before installing {candidate.revision[:12]}")
