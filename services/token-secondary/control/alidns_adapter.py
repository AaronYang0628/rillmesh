#!/usr/bin/env python3
"""Restricted AliDNS control service for token secondary allocation changes.

The adapter owns only two existing DNS records and accepts a secondary
allocation from 0 through 99 percent. The existing controller's preview HTTP
service is intentionally not changed; this module has a separate socket and
systemd unit.
"""

from __future__ import annotations

import http.client
import http.server
import json
import logging
import os
import pathlib
import re
import signal
import socket
import socketserver
import ssl
import stat
import struct
import sys
import threading
import time
import uuid
from collections.abc import Mapping
from typing import Any, Protocol

import controller


SOCKET_PATH = "/run/token-secondary-control/rollout.sock"
ENABLE_PATH = pathlib.Path("/etc/token-secondary-control/rollout-enabled")
STATE_DIR = pathlib.Path("/var/lib/token-secondary-control")
CREDENTIAL_NAME = "alidns.json"
ZONE = "72602.space"
RR = "token"
SUBDOMAIN = "token.72602.space"
PRIMARY_ADDRESS = "47.110.67.161"
SECONDARY_ADDRESS = "115.29.224.174"
PRIMARY_RECORD_ID = "2084532536059148288"
SECONDARY_RECORD_ID = "2134504684118425600"
FIXED_RECORD_IDS = {
    "primary": PRIMARY_RECORD_ID,
    "secondary": SECONDARY_RECORD_ID,
}
REQUIRED_TTL = 600
AUTHORIZED_UID = 65532
MAX_BODY_BYTES = 1024
MAX_RECORD_PAGES = 100
MAX_RECORD_PAGE_SIZE = 500
_UUID4 = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
)
_LOG = logging.getLogger("token-secondary-rollout")


