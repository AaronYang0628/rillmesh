"""Private node inventory. No cloud, SSH or runtime writes on import."""
from dataclasses import dataclass
import hashlib
import ipaddress
import json
from pathlib import Path
import re


@dataclass(frozen=True)
class Node:
    id: str
    address: str
    recordId: str | None
    mode: str
    mbps: int
    plannedMbps: int

    def __post_init__(self):
        if not re.fullmatch(r"47|115|120|e(?:0[4-9]|[1-9][0-9])", self.id):
            raise ValueError("invalid stable node id")
        if not isinstance(self.address, str):
            raise ValueError("expected IPv4 address")
        ip = ipaddress.IPv4Address(self.address)
        if not (ip in ipaddress.IPv4Network("198.51.100.0/24") or ip in ipaddress.IPv4Network("203.0.113.0/24")):
            raise ValueError("example profile accepts only TEST-NET-2 and TEST-NET-3")
        if self.recordId is not None and not re.fullmatch(r"[1-9][0-9]{0,23}", self.recordId):
            raise ValueError("invalid record ID")
        if self.mode not in ("relay", "passthrough") or (self.id != "47" and self.mode != "relay"):
            raise ValueError("invalid service mode")
        if not all(type(n) is int and 1 <= n <= 10000 for n in (self.plannedMbps, self.mbps)):
            raise ValueError("invalid bandwidth")
        if self.plannedMbps > self.mbps:
            raise ValueError("budget exceeds provisioned bandwidth")

    def public(self):
        return {"id": self.id, "mode": self.mode, "address": self.address,
                "mbps": self.mbps, "plannedMbps": self.plannedMbps, "dns": self.recordId is not None}


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


class Fleet:
    def __init__(self, rows):
        if type(rows) is not list or not 3 <= len(rows) <= 10:
            raise ValueError("expected 3–10 nodes")
        self.nodes = tuple(Node(**row) for row in rows)
        for key in ("id", "address", "recordId"):
            values = [getattr(n, key) for n in self.nodes if getattr(n, key) is not None]
            if len(values) != len(set(values)):
                raise ValueError("duplicate " + key)
        self.records = {n.id: (n.address, n.recordId) for n in self.nodes if n.recordId is not None}
        if (self.nodes[0].id != "47" or not {"47", "115", "120"} <= self.records.keys()
                or self.records["47"][0] != "198.51.100.11"):
            raise ValueError("missing established entry or wrong recovery address")
        self.ids = tuple(self.records)
        # Includes private record identities: reusing an IP with a new record
        # invalidates all open drafts, even if the percentages did not change.
        canonical = json.dumps(rows, sort_keys=True, separators=(",", ":"))
        self.revision = hashlib.sha256(canonical.encode()).hexdigest()

    def public(self):
        return {"revision": self.revision, "nodes": [n.public() for n in self.nodes]}

    def valid_weights(self, value):
        return (type(value) is dict and value.keys() == self.records.keys()
                and all(type(n) is int and 0 <= n <= 100 for n in value.values())
                and value["47"] > 0 and sum(value.values()) == 100)

    def read(self, rows):
        """Identity checks shared by the read-only collector and publisher."""
        if len(rows) != len(self.ids):
            raise ValueError("record count")
        by_pair = {pair: key for key, pair in self.records.items()}
        result = {}
        for row in rows:
            node = by_pair.get((row.value, row.record_id))
            status = str(row.status).upper()
            if (not node or node in result or row.domain_name != "gateway.invalid" or row.rr != "token"
                    or row.type != "A" or row.line != "default" or row.locked is not False
                    or row.lba_status is not True or type(row.ttl) is not int or row.ttl != 600
                    or status not in ("ENABLE", "DISABLE") or type(row.weight) is not int
                    or not 1 <= row.weight <= 100):
                raise ValueError("ambiguous record")
            result[node] = Record(status == "ENABLE", row.weight)
        if not result["47"].active:
            raise ValueError("recovery entry paused")
        return result


@dataclass(frozen=True)
class Record:
    active: bool
    weight: int


def allocation(state):
    return {node: record.weight if record.active else 0 for node, record in state.items()}


def load(path=Path(__file__).with_name("fleet.json")):
    if path.is_symlink() or path.stat().st_size > 16384:
        raise ValueError("invalid inventory")
    return Fleet(json.loads(path.read_bytes(), object_pairs_hook=unique))


FLEET = load()
