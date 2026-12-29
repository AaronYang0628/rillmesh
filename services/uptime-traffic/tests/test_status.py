from __future__ import annotations

import json
from dataclasses import asdict
import pathlib
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import status as bridge  # noqa: E402
from fleet import Fleet

BASE = Fleet([asdict(n) for n in bridge.FLEET.nodes if n.id in {"47", "115", "120"}])
SECONDARY, WRQ = BASE.records["115"][0], BASE.records["120"][0]
ADDRESSES = [BASE.records[k][0] for k in ("47", "115", "120")]


def record(
    *,
    rr: str = "token",
    record_type: str = "A",
    line: str | None = "default",
    value: str = bridge.PRIMARY,
    status: str = "ENABLE",
    ttl: int = 600,
    weight: int = 1,
    lba_status: bool = False,
) -> SimpleNamespace:
    return SimpleNamespace(
        rr=rr,
        domain_name="gateway.invalid",
        record_id=next((rid for ip, rid in bridge.FLEET.records.values() if ip == value), "999"),
        locked=False,
        type=record_type,
        line=line,
        value=value,
        status=status,
        ttl=ttl,
        weight=weight,
        lba_status=lba_status,
    )


class Request:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class FakeClient:
    def __init__(self, records):
        self.records = records
        self.calls = []

    def describe_domain_records(self, request):
        self.calls.append(request)
        matches = [
            item
            for item in self.records
            if request.rrkey_word.lower() in item.rr.lower()
        ]
        return SimpleNamespace(
            body=SimpleNamespace(
                total_count=len(matches),
                domain_records=SimpleNamespace(record=matches),
            )
        )