class AdapterFailure(Exception):
    """An internal fixed-tag failure. Its detail is never sent to a caller."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _reject_json_constant(_: str) -> None:
    raise ValueError("non-standard JSON constant")


def _parse_apply_body(raw: bytes) -> tuple[int, int, str]:
    if not raw or len(raw) > MAX_BODY_BYTES:
        raise ValueError("invalid size")
    payload = json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_unique_object,
        parse_constant=_reject_json_constant,
    )
    if not isinstance(payload, dict) or set(payload) != {
        "expected",
        "secondaryPercent",
        "requestId",
    }:
        raise ValueError("invalid shape")
    expected = payload["expected"]
    target = payload["secondaryPercent"]
    request_id = payload["requestId"]
    if (
        type(expected) is not int
        or not 0 <= expected <= 99
        or type(target) is not int
        or not 0 <= target <= 99
    ):
        raise ValueError("invalid percentage")
    if not isinstance(request_id, str) or _UUID4.fullmatch(request_id) is None:
        raise ValueError("invalid request id")
    parsed_id = uuid.UUID(request_id)
    if parsed_id.version != 4 or parsed_id.variant != uuid.RFC_4122:
        raise ValueError("invalid request id")
    return expected, target, request_id


class AdministratorEnableFile:
    """Read a root-controlled, opt-in file; absence or ambiguity means locked."""

    def __init__(
        self,
        path: pathlib.Path | str = ENABLE_PATH,
        *,
        root_uid: int = 0,
    ) -> None:
        self.path = pathlib.Path(path)
        self.root_uid = root_uid

    def enabled(self) -> bool:
        try:
            parent = self.path.parent.lstat()
            if (
                not stat.S_ISDIR(parent.st_mode)
                or parent.st_uid != self.root_uid
                or stat.S_IMODE(parent.st_mode) & 0o022
            ):
                return False
            flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(self.path, flags)
            try:
                metadata = os.fstat(fd)
                if (
                    not stat.S_ISREG(metadata.st_mode)
                    or metadata.st_uid != self.root_uid
                    or stat.S_IMODE(metadata.st_mode) & 0o022
                    or metadata.st_size > 32
                ):
                    return False
                raw = os.read(fd, 33)
            finally:
                os.close(fd)
        except OSError:
            return False
        return raw == b"enabled\n"


def _request_headers_valid(headers: Mapping[str, list[str]]) -> bool:
    content_types = headers.get("content-type", [])
    lengths = headers.get("content-length", [])
    transfer_encodings = headers.get("transfer-encoding", [])
    return (
        len(content_types) == 1
        and content_types[0].split(";", 1)[0].strip().lower() == "application/json"
        and len(lengths) == 1
        and lengths[0].strip().isdecimal()
        and 1 <= int(lengths[0].strip()) <= MAX_BODY_BYTES
        and not transfer_encodings
    )


def _reply(status: int, payload: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
    return status, dict(payload)


class RolloutApplication:
    """Dispatch the fixed local API after checking the kernel peer UID."""

    def __init__(self, enable_file: AdministratorEnableFile, coordinator: Any) -> None:
        self.enable_file = enable_file
        self.coordinator = coordinator

    def dispatch(
        self,
        method: str,
        path: str,
        peer_uid: int | None,
        headers: Mapping[str, list[str]] | None = None,
        body: bytes = b"",
    ) -> tuple[int, dict[str, Any]]:
        if peer_uid != AUTHORIZED_UID:
            return _reply(403, {"error": "forbidden"})
        if method == "GET" and path == "/status":
            return _reply(200, {"enabled": self.enable_file.enabled()})
        if method != "POST" or path != "/apply":
            return _reply(404, {"error": "not_found"})
        if not self.enable_file.enabled():
            return _reply(423, {"error": "disabled"})
        if headers is None or not _request_headers_valid(headers):
            return _reply(400, {"error": "invalid_request"})
        try:
            expected, target, request_id = _parse_apply_body(body)
        except (UnicodeError, ValueError, json.JSONDecodeError):
            return _reply(400, {"error": "invalid_request"})

        try:
            result = self.coordinator.apply(target, expected, request_id)
        except Exception:
            self._audit(request_id, expected, target, "adapter_unavailable", 503)
            return _reply(503, {"error": "state_unavailable"})

        code = result.code
        observed = result.secondary_percent
        if code in {"applied", "applied_confirmed_by_readback"} and observed == target:
            status = 200
            payload = {
                "secondaryPercent": target,
                "primaryPercent": 100 - target,
            }
        elif code == "already_at_target" and observed == target:
            status = 200
            payload = {
                "secondaryPercent": target,
                "primaryPercent": 100 - target,
            }
        elif code == "failed_recovered_primary" and target == 0 and observed == 0:
            # The target is verified after the coordinator's recovery path.
            status = 200
            payload = {"secondaryPercent": 0, "primaryPercent": 100}
        else:
            status, payload = self._failure_response(code)
        self._audit(request_id, expected, target, code, status)
        return _reply(status, payload)

    @staticmethod
    def _failure_response(code: str) -> tuple[int, dict[str, Any]]:
        mapping = {
            "invalid_request": (400, "invalid_request"),
            "replayed": (409, "request_replayed"),
            "state_changed": (409, "state_changed"),
            "already_at_target": (409, "state_changed"),
            "precondition_failed": (409, "precondition_failed"),
            "state_unavailable": (503, "state_unavailable"),
            "failed_recovered_primary": (502, "primary_restored"),
            "failed_recovery_unverified": (503, "recovery_unverified"),
        }
        status, error = mapping.get(code, (503, "state_unavailable"))
        return status, {"error": error}

    @staticmethod
    def _audit(
        request_id: str, expected: int, target: int, result: str, status: int
    ) -> None:
        event = {
            "event": "rollout",
            "requestId": request_id,
            "expected": expected,
            "secondaryPercent": target,
            "result": result,
            "httpStatus": status,
            "at": time.time_ns() // 1_000_000,
        }
        _LOG.info("%s", json.dumps(event, separators=(",", ":"), sort_keys=True))


class _RequestHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "TokenSecondaryRollout"
    sys_version = ""

    def setup(self) -> None:
        super().setup()
        try:
            raw = self.request.getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
            )
            _pid, self.peer_uid, _gid = struct.unpack("3i", raw)
        except (OSError, AttributeError, struct.error):
            self.peer_uid = None

    def log_message(self, _format: str, *_args: Any) -> None:
        return

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        status = code if 400 <= code <= 599 else 400
        self._send(status, {"error": "invalid_request"})

    def handle_expect_100(self) -> bool:
        self._send(417, {"error": "invalid_request"})
        return False

    def _send(self, status: int, payload: Mapping[str, Any]) -> None:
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

    def _dispatch(self) -> None:
        headers: dict[str, list[str]] = {}
        for name in ("Content-Type", "Content-Length", "Transfer-Encoding"):
            values = self.headers.get_all(name, [])
            if values:
                headers[name.lower()] = values

        raw = b""
        if (
            self.peer_uid == AUTHORIZED_UID
            and self.command == "POST"
            and self.path == "/apply"
        ):
            lengths = headers.get("content-length", [])
            if len(lengths) == 1 and lengths[0].strip().isdecimal():
                length = int(lengths[0].strip())
                if 1 <= length <= MAX_BODY_BYTES:
                    try:
                        raw = self.rfile.read(length)
                    except OSError:
                        raw = b""

        application = self.server.application
        status, payload = application.dispatch(
            self.command, self.path, self.peer_uid, headers, raw
        )
        self._send(status, payload)

    def do_GET(self) -> None:
        self._dispatch()

    def do_POST(self) -> None:
        self._dispatch()

    def do_PUT(self) -> None:
        self._dispatch()

    def do_DELETE(self) -> None:
        self._dispatch()


class ActivatedUnixHTTPServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = False
    block_on_close = True
    request_queue_size = 16

    def __init__(self, activated_socket: socket.socket, application: RolloutApplication) -> None:
        self.socket = activated_socket
        self.server_address = SOCKET_PATH
        self.application = application
        self.RequestHandlerClass = _RequestHandler
        socketserver.BaseServer.__init__(self, self.server_address, _RequestHandler)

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
    try:
        if (
            sock.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM
            or not sock.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
            or sock.getsockname() != SOCKET_PATH
        ):
            raise RuntimeError("unexpected systemd socket")
    except Exception:
        sock.close()
        raise
    return sock


class _RequestModels(Protocol):
    DescribeDomainRecordsRequest: Any
    SetDomainRecordStatusRequest: Any
    UpdateDNSSLBWeightRequest: Any


def _sdk_models() -> _RequestModels:
    try:
        from alibabacloud_alidns20150109 import models
    except ImportError as exc:
        raise AdapterFailure("sdk_unavailable") from exc
    return models


def _sdk_client_from_credential() -> Any:
    credential_dir = os.environ.get("CREDENTIALS_DIRECTORY")
    if not credential_dir or not pathlib.Path(credential_dir).is_absolute():
        raise AdapterFailure("credential_unavailable")
    credential_path = pathlib.Path(credential_dir) / CREDENTIAL_NAME
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(credential_path, flags)
        try:
            metadata = os.fstat(fd)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > 8192:
                raise AdapterFailure("credential_invalid")
            raw = os.read(fd, 8193)
        finally:
            os.close(fd)
        payload = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
    except AdapterFailure:
        raise
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        raise AdapterFailure("credential_invalid") from exc
    if not isinstance(payload, dict) or set(payload) != {
        "access_key_id",
        "access_key_secret",
    }:
        raise AdapterFailure("credential_invalid")
    access_key_id = payload["access_key_id"]
    access_key_secret = payload["access_key_secret"]
    if (
        not isinstance(access_key_id, str)
        or not access_key_id
        or not isinstance(access_key_secret, str)
        or not access_key_secret
    ):
        raise AdapterFailure("credential_invalid")
    try:
        from alibabacloud_alidns20150109.client import Client
        from alibabacloud_tea_openapi.models import Config

        config = Config(
            access_key_id=access_key_id,
            access_key_secret=access_key_secret,
            endpoint="alidns.cn-hangzhou.aliyuncs.com",
            protocol="https",
            connect_timeout=3000,
            read_timeout=5000,
            user_agent="token-secondary-rollout/1",
        )
        return Client(config)
    except Exception as exc:
        raise AdapterFailure("sdk_unavailable") from exc


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, server_name: str, timeout: float) -> None:
        super().__init__(host, port=443, timeout=timeout, context=ssl.create_default_context())
        self._verified_server_name = server_name

    def connect(self) -> None:
        raw = socket.create_connection((self.host, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(
                raw, server_hostname=self._verified_server_name
            )
        except Exception:
            raw.close()
            raise


class HealthProbe:
    """Fixed entry IP, production SNI and a positive JSON health response."""

    def __init__(self, address: str, timeout: float = 4.0) -> None:
        if address not in (PRIMARY_ADDRESS, SECONDARY_ADDRESS):
            raise ValueError("unsupported address")
        self.address = address
        self.timeout = timeout

    def __call__(self) -> bool:
        connection = _PinnedHTTPSConnection(
            self.address, SUBDOMAIN, self.timeout
        )
        try:
            connection.request(
                "GET",
                "/health",
                headers={
                    "Host": SUBDOMAIN,
                    "Accept": "application/json",
                    "Connection": "close",
                },
            )
            response = connection.getresponse()
            data = json.loads(response.read(4096)) if response.status == 200 else None
            return isinstance(data, dict) and data.get("status") == "ok"
        except (OSError, ValueError, http.client.HTTPException):
            return False
        finally:
            connection.close()


class AliDNSBackend:
    """Fixed-record adapter for the three required AliDNS API operations."""

    def __init__(
        self,
        client: Any,
        *,
        models: _RequestModels | None = None,
        primary_health: Any | None = None,
        secondary_health: Any | None = None,
    ) -> None:
        self.client = client
        self.models = models or _sdk_models()
        self.primary_health = primary_health or HealthProbe(PRIMARY_ADDRESS)
        self.secondary_health = secondary_health or HealthProbe(SECONDARY_ADDRESS)
        self._records_by_role = dict(FIXED_RECORD_IDS)
        self._expected_live: dict[str, tuple[str, int]] | None = None
        self._mutation_started = False

    def _request(self, name: str, **fields: Any) -> Any:
        request_type = getattr(self.models, name)
        return request_type(**fields)

    def _all_records(self) -> list[Any]:
        all_records: list[Any] = []
        total: int | None = None
        for page in range(1, MAX_RECORD_PAGES + 1):
            response = self.client.describe_domain_records(
                self._request(
                    "DescribeDomainRecordsRequest",
                    domain_name=ZONE,
                    rrkey_word=RR,
                    search_mode="EXACT",
                    page_number=page,
                    page_size=MAX_RECORD_PAGE_SIZE,
                )
            )
            body = getattr(response, "body", None)
            reported_total = getattr(body, "total_count", None)
            records_container = getattr(body, "domain_records", None)
            records = getattr(records_container, "record", None)
            if (
                type(reported_total) is not int
                or reported_total < 0
                or records is None
                or not isinstance(records, (list, tuple))
            ):
                raise AdapterFailure("record_read_invalid")
            if total is None:
                total = reported_total
                if total > MAX_RECORD_PAGES * MAX_RECORD_PAGE_SIZE:
                    raise AdapterFailure("record_read_too_large")
            elif total != reported_total:
                raise AdapterFailure("record_read_changed")
            all_records.extend(records)
            if len(all_records) == total:
                return all_records
            if len(all_records) > total or not records:
                raise AdapterFailure("record_read_invalid")
        raise AdapterFailure("record_read_too_large")

    def _fixed_records(self) -> tuple[Any, Any] | None:
        records = [
            record
            for record in self._all_records()
            if isinstance(getattr(record, "rr", None), str)
            and record.rr.casefold() == RR.casefold()
        ]
        if len(records) != 2:
            return None
        by_value: dict[str, Any] = {}
        ids: set[str] = set()
        for record in records:
            record_id = getattr(record, "record_id", None)
            value = getattr(record, "value", None)
            if value == PRIMARY_ADDRESS:
                expected_record_id = PRIMARY_RECORD_ID
            elif value == SECONDARY_ADDRESS:
                expected_record_id = SECONDARY_RECORD_ID
            else:
                expected_record_id = None
            if (
                getattr(record, "domain_name", None) != ZONE
                or getattr(record, "rr", None) != RR
                or getattr(record, "type", None) != "A"
                or getattr(record, "line", None) != "default"
                or getattr(record, "locked", None) is not False
                or getattr(record, "lba_status", None) is not True
                or type(getattr(record, "ttl", None)) is not int
                or record.ttl != REQUIRED_TTL
                or not isinstance(record_id, str)
                or record_id != expected_record_id
                or record_id in ids
                or value not in {PRIMARY_ADDRESS, SECONDARY_ADDRESS}
                or value in by_value
                or type(getattr(record, "weight", None)) is not int
                or not 1 <= record.weight <= 100
                or str(getattr(record, "status", "")).upper() not in {"ENABLE", "DISABLE"}
            ):
                return None
            record.status = record.status.capitalize()
            ids.add(record_id)
            by_value[value] = record
        if set(by_value) != {PRIMARY_ADDRESS, SECONDARY_ADDRESS}:
            return None
        return by_value[PRIMARY_ADDRESS], by_value[SECONDARY_ADDRESS]

    def _records_before_mutation(self) -> tuple[Any, Any]:
        records = self._fixed_records()
        if records is None:
            raise AdapterFailure("record_precondition_changed")
        if self._expected_live is not None:
            primary, secondary = records
            observed = {
                "primary": (primary.status, primary.weight),
                "secondary": (secondary.status, secondary.weight),
            }
            if observed != self._expected_live:
                raise AdapterFailure("state_changed")
        return records

    def refresh_expected_live(self) -> tuple[Any, Any]:
        """Set the next write's CAS snapshot from an immediate live read."""
        records = self._fixed_records()
        if records is None:
            raise AdapterFailure("record_precondition_changed")
        primary, secondary = records
        self._expected_live = {
            "primary": (primary.status, primary.weight),
            "secondary": (secondary.status, secondary.weight),
        }
        self._mutation_started = True
        return records

    def read_state(self) -> controller.ControlState:
        records = self._fixed_records()
        # _fixed_records verifies LbaStatus on both default-line A records.
        weighted = records is not None
        primary_healthy = False
        try:
            primary_healthy = bool(self.primary_health())
        except Exception:
            primary_healthy = False
        if records is None:
            return controller.ControlState(
                True, False, 1, 1, weighted=weighted, exact_records_ready=False
            )
        primary, secondary = records
        primary_enabled = primary.status == "Enable"
        secondary_enabled = secondary.status == "Enable"
        primary_weight = primary.weight
        secondary_weight = secondary.weight
        weights_valid = (
            type(primary_weight) is int
            and 1 <= primary_weight <= 100
            and type(secondary_weight) is int
            and 1 <= secondary_weight <= 99
        )
        canonical_state = (
            secondary_enabled and primary_weight + secondary_weight == 100
        ) or (not secondary_enabled and primary_weight == 100)
        state_shape_ok = primary_enabled and weights_valid and canonical_state
        ready = weighted and primary_healthy and state_shape_ok
        return controller.ControlState(
            primary_enabled=primary_enabled,
            secondary_enabled=secondary_enabled,
            primary_weight=primary_weight,
            secondary_weight=secondary_weight,
            weighted=weighted,
            exact_records_ready=ready,
        )

    def set_enabled(self, role: str, enabled: bool) -> None:
        if role not in {"primary", "secondary"} or type(enabled) is not bool:
            raise AdapterFailure("unsupported_status_change")
        if role == "primary" and not enabled:
            raise AdapterFailure("primary_disable_forbidden")
        primary, secondary = self._records_before_mutation()
        if not self.primary_health():
            raise AdapterFailure("primary_unhealthy")
        if role == "secondary":
            if not primary.status == "Enable":
                raise AdapterFailure("primary_not_enabled")
            if enabled and (
                secondary.status != "Disable"
                or primary.weight + secondary.weight != 100
            ):
                raise AdapterFailure("candidate_enable_precondition_failed")
        record_id = self._records_by_role.get(role)
        if not record_id:
            raise AdapterFailure("record_identity_unavailable")
        status = "Enable" if enabled else "Disable"
        if (primary if role == "primary" else secondary).status == status:
            return
        if self._expected_live is not None:
            self._mutation_started = True
        response = self.client.set_domain_record_status(
            self._request(
                "SetDomainRecordStatusRequest",
                record_id=record_id,
                status=status,
            ),
        )
        body = getattr(response, "body", None)
        if getattr(body, "record_id", None) != record_id or str(getattr(body, "status", "")).upper() != status.upper():
            raise AdapterFailure("status_write_unconfirmed")
        if self._expected_live is not None:
            self._expected_live[role] = (status, self._expected_live[role][1])

    def set_weight(self, role: str, weight: int) -> None:
        if (
            (role == "primary" and (type(weight) is not int or not 1 <= weight <= 100))
            or (role == "secondary" and (type(weight) is not int or not 1 <= weight <= 99))
            or role not in {"primary", "secondary"}
        ):
            raise AdapterFailure("unsupported_weight")
        primary, secondary = self._records_before_mutation()
        if not self.primary_health():
            raise AdapterFailure("primary_unhealthy")
        if primary.status != "Enable":
            raise AdapterFailure("weight_change_precondition_failed")
        if role == "primary" and weight == 100 and secondary.status != "Disable":
            raise AdapterFailure("primary_weight_100_requires_paused_secondary")
        record_id = self._records_by_role.get(role)
        if not record_id:
            raise AdapterFailure("record_identity_unavailable")
        current_weight = primary.weight if role == "primary" else secondary.weight
        if current_weight == weight:
            return
        if self._expected_live is not None:
            self._mutation_started = True
        response = self.client.update_dnsslbweight(
            self._request(
                "UpdateDNSSLBWeightRequest",
                record_id=record_id,
                weight=weight,
            )
        )
        body = getattr(response, "body", None)
        if getattr(body, "record_id", None) != record_id or getattr(body, "weight", None) != weight:
            raise AdapterFailure("weight_write_unconfirmed")
        if self._expected_live is not None:
            self._expected_live[role] = (self._expected_live[role][0], weight)

    def write_allocation(self, target: int, state: controller.ControlState) -> None:
        self._mutation_started = False
        if type(target) is not int or not 0 <= target <= 99:
            raise AdapterFailure("unsupported_target")
        current = state.secondary_percent()
        if current is None:
            raise AdapterFailure("state_not_representable")
        if target == current:
            return
        self._expected_live = {
            "primary": (
                "Enable" if state.primary_enabled else "Disable",
                state.primary_weight,
            ),
            "secondary": (
                "Enable" if state.secondary_enabled else "Disable",
                state.secondary_weight,
            ),
        }
        if target > current and not self.secondary_health():
            raise AdapterFailure("secondary_unhealthy")
        if target == 0:
            if state.secondary_enabled:
                self.set_enabled("secondary", False)
            self.set_weight("primary", 100)
            return
        primary_weight = 100 - target
        if not state.secondary_enabled:
            # Keep 115 paused while both positive weights are prepared.
            self.set_weight("primary", primary_weight)
            self.set_weight("secondary", target)
            self.set_enabled("secondary", True)
            return
        if target > current:
            # Lower the primary first; the effective secondary share moves up
            # monotonically and cannot pass the requested share.
            self.set_weight("primary", primary_weight)
            self.set_weight("secondary", target)
        else:
            # Lower the secondary first; the effective share moves down
            # monotonically and cannot pass the requested share.
            self.set_weight("secondary", target)
            self.set_weight("primary", primary_weight)


