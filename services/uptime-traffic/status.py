#!/usr/bin/env python3
"""Publish a bounded, read-only AliDNS snapshot for token.72602.space."""

from __future__ import annotations

import ipaddress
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


DOMAIN = "72602.space"
RECORD_NAME = "token"
PRIMARY = "47.110.67.161"
SECONDARY = "115.29.224.174"
WRQ = "120.55.74.105"
ENTRIES = {"47": PRIMARY, "115": SECONDARY, "120": WRQ}
CREDENTIAL_FILE = pathlib.Path("/home/aaron/.aliyun-keys")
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


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    if number < 1:
        return None
    return number


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "yes", "1"}:
            return True
        if lowered in {"false", "no", "0"}:
            return False
    return None


def _record_status(value: Any) -> bool | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().upper()
    if normalized == "ENABLE":
        return True
    if normalized == "DISABLE":
        return False
    return None


def _ipv4(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return str(ipaddress.IPv4Address(value.strip()))
    except ipaddress.AddressValueError:
        return None


def _percentage(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(100.0 * numerator / denominator, 4)


def build_snapshot(records: list[Any], observed_at: int | None = None) -> dict[str, Any]:
    """Summarize exact owner-name records, failing closed on unresolved state."""
    snapshot = _unknown_snapshot("state_ambiguous", observed_at)
    if not records:
        return snapshot

    ttls = [_as_int(_field(record, "ttl")) for record in records]
    if all(ttl is not None for ttl in ttls) and len(set(ttls)) == 1:
        snapshot["ttl"] = ttls[0]

    record_names = [
        str(_field(record, "rr", "") or "").strip().lower()
        for record in records
    ]
    record_types = [
        str(_field(record, "type", "") or "").strip().upper()
        for record in records
    ]
    record_lines = [
        str(_field(record, "line", "") or "").strip().lower()
        for record in records
    ]
    if any(name != RECORD_NAME for name in record_names):
        return snapshot
    if any(line != "default" for line in record_lines):
        return snapshot
    if any(record_type != "A" for record_type in record_types):
        return snapshot

    rows: list[dict[str, Any]] = []
    for record in records:
        address = _ipv4(_field(record, "value"))
        enabled = _record_status(_field(record, "status"))
        lba_status = _as_bool(_field(record, "lba_status"))
        weight = _as_int(_field(record, "weight"))
        if address not in ENTRIES.values() or enabled is None or any(r["address"] == address for r in rows):
            return snapshot
        rows.append(
            {
                "address": address,
                "enabled": enabled,
                "lba_status": lba_status,
                "weight": weight,
            }
        )

    lba_values = [row["lba_status"] for row in rows]
    if all(value is not None for value in lba_values) and len(set(lba_values)) == 1:
        weighted: bool | None = lba_values[0]
    else:
        weighted = None
    snapshot["weighted"] = weighted

    secondary_rows = [row for row in rows if row["address"] == SECONDARY]
    if not secondary_rows:
        snapshot["secondaryEnabled"] = False
    elif weighted is False:
        snapshot["secondaryEnabled"] = any(row["enabled"] for row in secondary_rows)
    elif weighted is True:
        if any(row["weight"] is None for row in secondary_rows if row["enabled"]):
            snapshot["secondaryEnabled"] = None
        else:
            snapshot["secondaryEnabled"] = any(
                row["enabled"] and row["weight"] > 0 for row in secondary_rows
            )
    else:
        snapshot["secondaryEnabled"] = None

    if weighted is None:
        return snapshot

    enabled_rows = [row for row in rows if row["enabled"]]
    if weighted:
        if any(row["weight"] is None for row in enabled_rows):
            return snapshot
        enabled_rows = [row for row in enabled_rows if row["weight"] > 0]

    addresses = {row["address"] for row in enabled_rows}
    if not addresses:
        return snapshot
    snapshot["primaryOnly"] = addresses == {PRIMARY}
    if weighted:
        total_weight = sum(row["weight"] for row in enabled_rows)
        primary_weight = sum(
            row["weight"] for row in enabled_rows if row["address"] == PRIMARY
        )
        secondary_weight = sum(
            row["weight"] for row in enabled_rows if row["address"] == SECONDARY
        )
        primary_percent = _percentage(primary_weight, total_weight)
        secondary_percent = _percentage(secondary_weight, total_weight)
        if primary_percent is None or secondary_percent is None:
            return snapshot
        snapshot["primaryPercent"] = primary_percent
        snapshot["secondaryPercent"] = secondary_percent
        if any(row["address"] == WRQ for row in rows):
            effective = {r["address"]: r["weight"] for r in enabled_rows}
            snapshot["wrqPercent"] = _percentage(effective.get(WRQ, 0), total_weight)
            snapshot["wrqEnabled"] = WRQ in addresses
            # A fractional share or a missing/locked entry is observable, not
            # a writable state. Never expose record IDs to the observer.
            if (len(rows) == len(ENTRIES) and PRIMARY in addresses and total_weight == 100
                    and snapshot["ttl"] == 600 and all(_field(r, "locked") is False for r in records)
                    and all(r["weight"] is not None and r["weight"] <= 100 for r in rows)):
                snapshot["weights"] = {k: effective.get(ip, 0) for k, ip in ENTRIES.items()}
    elif addresses == {PRIMARY}:
        snapshot["primaryPercent"] = 100.0
        snapshot["secondaryPercent"] = 0.0
    elif addresses == {SECONDARY}:
        snapshot["primaryPercent"] = 0.0
        snapshot["secondaryPercent"] = 100.0
    else:
        # Multiple unweighted destinations do not imply a stable traffic share.
        return snapshot

    snapshot["error"] = None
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

    if expected_total is None or len(records) < expected_total:
        raise BridgeError("api_unavailable")

    exact: list[Any] = []
    for record in records:
        rr = _field(record, "rr")
        if rr is None:
            raise BridgeError("api_unavailable")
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
            endpoint="alidns.cn-hangzhou.aliyuncs.com",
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
        try:
            destination.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def main() -> int:
    observed_at = _now_ms()
    try:
        client, request_type = _sdk_client()
        snapshot = observe(client, request_type, observed_at)
    except BridgeError as exc:
        snapshot = _unknown_snapshot(exc.tag, observed_at)
    except Exception:
        snapshot = _unknown_snapshot("sdk_unavailable", observed_at)

    if not write_snapshot(snapshot):
        return 1
    return 0 if snapshot["error"] is None else 1


if __name__ == "__main__":
    if len(sys.argv) != 1:
        sys.exit(1)
    sys.exit(main())
