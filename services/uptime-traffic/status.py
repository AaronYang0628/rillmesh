#!/usr/bin/env python3
"""Publish a bounded, read-only AliDNS snapshot for token.gateway.invalid."""

from __future__ import annotations

import json
import os
import pathlib
import re
import shlex
import stat
import sys
import tempfile
import time
from collections.abc import Mapping
from typing import Any

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "token-secondary/control"))
from fleet import FLEET, allocation


DOMAIN = "gateway.invalid"
RECORD_NAME = "token"
PRIMARY = FLEET.records["47"][0]
CREDENTIAL_FILE = pathlib.Path("/home/meshoperator/.aliyun-keys")
OUTPUT_FILE = pathlib.Path("/run/uptime-traffic/status.json")
PAGE_SIZE = 500
MAX_PAGES = 100
_CREDENTIAL_NAMES = {"ACCESS_KEY_ID", "ACCESS_KEY_SECRET"}


class BridgeError(Exception):
    """An error represented only by a fixed, non-sensitive tag."""

    def __init__(self, tag: str) -> None:
        super().__init__(tag)
        self.tag = tag


def _field(item: Any, name: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        return item.get(name, default)
    return getattr(item, name, default)


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _unknown_snapshot(error: str, observed_at: int | None = None) -> dict[str, Any]:
    return {
        "observedAt": _now_ms() if observed_at is None else int(observed_at),
        "primary": PRIMARY,
        # False means exclusivity has not been proven; consult error and null fields.
        "primaryOnly": False,
        "weighted": None,
        "ttl": None,
        "secondaryEnabled": None,
        "primaryPercent": None,
        "secondaryPercent": None,
        "error": error,
    }


def _percentage(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(100.0 * numerator / denominator, 4)


def build_snapshot(records, observed_at=None, inventory=None):
    """Only registered, pinned entries can produce an actionable snapshot."""
    if inventory is None:
        inventory = FLEET
    snapshot = _unknown_snapshot("state_ambiguous", observed_at)
    snapshot["fleet"] = inventory.revision
    try:
        state = inventory.read(records)
    except (ValueError, TypeError, AttributeError):
        return snapshot
    effective = allocation(state)
    total = sum(effective.values())
    shares = {k: effective[k] if total == 100 else _percentage(effective[k], total) for k in inventory.ids}
    snapshot.update(error=None, weighted=True, ttl=600, primaryOnly=effective["47"] == total,
                    shares=shares, enabled={k: state[k].active for k in inventory.ids},
                    primaryPercent=shares["47"], secondaryPercent=shares["115"],
                    wrqPercent=shares["120"], secondaryEnabled=state["115"].active,
                    wrqEnabled=state["120"].active)
    if inventory.valid_weights(effective):
        snapshot["weights"] = effective
    return snapshot


def _read_access_keys() -> tuple[str, str]:
    """Read only the two AliDNS SDK key assignments in this SDK process."""
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(CREDENTIAL_FILE, flags)
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            metadata = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_uid != os.getuid()
                or stat.S_IMODE(metadata.st_mode) & 0o077
            ):
                raise BridgeError("credential_unavailable")

            values: dict[str, str] = {}
            assignment = re.compile(
                r"^(?:export\s+)?(ACCESS_KEY_ID|ACCESS_KEY_SECRET)\s*=\s*(.*)$"
            )
            for raw_line in stream:
                match = assignment.match(raw_line.strip())
                if match is None:
                    continue
                name, raw_value = match.groups()
                if name in values:
                    raise BridgeError("credential_unavailable")
                try:
                    parsed = shlex.split(raw_value, comments=True, posix=True)
                except ValueError as exc:
                    raise BridgeError("credential_unavailable") from exc
                if len(parsed) != 1 or not parsed[0]:
                    raise BridgeError("credential_unavailable")
                values[name] = parsed[0]
                if set(values) == _CREDENTIAL_NAMES:
                    break
    except BridgeError:
        raise
    except Exception as exc:
        raise BridgeError("credential_unavailable") from exc

    if set(values) != _CREDENTIAL_NAMES:
        raise BridgeError("credential_unavailable")
    return values["ACCESS_KEY_ID"], values["ACCESS_KEY_SECRET"]


def _api_error_tag(exc: Exception) -> str:
    code = str(
        getattr(exc, "code", "")
        or getattr(exc, "error_code", "")
        or ""
    ).lower()
    status = getattr(exc, "status_code", None) or getattr(exc, "statusCode", None)
    if status == 403 or any(
        item in code for item in ("accessdenied", "nopermission", "forbidden")
    ):
        return "permission_denied"
    if any(
        item in code
        for item in (
            "invalidaccesskey",
            "signaturedoesnotmatch",
            "invalidaccesskeysecret",
        )
    ):
        return "credential_unavailable"
    return "api_unavailable"


def read_exact_records(client: Any, request_type: Any) -> list[Any]:
    """Call only DescribeDomainRecords and return exact RR=token records."""
    records: list[Any] = []
    expected_total: int | None = None
    page_number = 1

    while page_number <= MAX_PAGES:
        request = request_type(
            domain_name=DOMAIN,
            rrkey_word=RECORD_NAME,
            page_number=page_number,
            page_size=PAGE_SIZE,
        )
        response = client.describe_domain_records(request)
        body = _field(response, "body")
        if body is None:
            raise BridgeError(_api_error_tag(ValueError()))

        try:
            total = int(_field(body, "total_count"))
        except (TypeError, ValueError, OverflowError) as exc:
            raise BridgeError("api_unavailable") from exc
        if total < 0 or (expected_total is not None and total != expected_total):
            raise BridgeError("state_ambiguous")
        expected_total = total

        domain_records = _field(body, "domain_records")
        batch = _field(domain_records, "record", []) if domain_records is not None else []
        if batch is None:
            batch = []
        elif not isinstance(batch, (list, tuple)):
            batch = [batch]
        if not batch and len(records) < total:
            raise BridgeError("api_unavailable")
        records.extend(batch)

        if len(records) >= total:
            break
        page_number += 1
    else:
        raise BridgeError("api_unavailable")

    if expected_total is None or len(records) != expected_total:
        raise BridgeError("api_unavailable")

    exact: list[Any] = []
    seen = set()
    for record in records:
        rr = _field(record, "rr")
        identity = _field(record, "record_id")
        if not isinstance(rr, str) or not isinstance(identity, str) or not identity or identity in seen:
            raise BridgeError("state_ambiguous")
        seen.add(identity)
        if str(rr).strip().lower() == RECORD_NAME:
            exact.append(record)
    return exact


def observe(client: Any, request_type: Any, observed_at: int | None = None) -> dict[str, Any]:
    timestamp = _now_ms() if observed_at is None else int(observed_at)
    try:
        return build_snapshot(read_exact_records(client, request_type), timestamp)
    except BridgeError as exc:
        return _unknown_snapshot(exc.tag, timestamp)
    except Exception as exc:
        return _unknown_snapshot(_api_error_tag(exc), timestamp)


def _sdk_client() -> tuple[Any, Any]:
    try:
        from alibabacloud_alidns20150109 import models
        from alibabacloud_alidns20150109.client import Client
        from alibabacloud_tea_openapi.models import Config
    except Exception as exc:
        raise BridgeError("sdk_unavailable") from exc

    access_key_id, access_key_secret = _read_access_keys()
    try:
        config = Config(
            access_key_id=access_key_id,
            access_key_secret=access_key_secret,
            endpoint="alidns.cn-example.aliyuncs.com",
            connect_timeout=4000,
            read_timeout=6000,
        )
        client = Client(config)
    except Exception as exc:
        raise BridgeError("sdk_unavailable") from exc
    return client, models.DescribeDomainRecordsRequest


def write_snapshot(snapshot: dict[str, Any], destination: pathlib.Path = OUTPUT_FILE) -> bool:
    """Atomically replace a world-readable, data-only JSON snapshot."""
    temporary_path: pathlib.Path | None = None
    try:
        destination.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(
            prefix=".status.json.",
            suffix=".tmp",
            dir=destination.parent,
        )
        temporary_path = pathlib.Path(temporary_name)
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(snapshot, separators=(",", ":"), ensure_ascii=True))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, destination)
        temporary_path = None
        directory_fd = os.open(destination.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        os.chmod(destination, 0o644)
        return True
    except Exception:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except Exception:
                pass
        # Never delete the previous atomic publication on a failed write.
        return False


def collect() -> dict[str, Any]:
    observed_at = _now_ms()
    try:
        client, request_type = _sdk_client()
        return observe(client, request_type, observed_at)
    except BridgeError as exc:
        return _unknown_snapshot(exc.tag, observed_at)
    except Exception:
        return _unknown_snapshot("sdk_unavailable", observed_at)


def refresh(destination: pathlib.Path) -> int:
    # An unavailable read says nothing about membership. Leave the previous
    # bytes (including observedAt) alone: each feed independently enforces
    # the 360 s ceiling, inventory revision, disabled nodes and drain policy.
    for attempt, delay in enumerate((0, 10, 20, 30), 1):
        if delay:
            time.sleep(delay)
        snapshot = collect()
        error = snapshot["error"]
        if error is None or error == "state_ambiguous":
            # An observed change or conflicting inventory is authoritative.
            if not write_snapshot(snapshot, destination):
                print("<3>snapshot publication failed", flush=True)
                return 1
            if error:
                print("<3>snapshot state_ambiguous: dispatch withdrawn", flush=True)
                return 1
            if attempt > 1:
                print(f"<5>snapshot recovered attempt={attempt}", flush=True)
            return 0
        print(f"<4>snapshot read failed reason={error} attempt={attempt}", flush=True)
    print("<3>snapshot retries exhausted; original freshness deadline applies", flush=True)
    return 1


def main() -> int:
    if not write_snapshot(FLEET.public(), OUTPUT_FILE.with_name("nodes.json")):
        print("<3>inventory publication failed", flush=True)
        return 1
    return refresh(OUTPUT_FILE)


if __name__ == "__main__":
    if len(sys.argv) != 1:
        sys.exit(1)
    sys.exit(main())
