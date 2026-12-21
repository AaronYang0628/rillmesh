#!/usr/bin/env python3
"""Reserve monitor-only gateway slots. No network client, SSH, keys or DNS writes."""
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE if (HERE / "controller.py").exists() else HERE.parent / "token-secondary/control"))
import controller
from fleet import FLEET, Fleet, unique

SOCKET = "/run/token-secondary-control/members.sock"
STATE = Path("/var/lib/token-fleet-members/reservations.json")
SLOT = re.compile(r"e(?:0[4-9]|[1-9][0-9])")
ALIAS = re.compile(r"[A-Za-z0-9\u3400-\u9fff][A-Za-z0-9\u3400-\u9fff _().·-]{0,15}")
RESULTS = {
    "preflight": {"unbound", "identity", "environment", "ready", "expired"},
    "deploy": {"expired", "review", "unverified", "healthy"},
    "verify": {"unverified", "healthy"},
}
ACTIVE = {"queued", "running"}
LOCKED = ACTIVE | {"review", "unverified", "healthy"}


def now():
    return time.time_ns() // 1_000_000


def valid_aliases(aliases):
    if type(aliases) is not dict or len(aliases) > 10:
        return False
    seen = set()
    for key, name in aliases.items():
        if (not re.fullmatch(r"47|115|120|e(?:0[4-9]|[1-9][0-9])", key)
                or not isinstance(name, str) or not ALIAS.fullmatch(name) or name != name.strip()
                or name.lower() in seen or re.fullmatch(r"47|115|120|e[0-9]{2}|[0-9.]+\.[0-9.]+", name.lower())):
            return False
        seen.add(name.lower())
    return True


