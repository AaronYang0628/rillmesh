#!/usr/bin/env python3
"""Manual AliDNS control for registered token entry records."""
from __future__ import annotations

import http.client
import json
import logging
import os
from pathlib import Path
import re
import signal
import socket
import ssl
import stat
import sys
import threading
import time
import uuid

import controller
from fleet import FLEET, Record, allocation

SOCKET_PATH = "/run/token-secondary-control/rollout.sock"
ENABLE_PATH = Path("/etc/token-secondary-control/rollout-enabled")
STATE_DIR = Path("/var/lib/token-secondary-control")
ZONE = "gateway.invalid"
RR = "token"
HOST = f"{RR}.{ZONE}"
UUID4 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
LOG = logging.getLogger("token-secondary-rollout")


class Conflict(Exception):
    """The provider state no longer matches this transaction."""


def enabled(path=ENABLE_PATH, owner=0):
    try:
        directory = path.parent.lstat()
        if not stat.S_ISDIR(directory.st_mode) or directory.st_uid != owner or directory.st_mode & 0o022:
            return False
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
        try:
            meta = os.fstat(fd)
            return (stat.S_ISREG(meta.st_mode) and meta.st_uid == owner and not meta.st_mode & 0o022
                    and os.read(fd, 33) == b"enabled\n")
        finally:
            os.close(fd)
    except OSError:
        return False


def parse_request(raw, inventory=FLEET):
    if not 0 < len(raw) <= 1024:
        raise ValueError("size")
    body = json.loads(raw.decode("utf-8"), object_pairs_hook=controller._unique_object,
                      parse_constant=controller._reject_json_constant)
    if not isinstance(body, dict) or set(body) != {"expected", "target", "requestId", "fleet"}:
        raise ValueError("shape")
    if body["fleet"] != inventory.revision:
        raise Conflict()
    if not all(inventory.valid_weights(body[k]) for k in ("expected", "target")):
        raise ValueError("weights")
    if not isinstance(body["requestId"], str) or not UUID4.fullmatch(body["requestId"]):
        raise ValueError("requestId")
    return body["expected"], body["target"], body["requestId"]


def health(node, inventory=FLEET):
    conn = http.client.HTTPSConnection(HOST, timeout=4)
    try:
        with socket.create_connection((inventory.records[node][0], 443), timeout=4) as raw:
            conn.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=HOST)
            conn.request("GET", "/health", headers={"Accept": "application/json", "Connection": "close"})
            response = conn.getresponse()
            data = json.loads(response.read(4096)) if response.status == 200 else None
            return isinstance(data, dict) and data.get("status") == "ok"
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def plan(state, target, inventory=FLEET):
    """Return single-field mutations. Prepare paused nodes before enabling them.

    Raise all receiving weights before lowering donors. From a starting
    total of 100, the intermediate sum never drops below 100, so no node
    exceeds the larger of its initial and final share. Never pause 47.
    """
    if not inventory.valid_weights(target) or state.keys() != target.keys() or not state["47"].active:
        raise Conflict()
    increases, decreases = [], []
    for node in inventory.ids:
        old, new = state[node], target[node]
        if not new:
            if old.active:
                decreases.append((node, Record(False, old.weight)))
            continue
        if old.weight != new:
            steps = increases if not old.active or new > old.weight else decreases
            steps.append((node, Record(old.active, new)))
        if not old.active:
            increases.append((node, Record(True, new)))
    return increases + decreases