class FailingClient:
    def describe_domain_records(self, request):
        raise RuntimeError("unavailable")


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(bridge, "FLEET", BASE))

    def test_three_independent_weights_and_paused_entries(self):
        records = [record(value=ip, weight=w, lba_status=True)
                   for ip, w in zip(ADDRESSES, [60, 30, 10])]
        snapshot = bridge.build_snapshot(records[::-1], 123)
        self.assertEqual(snapshot["weights"], {"47": 60, "115": 30, "120": 10})
        self.assertEqual(snapshot["wrqPercent"], 10)
        records[1].status = "DISABLE"
        records[0].weight = 90
        self.assertEqual(bridge.build_snapshot(records)["weights"], {"47": 90, "115": 0, "120": 10})
        records[2].status = "DISABLE"
        records[0].weight = 100
        snapshot = bridge.build_snapshot(records)
        self.assertTrue(snapshot["primaryOnly"])
        self.assertEqual(snapshot["weights"], {"47": 100, "115": 0, "120": 0})

    def test_noncanonical_weights_read_only_and_conflicts_are_ambiguous(self):
        records = [record(value=ip, weight=w, lba_status=True)
                   for ip, w in zip(ADDRESSES, [70, 30, 10])]
        snapshot = bridge.build_snapshot(records)
        self.assertAlmostEqual(snapshot["wrqPercent"], 9.0909)
        self.assertNotIn("weights", snapshot)
        records[0].weight = 60
        records[2].locked = True
        self.assertNotIn("weights", bridge.build_snapshot(records))
        for extra in [records[2], record(value="192.0.2.1", status="DISABLE")]:
            self.assertEqual(bridge.build_snapshot(records+[extra])["error"], "state_ambiguous")

    def test_single_record_cannot_prove_primary_only_in_a_fleet(self):
        snapshot = bridge.build_snapshot([record(weight=100, lba_status=True)], observed_at=123)
        self.assertEqual(snapshot["error"], "state_ambiguous")
        self.assertFalse(snapshot["primaryOnly"])
        self.assertNotIn("weights", snapshot)

    def test_weighted_multiple_records_report_weighted_share(self):
        snapshot = bridge.build_snapshot(
            [
                record(weight=80, lba_status=True),
                record(value=SECONDARY, weight=20, lba_status=True),
                record(value=WRQ, status="DISABLE", lba_status=True),
            ],
            observed_at=124,
        )
        self.assertTrue(snapshot["weighted"])
        self.assertFalse(snapshot["primaryOnly"])
        self.assertTrue(snapshot["secondaryEnabled"])
        self.assertEqual(snapshot["primaryPercent"], 80.0)
        self.assertEqual(snapshot["secondaryPercent"], 20.0)
        self.assertIsNone(snapshot["error"])

    def test_missing_line_is_ambiguous(self):
        item = record()
        del item.line
        snapshot = bridge.build_snapshot([item], observed_at=130)
        self.assertFalse(snapshot["primaryOnly"])
        self.assertIsNone(snapshot["primaryPercent"])
        self.assertIsNone(snapshot["secondaryPercent"])
        self.assertEqual(snapshot["error"], "state_ambiguous")

    def test_non_default_line_is_ambiguous(self):
        snapshot = bridge.build_snapshot(
            [record(line="telecom")],
            observed_at=131,
        )
        self.assertFalse(snapshot["primaryOnly"])
        self.assertIsNone(snapshot["primaryPercent"])
        self.assertIsNone(snapshot["secondaryPercent"])
        self.assertEqual(snapshot["error"], "state_ambiguous")

    def test_weighted_records_from_different_lines_are_not_combined(self):
        snapshot = bridge.build_snapshot(
            [
                record(weight=80, lba_status=True),
                record(
                    line="telecom",
                    value=SECONDARY,
                    weight=20,
                    lba_status=True,
                ),
            ],
            observed_at=132,
        )
        self.assertIsNone(snapshot["weighted"])
        self.assertIsNone(snapshot["secondaryEnabled"])
        self.assertIsNone(snapshot["primaryPercent"])
        self.assertIsNone(snapshot["secondaryPercent"])
        self.assertEqual(snapshot["error"], "state_ambiguous")

    def test_unweighted_multiple_addresses_are_ambiguous(self):
        snapshot = bridge.build_snapshot(
            [
                record(lba_status=False),
                record(value=SECONDARY, lba_status=False),
                record(value=WRQ, lba_status=False),
            ],
            observed_at=133,
        )
        self.assertFalse(snapshot["weighted"])
        self.assertFalse(snapshot["primaryOnly"])
        self.assertIsNone(snapshot["secondaryEnabled"])
        self.assertIsNone(snapshot["primaryPercent"])
        self.assertIsNone(snapshot["secondaryPercent"])
        self.assertEqual(snapshot["error"], "state_ambiguous")

    def test_aaaa_prevents_primary_only_claim(self):
        snapshot = bridge.build_snapshot(
            [
                record(),
                record(
                    record_type="AAAA",
                    value="2001:db8::1",
                    lba_status=False,
                ),
            ],
            observed_at=125,
        )
        self.assertFalse(snapshot["primaryOnly"])
        self.assertIsNone(snapshot["weighted"])
        self.assertIsNone(snapshot["secondaryEnabled"])
        self.assertIsNone(snapshot["primaryPercent"])
        self.assertIsNone(snapshot["secondaryPercent"])
        self.assertEqual(snapshot["error"], "state_ambiguous")

    def test_unavailable_api_returns_unknown_without_exception_text(self):
        snapshot = bridge.observe(FailingClient(), Request, observed_at=126)
        self.assertEqual(snapshot["error"], "api_unavailable")
        self.assertFalse(snapshot["primaryOnly"])
        self.assertIsNone(snapshot["weighted"])
        self.assertIsNone(snapshot["ttl"])
        self.assertIsNone(snapshot["secondaryEnabled"])
        self.assertIsNone(snapshot["primaryPercent"])
        self.assertIsNone(snapshot["secondaryPercent"])

    def test_exact_rr_filter_ignores_fuzzy_keyword_matches(self):
        other = record(rr="token-old")
        other.record_id = "99887"
        client = FakeClient([other, *(record(value=ip, weight=n, lba_status=True)
                                      for ip, n in zip(ADDRESSES, [10, 40, 50]))])
        snapshot = bridge.observe(client, Request, observed_at=127)
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0].domain_name, "gateway.invalid")
        self.assertEqual(client.calls[0].rrkey_word, "token")
        self.assertFalse(snapshot["primaryOnly"])
        self.assertEqual(snapshot["weights"], {"47": 10, "115": 40, "120": 50})
        self.assertNotIn("recordId", json.dumps(snapshot))
        client.records[1].record_id = "99886"
        self.assertEqual(bridge.observe(client, Request)["error"], "state_ambiguous")

    def test_disabled_secondary_keeps_primary_at_one_hundred_percent(self):
        snapshot = bridge.build_snapshot(
            [
                record(weight=80, lba_status=True),
                record(value=WRQ, status="DISABLE", lba_status=True),
                record(
                    value=SECONDARY,
                    status="DISABLE",
                    weight=20,
                    lba_status=True,
                ),
            ],
            observed_at=128,
        )
        self.assertTrue(snapshot["primaryOnly"])
        self.assertFalse(snapshot["secondaryEnabled"])
        self.assertEqual(snapshot["primaryPercent"], 100.0)
        self.assertEqual(snapshot["secondaryPercent"], 0.0)

    def test_snapshot_file_is_atomic_json_with_mode_0644(self):
        snapshot = bridge.build_snapshot([record()], observed_at=129)
        with tempfile.TemporaryDirectory() as directory:
            target = pathlib.Path(directory) / "status.json"
            self.assertTrue(bridge.write_snapshot(snapshot, target))
            self.assertEqual(json.loads(target.read_text()), snapshot)
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)

    def test_read_outage_keeps_original_deadline_and_expires_in_live_feed(self):
        self.enterContext(patch.object(sys, "path", [str(ROOT.parent / "token-fleet"), *sys.path]))
        from slb_stream import enabled_nodes
        good = bridge.build_snapshot([record(value=ip, weight=w, lba_status=True,
            status="DISABLE" if ip == SECONDARY else "ENABLE")
            for ip, w in zip(ADDRESSES, [60, 10, 40])], observed_at=1000000)
        with tempfile.TemporaryDirectory() as d, patch.object(bridge.time, "sleep") as wait, \
                patch.object(bridge, "_sdk_client", return_value=(FailingClient(), Request)):
            path = pathlib.Path(d) / "status.json"
            self.assertTrue(bridge.write_snapshot(good, path))
            before = path.read_bytes()
            self.assertEqual(bridge.refresh(path), 1)
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual([c.args[0] for c in wait.call_args_list], [10, 20, 30])
            self.assertEqual(enabled_nodes(BASE, path.parent, 1360000), {"47", "120"})
            self.assertFalse(enabled_nodes(BASE, path.parent, 1360001))
            path.unlink()
            self.assertEqual(bridge.refresh(path), 1)
            self.assertFalse(path.exists())

    def test_recovery_replaces_cache_and_conflict_withdraws(self):
        good = bridge.build_snapshot([record(value=ip, weight=w, lba_status=True)
            for ip, w in zip(ADDRESSES, [50, 25, 25])], observed_at=1000)
        values = [bridge._unknown_snapshot("api_unavailable", 500), good,
                  bridge._unknown_snapshot("state_ambiguous", 2000)]
        with tempfile.TemporaryDirectory() as d, patch.object(bridge.time, "sleep"), \
                patch.object(bridge, "collect", side_effect=values):
            path = pathlib.Path(d) / "status.json"
            self.assertEqual(bridge.refresh(path), 0)
            self.assertEqual(json.loads(path.read_text()), good)
            with patch.object(bridge.os, "replace", side_effect=OSError):
                self.assertFalse(bridge.write_snapshot({}, path))
            self.assertEqual(json.loads(path.read_text()), good)
            self.assertEqual(bridge.refresh(path), 1)
            self.assertEqual(json.loads(path.read_text())["error"], "state_ambiguous")


if __name__ == "__main__":
    unittest.main()