class Reservations:
    def __init__(self, path=STATE, inventory=FLEET):
        self.path = path
        self.inventory = inventory
        self.lock = threading.Lock()

    def load(self):
        if not os.path.lexists(self.path):
            return {"revision": 1, "next": 4, "pending": [], "aliases": {}}
        data = controller._read_json_file(self.path)
        data.setdefault("aliases", {})
        if (set(data) - {"jobs"} != {"revision", "next", "pending", "aliases"} or type(data["revision"]) is not int
                or not valid_aliases(data["aliases"])
                or not 1 <= data["revision"] < 2**53 or type(data["next"]) is not int
                or not 4 <= data["next"] <= 100 or not isinstance(data["pending"], list)):
            raise ValueError("invalid reservation store")
        for key, job in data.get("jobs", {}).items():
            if (not SLOT.fullmatch(key) or job["action"] not in RESULTS
                    or job["status"] not in RESULTS[job["action"]] | ACTIVE
                    or not re.fullmatch("[a-f0-9]{32}", job["token"])
                    or not re.fullmatch("[a-f0-9]{64}", job["fleet"])
                    or not re.fullmatch("(?:[a-f0-9]{64})?", job["plan"])
                    or type(job["at"]) is not int):
                raise ValueError("invalid job")
        return data

    def combined(self, data):
        # A separately installed, pinned entry supersedes a reservation
        # only when both its slot and address match.
        rows = [asdict(n) for n in self.inventory.nodes]
        installed = {n.id: n.address for n in self.inventory.nodes}
        seen = set()
        for entry in data["pending"]:
            if (set(entry) != {"id", "address", "mbps"} or not SLOT.fullmatch(entry["id"])
                    or entry["id"] in seen or int(entry["id"][1:]) >= data["next"]):
                raise ValueError("invalid slot")
            seen.add(entry["id"])
            if installed.get(entry["id"]) != entry["address"]:
                rows.append({**entry, "plannedMbps": entry["mbps"], "mode": "relay", "recordId": None})
        return Fleet(rows)

    def save(self, data):
        with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as f:
            tmp = Path(f.name)
            try:
                json.dump(data, f, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
                os.replace(tmp, self.path)
                d = os.open(self.path.parent, os.O_DIRECTORY)
                try:
                    os.fsync(d)
                finally:
                    os.close(d)
            finally:
                tmp.unlink(missing_ok=True)

    def submit(self, data, slot, action):
        jobs = data.setdefault("jobs", {})
        if (not any(n["id"] == slot for n in data["pending"])
                or any(j["status"] in ACTIVE for j in jobs.values())):
            return False
        old = jobs.get(slot, {})
        status = old.get("status")
        if action == "preflight":
            if status in LOCKED:
                return False
            plan = ""
        else:
            plan = old.get("plan")
            if not plan or old["fleet"] != self.inventory.revision:
                return False
            if action == "deploy" and (status != "ready" or not 0 <= now() - old["at"] < 600000):
                return False
            if action == "verify" and status not in ("healthy", "unverified", "review"):
                return False
        jobs[slot] = dict(action=action, status="queued", token=uuid.uuid4().hex,
                          at=now(), fleet=self.inventory.revision, plan=plan)
        return True

    def work(self, change):
        """Root-only handoff. Persist the claim before any external side effect."""
        with self.lock:
            data = self.load()
            self.combined(data)
            active = [(k, j) for k, j in data.get("jobs", {}).items() if j["status"] in ACTIVE]
            if not active:
                return (200, {}) if change == {"claim": True} else (409, {})
            key, job = active[0]
            row, = [n for n in data["pending"] if n["id"] == key]
            if len(active) != 1 or key in {n.id for n in self.inventory.nodes}:
                return 409, {}
            result = {}
            if change == {"claim": True}:
                if job["status"] != "queued":
                    return 200, {}
                if job["fleet"] != self.inventory.revision or not 0 <= now() - job["at"] <= 90000:
                    job["status"] = "unverified" if job["action"] == "verify" else "expired"
                else:
                    job["status"] = "running"
                    result = {**row, **job}
            else:
                if (set(change) != {"token", "status", "plan"} or job["status"] != "running"
                        or job["token"] != change["token"] or change["status"] not in RESULTS[job["action"]]
                        or not re.fullmatch("(?:[a-f0-9]{64})?", change["plan"])
                        or (change["status"] == "ready" and not change["plan"])
                        or (job["action"] != "preflight" and job["plan"] != change["plan"])):
                    return 409, {}
                job.update(change)
            job["at"] = now()
            data["revision"] += 1
            self.save(data)
            return 200, result

    def response(self, change=None):
        with self.lock:
            data = self.load()
            inventory = self.combined(data)
            installed = {n.id for n in self.inventory.nodes}
            # Persist the high-water mark even for slots installed out of band.
            # A later decommission must never resurrect a retired reservation.
            next_slot = max([data["next"], *(int(k[1:]) + 1 for k in installed if SLOT.fullmatch(k))])
            pending = [n for n in data["pending"] if n["id"] not in installed]
            jobs = data.get("jobs", {})
            for key in list(jobs):
                if key in installed:
                    if jobs[key]["status"] in ACTIVE:
                        raise ValueError("migration during onboarding")
                    del jobs[key]
            ids = {n.id for n in inventory.nodes}
            aliases = {k: v for k, v in data["aliases"].items() if k in ids}
            if pending != data["pending"] or next_slot != data["next"] or aliases != data["aliases"]:
                data.update(next=next_slot, pending=pending, aliases=aliases, revision=data["revision"] + 1)
                self.save(data)
            if change is not None:
                if not isinstance(change, dict) or type(change.get("revision")) is not int:
                    return 400, {}
                if change.get("fleet") != self.inventory.revision or change["revision"] != data["revision"]:
                    return 409, {}
                keys = set(change) - {"fleet", "revision", "action"}
                if change.get("action") == "add" and keys == {"address", "mbps"}:
                    if len(inventory.nodes) >= 10:
                        return 409, {}
                    slot = data["next"]
                    if slot > 99:
                        return 409, {}
                    data["next"] = slot + 1
                    data["pending"].append(dict(id=f"e{slot:02}", address=change["address"], mbps=change["mbps"]))
                elif change.get("action") == "cancel" and keys == {"id"}:
                    if jobs.get(change["id"], {}).get("status") in LOCKED:
                        return 409, {}
                    jobs.pop(change["id"], None)
                    before = len(data["pending"])
                    data["pending"] = [n for n in data["pending"] if n["id"] != change["id"]]
                    if before == len(data["pending"]):
                        return 409, {}
                    data["aliases"].pop(change["id"], None)
                elif change.get("action") in RESULTS and keys == {"id"} and isinstance(change["id"], str):
                    if not self.submit(data, change["id"], change["action"]):
                        return 409, {}
                elif change.get("action") == "rename" and keys == {"id", "alias"}:
                    key, name = change["id"], change["alias"]
                    if not isinstance(key, str) or key not in ids or not isinstance(name, str):
                        return 400, {}
                    if name:
                        data["aliases"][key] = name
                        if not valid_aliases(data["aliases"]):
                            return 400, {}
                    else:
                        data["aliases"].pop(key, None)
                else:
                    return 400, {}
                try:
                    self.combined(data)
                except (TypeError, ValueError):
                    return 400, {}
                data["revision"] += 1
                self.save(data)
                if self.load() != data:
                    raise RuntimeError("reservation readback")
            public = {}
            for key, j in data.get("jobs", {}).items():
                status = j["status"]
                if status == "ready" and (j["fleet"] != self.inventory.revision or not 0 <= now()-j["at"] < 600000):
                    status = "expired"
                public[key] = dict(action=j["action"], status=status, at=j["at"])
            return 200, {"fleet": self.inventory.revision, "revision": data["revision"],
                         "pending": data["pending"], "aliases": data["aliases"], "jobs": public}


class Handler(controller.RequestHandler):
    def handle_expect_100(self):
        self._reply(417, {})
        return False

    def handle_members(self):
        worker = self.path == "/work" and self.command == "POST"
        if self.peer_uid != (0 if worker else 65532):
            return self._reply(403, {})
        if not worker and self.path != "/members":
            return self._reply(404, {})
        change = None
        if self.command == "POST":
            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get_all("Transfer-Encoding") or len(lengths) != 1
                    or not re.fullmatch("[1-9][0-9]{0,2}", lengths[0])
                    or self.headers.get_all("Content-Type") != ["application/json"]):
                return self._reply(400, {})
            try:
                raw = self.rfile.read(int(lengths[0]))
                change = json.loads(raw, object_pairs_hook=unique)
                if not isinstance(change, dict) or len(raw) != int(lengths[0]):
                    return self._reply(400, {})
            except (ValueError, OSError, RecursionError):
                return self._reply(400, {})
        try:
            fn = self.server.reservations.work if worker else self.server.reservations.response
            result = fn(change)
        except Exception:
            result = 503, {}
        self._reply(*result)

    do_GET = do_POST = handle_members


if __name__ == "__main__":
    sock = controller.activated_socket_from_systemd()
    if sock.getsockname() != SOCKET:
        sys.exit("unexpected listener")
    with controller.ActivatedUnixHTTPServer(sock) as server:
        server.RequestHandlerClass = Handler
        server.reservations = Reservations()
        server.serve_forever()