class MonotonicAdjustmentCoordinator(controller.AdjustmentCoordinator):
    """Reuse CAS/replay locking with an ordered two-weight DNS transition."""

    def _write_target(self, target: int, state: controller.ControlState) -> None:
        if not isinstance(self.backend, AliDNSBackend):
            raise AdapterFailure("backend_unavailable")
        self.backend.write_allocation(target, state)

    def _recover_primary(self) -> controller.AdjustmentResult:
        backend = self.backend
        if not isinstance(backend, AliDNSBackend):
            return controller.AdjustmentResult("failed_recovery_unverified")
        if not backend._mutation_started:
            return controller.AdjustmentResult("precondition_failed")
        try:
            records = backend.refresh_expected_live()
            if records[0].status != "Enable" and not backend.primary_health():
                return controller.AdjustmentResult("failed_recovery_unverified")
        except Exception:
            return controller.AdjustmentResult("failed_recovery_unverified")

        # Restore primary service before pausing the candidate. Refresh the
        # CAS snapshot after every ambiguous response before deciding whether
        # another fixed-record write is needed.
        for role, desired in (("primary", True), ("secondary", False)):
            try:
                records = backend.refresh_expected_live()
                current_record = records[0] if role == "primary" else records[1]
                if (current_record.status == "Enable") == desired:
                    continue
                backend.set_enabled(role, desired)
            except Exception:
                try:
                    records = backend.refresh_expected_live()
                    current_record = records[0] if role == "primary" else records[1]
                    if (current_record.status == "Enable") != desired:
                        return controller.AdjustmentResult(
                            "failed_recovery_unverified"
                        )
                except Exception:
                    return controller.AdjustmentResult("failed_recovery_unverified")

        try:
            records = backend.refresh_expected_live()
            if records[0].status != "Enable" or not backend.primary_health():
                return controller.AdjustmentResult("failed_recovery_unverified")
            if records[0].weight != 100:
                backend.set_weight("primary", 100)
        except Exception:
            try:
                records = backend.refresh_expected_live()
                if records[0].status != "Enable" or records[0].weight != 100:
                    return controller.AdjustmentResult(
                        "failed_recovery_unverified"
                    )
            except Exception:
                return controller.AdjustmentResult("failed_recovery_unverified")
        try:
            recovered = backend.read_state()
            if (
                recovered.weighted
                and recovered.exact_records_ready
                and recovered.primary_enabled
                and not recovered.secondary_enabled
                and recovered.primary_weight == 100
                and recovered.secondary_percent() == 0
            ):
                return controller.AdjustmentResult("failed_recovered_primary", 0)
        except Exception:
            pass
        return controller.AdjustmentResult("failed_recovery_unverified")