class AliDNSBackend:
    def __init__(self, client, models, inventory=FLEET):
        self.client = client
        self.models = models
        self.inventory = inventory

    def token_records(self):
        # Even with SearchMode=EXACT AliDNS may return other owner names.
        # Check the complete result set and scope by RR before checking IDs.
        total = None
        seen = set()
        rows = []
        for page in range(1, 101):
            req = self.models.DescribeDomainRecordsRequest(
                domain_name=ZONE, rrkey_word=RR, search_mode="EXACT", page_number=page, page_size=500)
            response = self.client.describe_domain_records(req).body
            batch = response.domain_records.record
            if total is None:
                total = response.total_count
            if (type(total) is not int or not len(self.inventory.ids) <= total <= 50000 or response.total_count != total
                    or not isinstance(batch, (list, tuple)) or not batch):
                raise Conflict()
            for record in batch:
                if (not isinstance(record.rr, str) or not isinstance(record.record_id, str)
                        or not record.record_id or record.record_id in seen):
                    raise Conflict()
                seen.add(record.record_id)
                if record.rr.strip().casefold() == RR:
                    rows.append(record)
            if len(seen) == total:
                return rows
            if len(seen) > total:
                raise Conflict()
        raise Conflict()

    def read(self):
        rows = self.token_records()
        try:
            return self.inventory.read(rows)
        except (ValueError, TypeError, AttributeError):
            raise Conflict() from None

    def change(self, node, old, new):
        record_id = self.inventory.records[node][1]
        if old.active != new.active:
            if node == "47" or old.weight != new.weight:
                raise Conflict()
            self.client.set_domain_record_status(self.models.SetDomainRecordStatusRequest(
                record_id=record_id, status="Enable" if new.active else "Disable"))
        else:
            self.client.update_dnsslbweight(self.models.UpdateDNSSLBWeightRequest(
                record_id=record_id, weight=new.weight))


def live_backend():
    from alibabacloud_alidns20150109 import models
    from alibabacloud_alidns20150109.client import Client
    from alibabacloud_tea_openapi.models import Config
    directory = Path(os.environ["CREDENTIALS_DIRECTORY"])
    if not directory.is_absolute():
        raise ValueError("credential path")
    key = controller._read_json_file(directory / "alidns.json")
    if (set(key) != {"access_key_id", "access_key_secret"} or
            not all(isinstance(v, str) and v for v in key.values())):
        raise ValueError("credential shape")
    config = Config(**key, endpoint="alidns.cn-example.aliyuncs.com", protocol="https",
                    connect_timeout=3000, read_timeout=5000, user_agent="token-secondary-rollout/2")
    return AliDNSBackend(Client(config), models)


