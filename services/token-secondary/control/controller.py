#!/usr/bin/env python3
"""LOCKED, local-only preview API for the token secondary candidate.

The HTTP service deliberately has no AliDNS SDK import, credential path, or
write backend. The mockable coordinator below is unreachable from HTTP and is
present only to exercise a future, separately authorized write design.
"""

from __future__ import annotations

import contextlib
import dataclasses
import fcntl
import hashlib
import http.server
import json
import math
import os
import pathlib
import re
import socket
import socketserver
import sqlite3
import stat
import struct
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from typing import Any, Protocol

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from fleet import FLEET

SOCKET_PATH = "/run/token-secondary-control/control.sock"
SNAPSHOT_PATH = "/run/uptime-traffic/status.json"
PRIMARY_ADDRESS = "198.51.100.11"
MAX_SNAPSHOT_AGE_MS = 5 * 60 * 1000
MAX_FUTURE_SKEW_MS = 30 * 1000
MAX_SNAPSHOT_BYTES = 64 * 1024
MAX_REQUEST_BYTES = 4 * 1024
_PERCENT_TOLERANCE = 1e-6
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._:-]{16,128}$")


class SnapshotFailure(Exception):
    """A fixed-tag, non-sensitive snapshot validation failure."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_json_constant(_: str) -> None:
    raise ValueError("non-standard JSON constant")


def _read_json_file(path: pathlib.Path) -> dict[str, Any]:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise SnapshotFailure("snapshot_unavailable") from exc
    try:
        metadata = os.fstat(fd)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_SNAPSHOT_BYTES:
            raise SnapshotFailure("snapshot_invalid")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(MAX_SNAPSHOT_BYTES + 1)
        if len(raw) > MAX_SNAPSHOT_BYTES:
            raise SnapshotFailure("snapshot_invalid")
        parsed = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
        if not isinstance(parsed, dict):
            raise SnapshotFailure("snapshot_invalid")
        return parsed
    except SnapshotFailure:
        raise
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise SnapshotFailure("snapshot_invalid") from exc
    finally:
        os.close(fd)


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    if not math.isfinite(result):
        return None
    return result


NODES = FLEET.ids
valid_weights = FLEET.valid_weights


def validate_snapshot(
    snapshot: Mapping[str, Any], now_ms: int | None = None, inventory=FLEET
) -> dict[str, Any]:
    """Return only the safe fields needed by status and preview."""
    now = time.time_ns() // 1_000_000 if now_ms is None else now_ms
    observed = snapshot.get("observedAt")
    if isinstance(observed, bool) or not isinstance(observed, int) or observed < 0:
        raise SnapshotFailure("snapshot_invalid")
    age = now - observed
    if age < -MAX_FUTURE_SKEW_MS:
        raise SnapshotFailure("snapshot_invalid")
    if age > MAX_SNAPSHOT_AGE_MS:
        raise SnapshotFailure("snapshot_stale")
    if snapshot.get("error") is not None:
        raise SnapshotFailure("snapshot_ambiguous")
    if snapshot.get("primary") != PRIMARY_ADDRESS:
        raise SnapshotFailure("snapshot_ambiguous")
    weighted = snapshot.get("weighted")
    primary_only = snapshot.get("primaryOnly")
    if any(key in snapshot for key in ("weights", "fleet", "shares", "wrqPercent")):
        weights = snapshot.get("weights")
        enabled = snapshot.get("enabled")
        if (snapshot.get("fleet") != inventory.revision or weighted is not True or snapshot.get("ttl") != 600
                or not inventory.valid_weights(weights) or not inventory.valid_weights(snapshot.get("shares"))
                or snapshot["shares"] != weights or primary_only is not (weights["47"] == 100)
                or type(enabled) is not dict or enabled.keys() != weights.keys()
                or any(enabled[k] is not (weights[k] > 0) for k in weights)):
            raise SnapshotFailure("snapshot_ambiguous")
        return {"observedAt": observed, "weighted": True, "primaryOnly": primary_only,
                "fleet": inventory.revision, "weights": weights}
    secondary_enabled = snapshot.get("secondaryEnabled")
    if not all(type(value) is bool for value in (weighted, primary_only, secondary_enabled)):
        raise SnapshotFailure("snapshot_ambiguous")
    primary_percent = _number(snapshot.get("primaryPercent"))
    secondary_percent = _number(snapshot.get("secondaryPercent"))
    if primary_percent is None or secondary_percent is None:
        raise SnapshotFailure("snapshot_ambiguous")
    if not (0 <= primary_percent <= 100 and 0 <= secondary_percent <= 100):
        raise SnapshotFailure("snapshot_ambiguous")
    if abs(primary_percent + secondary_percent - 100) > _PERCENT_TOLERANCE:
        raise SnapshotFailure("snapshot_ambiguous")
    secondary_is_active = secondary_percent > _PERCENT_TOLERANCE
    if secondary_enabled != secondary_is_active or primary_only == secondary_is_active:
        raise SnapshotFailure("snapshot_ambiguous")
    return {
        "observedAt": observed,
        "weighted": weighted,
        "primaryOnly": primary_only,
        "primaryPercent": primary_percent,
        "secondaryPercent": secondary_percent,
    }


def load_snapshot(
    path: pathlib.Path | str = SNAPSHOT_PATH, now_ms: int | None = None, inventory=FLEET
) -> dict[str, Any]:
    try:
        snapshot = _read_json_file(pathlib.Path(path))
    except SnapshotFailure:
        raise
    return validate_snapshot(snapshot, now_ms, inventory)


def _status_payload(snapshot_path: pathlib.Path | str, now_ms: int | None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "locked": True,
        "reason": "acceptance_required",
        "snapshotAvailable": False,
    }
    try:
        current = load_snapshot(snapshot_path, now_ms)
    except SnapshotFailure as exc:
        payload["snapshotReason"] = exc.reason
        return payload
    payload.update(current, snapshotAvailable=True)
    return payload


def _parse_preview_body(raw: bytes, inventory) -> tuple[Any, Any]:
    if not raw or len(raw) > MAX_REQUEST_BYTES:
        raise ValueError("invalid body size")
    value = json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_unique_object,
        parse_constant=_reject_json_constant,
    )
    if isinstance(value, dict) and set(value) == {"expected", "target", "fleet"}:
        if value["fleet"] != inventory.revision:
            raise SnapshotFailure("state_changed")
        if not inventory.valid_weights(value["expected"]) or not inventory.valid_weights(value["target"]):
            raise ValueError("invalid allocation")
        return value["target"], value["expected"]
    if not isinstance(value, dict) or set(value) != {"secondaryPercent", "expected"}:
        raise ValueError("invalid shape")
    secondary = value["secondaryPercent"]
    expected = value["expected"]
    if type(secondary) is not int or not 0 <= secondary <= 100:
        raise ValueError("invalid target")
    if type(expected) is not int or not 0 <= expected <= 100:
        raise ValueError("invalid expected value")
    return secondary, expected


def preview_response(
    raw: bytes,
    snapshot_path: pathlib.Path | str = SNAPSHOT_PATH,
    now_ms: int | None = None,
    inventory=FLEET,
) -> tuple[int, dict[str, Any]]:
    try:
        target, expected = _parse_preview_body(raw, inventory)
    except SnapshotFailure:
        return 409, {"locked": True, "reason": "state_changed"}
    except (UnicodeError, ValueError, json.JSONDecodeError):
        return 400, {"locked": True, "reason": "invalid_request"}
    try:
        current = load_snapshot(snapshot_path, now_ms, inventory)
    except SnapshotFailure as exc:
        status_code = 409 if exc.reason == "snapshot_stale" else 503
        return status_code, {"locked": True, "reason": exc.reason}
    if "weights" in current or isinstance(expected, dict):
        if current.get("weights") != expected:
            return 409, {"locked": True, "reason": "state_changed"}
        return 200, {"locked": True, "reason": "acceptance_required",
                     "target": target, "expected": expected, "fleet": inventory.revision}
    observed_percent = current["secondaryPercent"]
    integer_percent = round(observed_percent)
    if abs(observed_percent - integer_percent) > _PERCENT_TOLERANCE:
        return 409, {"locked": True, "reason": "state_unrepresentable"}
    if integer_percent != expected:
        return 409, {"locked": True, "reason": "state_changed"}
    return 200, {
        "locked": True,
        "reason": "acceptance_required",
        "primaryPercent": 100 - target,
        "secondaryPercent": target,
        "expected": expected,
    }


def apply_response() -> tuple[int, dict[str, Any]]:
    """The active HTTP contract has no write path, permanently in this build."""
    return 423, {"locked": True, "reason": "acceptance_required"}


class RequestHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "TokenSecondaryControl"
    sys_version = ""

    def setup(self) -> None:
        super().setup()
        try:
            credentials = self.request.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
            )
            _peer_pid, self.peer_uid, _peer_gid = struct.unpack("3i", credentials)
        except (OSError, AttributeError, struct.error):
            self.peer_uid = None

    def log_message(self, _format: str, *_args: Any) -> None:
        return

    def send_error(self, _code: int, message: str | None = None, explain: str | None = None) -> None:
        self._reply(400, {"locked": True, "reason": "invalid_request"})

    def _reply(self, status: int, payload: Mapping[str, Any]) -> None:
        body = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path != "/status":
            self._reply(404, {"locked": True, "reason": "not_found"})
            return
        if self.peer_uid != 65532:
            self._reply(403, {"locked": True, "reason": "forbidden"})
            return
        server = self.server
        assert isinstance(server, ActivatedUnixHTTPServer)
        self._reply(200, _status_payload(server.snapshot_path, None))

    def do_POST(self) -> None:
        if self.path == "/apply":
            status, payload = apply_response()
            self._reply(status, payload)
            return
        if self.path != "/preview":
            self._reply(404, {"locked": True, "reason": "not_found"})
            return
        if self.peer_uid != 65532:
            self._reply(403, {"locked": True, "reason": "forbidden"})
            return
        lengths = self.headers.get_all("Content-Length", [])
        transfer_encoding = self.headers.get_all("Transfer-Encoding", [])
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if transfer_encoding or len(lengths) != 1 or content_type != "application/json":
            self._reply(400, {"locked": True, "reason": "invalid_request"})
            return
        raw_length = lengths[0].strip()
        if not raw_length.isdecimal():
            self._reply(400, {"locked": True, "reason": "invalid_request"})
            return
        length = int(raw_length)
        if not 1 <= length <= MAX_REQUEST_BYTES:
            self._reply(400, {"locked": True, "reason": "invalid_request"})
            return
        try:
            raw = self.rfile.read(length)
        except OSError:
            self._reply(400, {"locked": True, "reason": "invalid_request"})
            return
        if len(raw) != length:
            self._reply(400, {"locked": True, "reason": "invalid_request"})
            return
        server = self.server
        assert isinstance(server, ActivatedUnixHTTPServer)
        status, payload = preview_response(raw, server.snapshot_path)
        self._reply(status, payload)


class ActivatedUnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    block_on_close = True
    request_queue_size = 16

    def __init__(self, activated_socket: socket.socket, snapshot_path: str = SNAPSHOT_PATH) -> None:
        self.socket = activated_socket
        self.server_address = SOCKET_PATH
        self.RequestHandlerClass = RequestHandler
        self.snapshot_path = pathlib.Path(snapshot_path)
        socketserver.BaseServer.__init__(self, self.server_address, RequestHandler)

    def server_bind(self) -> None:
        return

    def server_activate(self) -> None:
        return

    def get_request(self) -> tuple[socket.socket, str]:
        request, address = self.socket.accept()
        request.settimeout(10)
        return request, address


def activated_socket_from_systemd() -> socket.socket:
    if os.environ.get("LISTEN_PID") != str(os.getpid()) or os.environ.get("LISTEN_FDS") != "1":
        raise RuntimeError("one systemd socket is required")
    sock = socket.socket(family=socket.AF_UNIX, type=socket.SOCK_STREAM, fileno=3)
    if sock.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM:
        sock.close()
        raise RuntimeError("unexpected socket type")
    if not sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN):
        sock.close()
        raise RuntimeError("socket is not listening")
    if not isinstance(sock.getsockname(), str):
        sock.close()
        raise RuntimeError("socket is not Unix-domain")
    return sock


# The following coordinator is deliberately not constructed or referenced by
# RequestHandler. It is a mockable design scaffold for later, separate approval.
@dataclasses.dataclass(frozen=True)
class ControlState:
    primary_enabled: bool
    secondary_enabled: bool
    primary_weight: int
    secondary_weight: int
    weighted: bool = True
    exact_records_ready: bool = True

    def secondary_percent(self) -> int | None:
        if not self.weighted or not self.exact_records_ready:
            return None
        active: list[tuple[str, int]] = []
        if self.primary_enabled:
            if type(self.primary_weight) is not int or not 1 <= self.primary_weight <= 100:
                return None
            active.append(("primary", self.primary_weight))
        if self.secondary_enabled:
            if type(self.secondary_weight) is not int or not 1 <= self.secondary_weight <= 100:
                return None
            active.append(("secondary", self.secondary_weight))
        total = sum(weight for _, weight in active)
        if not total:
            return None
        secondary = sum(weight for role, weight in active if role == "secondary")
        value = 100 * secondary / total
        nearest = round(value)
        if abs(value - nearest) > _PERCENT_TOLERANCE:
            return None
        return int(nearest)


class AdjustmentBackend(Protocol):
    def read_state(self) -> ControlState: ...
    def set_enabled(self, role: str, enabled: bool) -> None: ...
    def set_weight(self, role: str, weight: int) -> None: ...


class ReplayLedger(Protocol):
    def serialized(self) -> Any: ...
    def consume_once(self, request_id: str) -> bool: ...


class SqliteReplayLedger:
    """Durable, process-serialized one-use request IDs for a future writer."""

    def __init__(self, database: pathlib.Path | str) -> None:
        self.database = pathlib.Path(database)
        self.lockfile = self.database.with_name(self.database.name + ".lock")

    def _check_private_parent(self) -> None:
        try:
            metadata = self.database.parent.lstat()
        except OSError as exc:
            raise RuntimeError("replay store unavailable") from exc
        if (
            not stat.S_ISDIR(metadata.st_mode)
            or metadata.st_uid != os.geteuid()
            or stat.S_IMODE(metadata.st_mode) & 0o077
        ):
            raise RuntimeError("replay store unavailable")

    def _open_private_file(self, path: pathlib.Path) -> int:
        self._check_private_parent()
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(path, flags, 0o600)
            metadata = os.fstat(fd)
        except OSError as exc:
            raise RuntimeError("replay store unavailable") from exc
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.geteuid()
            or stat.S_IMODE(metadata.st_mode) & 0o077
        ):
            os.close(fd)
            raise RuntimeError("replay store unavailable")
        return fd

    @contextlib.contextmanager
    def serialized(self) -> Iterator[None]:
        fd = self._open_private_file(self.lockfile)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def consume_once(self, request_id: str) -> bool:
        if not isinstance(request_id, str) or _REQUEST_ID.fullmatch(request_id) is None:
            return False
        fd = self._open_private_file(self.database)
        os.close(fd)
        digest = hashlib.sha256(request_id.encode("ascii")).hexdigest()
        with contextlib.closing(sqlite3.connect(self.database, timeout=10, isolation_level=None)) as connection:
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute(
                "CREATE TABLE IF NOT EXISTS consumed "
                "(request_hash TEXT PRIMARY KEY, consumed_at INTEGER NOT NULL)"
            )
            connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = connection.execute(
                    "INSERT OR IGNORE INTO consumed(request_hash, consumed_at) VALUES (?, ?)",
                    (digest, time.time_ns() // 1_000_000),
                )
                accepted = cursor.rowcount == 1
                connection.commit()
                return accepted
            except Exception:
                connection.rollback()
                raise


@dataclasses.dataclass(frozen=True)
class AdjustmentResult:
    code: str
    secondary_percent: int | None = None


class AdjustmentCoordinator:
    """Serialized CAS and recovery logic; never used by the locked HTTP API."""

    def __init__(self, backend: AdjustmentBackend, ledger: ReplayLedger) -> None:
        self.backend = backend
        self.ledger = ledger
        self._thread_lock = threading.Lock()

    @staticmethod
    def _integer(value: Any) -> bool:
        return type(value) is int and 0 <= value <= 100

    def apply(self, secondary_percent: int, expected: int, request_id: str) -> AdjustmentResult:
        if not self._integer(secondary_percent) or not self._integer(expected):
            return AdjustmentResult("invalid_request")
        if not isinstance(request_id, str) or _REQUEST_ID.fullmatch(request_id) is None:
            return AdjustmentResult("invalid_request")
        with self._thread_lock, self.ledger.serialized():
            if not self.ledger.consume_once(request_id):
                return AdjustmentResult("replayed")
            try:
                state = self.backend.read_state()
            except Exception:
                return AdjustmentResult("state_unavailable")
            current = state.secondary_percent()
            if current is None:
                return AdjustmentResult("precondition_failed")
            if current != expected:
                return AdjustmentResult("state_changed", current)
            if current == secondary_percent:
                return AdjustmentResult("already_at_target", current)
            try:
                self._write_target(secondary_percent, state)
                observed = self.backend.read_state()
                actual = observed.secondary_percent()
                if actual != secondary_percent:
                    raise RuntimeError("readback mismatch")
                return AdjustmentResult("applied", actual)
            except Exception:
                # An SDK timeout may mean the write succeeded. Always read back
                # before deciding whether to recover or declare uncertainty.
                try:
                    observed = self.backend.read_state()
                    actual = observed.secondary_percent()
                    if actual == secondary_percent:
                        return AdjustmentResult("applied_confirmed_by_readback", actual)
                except Exception:
                    pass
                return self._recover_primary()

    def _write_target(self, target: int, state: ControlState) -> None:
        if not state.primary_enabled:
            self.backend.set_enabled("primary", True)
            self._confirm_enabled("primary")
        if state.secondary_enabled:
            self.backend.set_enabled("secondary", False)
        primary_weight = 100 - target if 0 < target < 100 else 100
        self.backend.set_weight("primary", primary_weight)
        if target == 0:
            return
        self.backend.set_weight("secondary", target)
        self.backend.set_enabled("secondary", True)
        if target == 100:
            self._confirm_enabled("secondary")
            self.backend.set_enabled("primary", False)

    def _confirm_enabled(self, role: str) -> None:
        observed = self.backend.read_state()
        enabled = observed.primary_enabled if role == "primary" else observed.secondary_enabled
        if not enabled or observed.secondary_percent() is None:
            raise RuntimeError("replacement destination not confirmed")

    def _recover_primary(self) -> AdjustmentResult:
        # A failed activation or lost response is not proof that the other
        # destination can be taken out of service.
        try:
            self.backend.set_enabled("primary", True)
        except Exception:
            pass
        try:
            self._confirm_enabled("primary")
        except Exception:
            return AdjustmentResult("failed_recovery_unverified")
        for operation in (
            lambda: self.backend.set_enabled("secondary", False),
            lambda: self.backend.set_weight("primary", 100),
        ):
            try:
                operation()
            except Exception:
                continue
        try:
            recovered = self.backend.read_state()
            if (
                recovered.exact_records_ready
                and recovered.weighted
                and recovered.primary_enabled
                and not recovered.secondary_enabled
                and recovered.primary_weight == 100
                and recovered.secondary_percent() == 0
            ):
                return AdjustmentResult("failed_recovered_primary", 0)
        except Exception:
            pass
        return AdjustmentResult("failed_recovery_unverified")


class MockBackend:
    """Thread-safe test backend with one-shot before/after failure injection."""

    def __init__(
        self,
        state: ControlState,
        *,
        fail_before: set[str] | None = None,
        fail_after: set[str] | None = None,
        fail_read_calls: set[int] | None = None,
    ) -> None:
        self.state = state
        self.fail_before = set(fail_before or ())
        self.fail_after = set(fail_after or ())
        self.fail_read_calls = set(fail_read_calls or ())
        self.read_calls = 0
        self.calls: list[str] = []
        self._lock = threading.Lock()

    def _run(self, name: str, operation: Callable[[], None]) -> None:
        with self._lock:
            self.calls.append(name)
            if name in self.fail_before:
                self.fail_before.remove(name)
                raise RuntimeError("mock failure")
            operation()
            if name in self.fail_after:
                self.fail_after.remove(name)
                raise RuntimeError("mock response lost")

    def read_state(self) -> ControlState:
        with self._lock:
            self.read_calls += 1
            self.calls.append("read")
            if self.read_calls in self.fail_read_calls:
                raise RuntimeError("mock readback failure")
            return dataclasses.replace(self.state)

    def set_enabled(self, role: str, enabled: bool) -> None:
        if role not in {"primary", "secondary"}:
            raise ValueError("unknown role")
        attr = "primary_enabled" if role == "primary" else "secondary_enabled"
        name = ("enable_" if enabled else "disable_") + role
        self._run(name, lambda: setattr(self, "state", dataclasses.replace(self.state, **{attr: enabled})))

    def set_weight(self, role: str, weight: int) -> None:
        if role not in {"primary", "secondary"} or type(weight) is not int or not 1 <= weight <= 100:
            raise ValueError("invalid mock weight")
        attr = "primary_weight" if role == "primary" else "secondary_weight"
        self._run("weight_" + role, lambda: setattr(self, "state", dataclasses.replace(self.state, **{attr: weight})))


def main() -> None:
    activated = activated_socket_from_systemd()
    server = ActivatedUnixHTTPServer(activated)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