class LazyCoordinator:
    """Do not load the SDK credential until an enabled POST reaches the writer."""

    def __init__(self, builder: Any) -> None:
        self.builder = builder
        self._coordinator: controller.AdjustmentCoordinator | None = None
        self._lock = threading.Lock()

    def apply(self, secondary_percent: int, expected: int, request_id: str) -> controller.AdjustmentResult:
        with self._lock:
            if self._coordinator is None:
                self._coordinator = self.builder()
            coordinator = self._coordinator
        return coordinator.apply(secondary_percent, expected, request_id)


def _live_ledger() -> controller.SqliteReplayLedger:
    # DynamicUser gives the service a root-owned symlink, while the ledger
    # deliberately requires a real, private directory owned by this UID.
    parent = STATE_DIR.resolve(strict=True)
    if parent not in (STATE_DIR, pathlib.Path("/var/lib/private/token-secondary-control")):
        raise AdapterFailure("unexpected_state_directory")
    return controller.SqliteReplayLedger(parent / "replay.sqlite3")


def _build_live_coordinator() -> controller.AdjustmentCoordinator:
    backend = AliDNSBackend(_sdk_client_from_credential())
    ledger = _live_ledger()
    return MonotonicAdjustmentCoordinator(backend, ledger)


def main() -> None:
    if sys.argv[1:] == ["--verify"]:
        try:
            state = AliDNSBackend(_sdk_client_from_credential()).read_state()
            if state.secondary_percent() is None or not HealthProbe(SECONDARY_ADDRESS)():
                raise AdapterFailure("not_ready")
        except Exception:
            raise SystemExit("Dedicated AliDNS read or pinned entry check failed") from None
        print(f"Read-only preflight passed: 115={state.secondary_percent()}%, TTL=600")
        return
    if sys.argv[1:]:
        raise SystemExit("unsupported arguments")
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    activated = activated_socket_from_systemd()
    # Fail before reporting /status as ready if the actual systemd sandbox
    # cannot perform a durable replay check. No cloud action is involved.
    ledger = _live_ledger()
    with ledger.serialized():
        marker = str(uuid.uuid4())
        if not ledger.consume_once(marker) or ledger.consume_once(marker):
            raise SystemExit("Replay store check failed")
    application = RolloutApplication(
        AdministratorEnableFile(),
        LazyCoordinator(_build_live_coordinator),
    )
    server = ActivatedUnixHTTPServer(activated, application)

    def request_shutdown(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