class Publisher:
    """Serialize the entire sequence, including uncertain-write readback."""
    def __init__(self, backend, ledger, probe=None, gate=enabled):
        self.backend = backend
        self.inventory = backend.inventory
        self.ledger = ledger
        self.probe = probe or (lambda node: health(node, self.inventory))
        self.gate = gate
        self.lock = threading.Lock()

    def step(self, state, node, new):
        if self.backend.read() != state:
            raise Conflict()
        if not self.gate():
            raise RuntimeError("operator lock")
        desired = {**state, node: new}
        try:
            self.backend.change(node, state[node], new)
        except Exception:
            # A lost HTTP response does not mean the change failed. Do not
            # replay an ambiguous write: only provider readback counts.
            pass
        actual = self.backend.read()
        if actual == desired:
            return actual
        if actual != state:
            raise Conflict()
        raise RuntimeError("change not observed")

    def transact(self, expected, target, request_id):
        if not self.gate():
            return 423, "disabled"
        if not self.ledger.consume_once(request_id):
            return 409, "request_replayed"
        start = self.backend.read()
        if allocation(start) != expected:
            raise Conflict()
        if target == expected:
            return 200, "already_at_target"
        # A rollback must work even when the entries losing traffic are down.
        for node in self.inventory.ids:
            if (node == "47" or target[node] > expected[node]) and not self.probe(node):
                return 409, "health_check_failed"
        state = start
        pending = state
        try:
            for node, new in plan(start, target, self.inventory):
                if not self.gate():
                    raise RuntimeError("operator lock")
                pending = {**state, node: new}
                state = self.step(state, node, new)
            if allocation(state) != target:
                raise RuntimeError("incomplete transition")
            return 200, "applied"
        except Conflict:
            # Never overwrite another console user's changes with recovery.
            raise
        except Exception:
            pass
        try:
            actual = self.backend.read()
            if actual not in (state, pending):
                raise Conflict()
            if allocation(actual) == target:
                return 200, "applied_confirmed_by_readback"
            if actual == start:
                return 503, "unchanged"
            # Do not overload the shared entry in response to a partial
            # write. Restore the previous shares only if all recipients
            # of the recovery traffic are healthy (including normalized
            # increases when the intermediate sum is greater than 100).
            current = allocation(actual)
            total = sum(current.values())
            for node in self.inventory.ids:
                if (node == "47" or expected[node] * total > current[node] * 100) and not self.probe(node):
                    return 503, "recovery_unverified"
            for node, new in plan(actual, expected, self.inventory):
                actual = self.step(actual, node, new)
            if allocation(actual) == expected:
                return 502, "previous_restored"
        except Conflict:
            raise
        except Exception:
            pass
        return 503, "recovery_unverified"

    def apply(self, raw):
        try:
            expected, target, request_id = parse_request(raw, self.inventory)
        except Conflict:
            return 409, {"error": "state_changed"}
        except (ValueError, RecursionError):
            return 400, {"error": "invalid_request"}
        try:
            with self.lock, self.ledger.serialized():
                code, result = self.transact(expected, target, request_id)
        except Conflict:
            code, result = 409, "state_changed"
        except Exception:
            code, result = 503, "state_unavailable"
        LOG.info("%s", json.dumps({"event": "rollout", "requestId": request_id, "fleet": self.inventory.revision,
            "expected": expected, "target": target, "result": result, "httpStatus": code,
            "at": time.time_ns() // 1_000_000}, separators=(",", ":")))
        return code, {"weights": target} if code == 200 else {"error": result}


class Handler(controller.RequestHandler):
    """Reuse kernel peer credentials, no-store replies and suppressed logs."""
    server_version = "TokenRollout"

    def handle_expect_100(self):
        self._reply(417, {"error": "invalid_request"})
        return False

    def do_GET(self):
        if self.peer_uid != 65532:
            return self._reply(403, {"error": "forbidden"})
        if self.path != "/status":
            return self._reply(404, {"error": "not_found"})
        inventory = self.server.publisher.inventory
        self._reply(200, {"enabled": enabled(), "nodes": list(inventory.ids), "fleet": inventory.revision})

    def do_POST(self):
        if self.peer_uid != 65532:
            return self._reply(403, {"error": "forbidden"})
        if self.path != "/apply":
            return self._reply(404, {"error": "not_found"})
        if not enabled():
            return self._reply(423, {"error": "disabled"})
        sizes = self.headers.get_all("Content-Length", [])
        if (self.headers.get_all("Transfer-Encoding") or len(sizes) != 1 or
                not re.fullmatch(r"[1-9][0-9]{0,3}", sizes[0]) or int(sizes[0]) > 1024 or
                self.headers.get_all("Content-Type", []) != ["application/json"]):
            return self._reply(400, {"error": "invalid_request"})
        raw = self.rfile.read(int(sizes[0]))
        if len(raw) != int(sizes[0]):
            return self._reply(400, {"error": "invalid_request"})
        self._reply(*self.server.publisher.apply(raw))


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    backend = live_backend()
    if sys.argv[1:] == ["--verify"]:
        values = allocation(backend.read())
        if not controller.valid_weights(values) or not all(health(n) for n in controller.NODES if values[n]):
            raise RuntimeError("not ready")
        print("Read-only preflight passed:", values, "TTL=600")
        return
    if sys.argv[1:]:
        raise SystemExit("unsupported arguments")
    activated = controller.activated_socket_from_systemd()
    if activated.getsockname() != SOCKET_PATH:
        raise RuntimeError("unexpected socket")
    parent = STATE_DIR.resolve(strict=True)
    if parent not in (STATE_DIR, Path("/var/lib/private/token-secondary-control")):
        raise RuntimeError("unexpected state directory")
    ledger = controller.SqliteReplayLedger(parent / "replay.sqlite3")
    with ledger.serialized():
        marker = str(uuid.uuid4())
        if not ledger.consume_once(marker) or ledger.consume_once(marker):
            raise RuntimeError("replay store unavailable")
    server = controller.ActivatedUnixHTTPServer(activated)
    server.daemon_threads = False
    server.RequestHandlerClass = Handler
    server.publisher = Publisher(backend, ledger)

    def shutdown(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    with server:
        server.serve_forever()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Do not include provider error payloads, requests or credential data.
        raise SystemExit("Token DNS control unavailable: " + type(exc).__name__) from None
