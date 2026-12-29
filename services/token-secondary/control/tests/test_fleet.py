"""End-to-end control tests: no configured SSH destination, SDK or live sockets."""
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SERVICES = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(SERVICES / folder) for folder in ("token-fleet", "uptime-traffic", "token-secondary/control")]
import alidns_adapter as adapter
import controller
from fleet import Fleet, load
import prepare
import status
from test_alidns_adapter import BASE, FakeCloud, MODELS, START, body


def expanded(count=10):
    rows = [asdict(n) for n in BASE.nodes]
    for index in range(4, count + 1):
        rows.append(dict(id=f"e{index:02}", address=f"203.0.113.{index}", mode="relay",
                         mbps=3, plannedMbps=3, recordId=str(3000000 + index)))
    return Fleet(rows)


class FleetContract(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = controller.SqliteReplayLedger(self.root / "ledger.sqlite3")

    def writer(self, cloud, down=()):
        return adapter.Publisher(adapter.AliDNSBackend(cloud, MODELS, cloud.inventory), self.ledger,
                                 lambda k: k not in down, lambda: True)

    def test_scale_three_to_ten_preview_then_release_and_pause(self):
        for count in range(3, 11):
            with self.subTest(nodes=count):
                inv = expanded(count)
                start = {**dict.fromkeys(inv.ids, 0), **START}
                cloud = FakeCloud(start, inv)
                snap = status.build_snapshot(list(cloud.rows.values()), 1000, inv)
                self.assertEqual(snap["weights"], start)
                self.assertNotIn(inv.records["47"][1], json.dumps([snap, inv.public()]))
                path = self.root / "status.json"
                self.assertTrue(status.write_snapshot(snap, path))
                target = dict.fromkeys(inv.ids, 10)
                if count == 3:
                    target.update({"47": 10, "115": 40, "120": 50})
                else:
                    target["47"] = 100 - (count - 1) * 10
                draft = dict(fleet=inv.revision, expected=start, target=target)
                code, reply = controller.preview_response(json.dumps(draft).encode(), path, 1001, inv)
                self.assertEqual(code, 200)
                self.assertEqual(reply["target"], target)
                self.assertTrue(reply["locked"])
                self.assertFalse(cloud.writes)
                writer = self.writer(cloud)
                self.assertEqual(writer.apply(body(target, start, inv)), (200, {"weights": target}))
                self.assertEqual(cloud.states[-1], target)
                for step in cloud.states:
                    self.assertGreaterEqual(sum(step.values()), 100)
                    for node in inv.ids:
                        self.assertLessEqual(step[node] * 100, max(start[node], target[node]) * sum(step.values()))
                only = {**dict.fromkeys(inv.ids, 0), "47": 100}
                self.assertEqual(self.writer(cloud, inv.ids[1:]).apply(body(only, target, inv))[0], 200)
                self.assertEqual(cloud.states[-1], only)
                self.assertFalse(any(key == "47" and attr == "status" for key, attr, _ in cloud.writes))

    def test_bound_to_revision_not_just_keys(self):
        inv = expanded()
        rows = [asdict(n) for n in inv.nodes]
        rows[-1]["recordId"] = "7000000"
        replacement = Fleet(rows)
        equal = dict.fromkeys(inv.ids, 10)
        target = {**equal, "47": 20, "e10": 0}
        cloud = FakeCloud(equal, replacement)
        snapshot = status.build_snapshot(list(cloud.rows.values()), 1000, replacement)
        with self.assertRaises(controller.SnapshotFailure):
            controller.validate_snapshot(snapshot, 1000, inv)
        self.assertEqual(self.writer(cloud).apply(body(target, equal, inv))[0], 409)
        self.assertFalse(cloud.reads)
        self.assertNotIn("weights", status.build_snapshot(list(cloud.rows.values()), 1000, inv))
        for patch in ({"enabled": {}}, {"shares": {**equal, "e10": False}}, {"weights": target}):
            with self.assertRaises(controller.SnapshotFailure):
                controller.validate_snapshot({**snapshot, **patch}, 1000, replacement)

    def test_partial_changes_recover_previous_allocation_or_stop_on_drift(self):
        inv = expanded()
        start = dict.fromkeys(inv.ids, 10)
        target = {**start, "e04": 0, "e05": 0, "e08": 20, "e10": 20}
        for failure in (2, 3, 4):
            cloud = FakeCloud(start, inv)
            cloud.fail_before.add(failure)
            self.assertEqual(self.writer(cloud).apply(body(target, start, inv)), (502, {"error": "previous_restored"}))
            self.assertEqual(cloud.states[-1], start)
            self.assertTrue(all(s["47"] == 10 for s in cloud.states))
        cloud = FakeCloud(start, inv)
        cloud.before_read = lambda i: setattr(cloud.rows["120"], "weight", 11) if i == 4 else None
        self.assertEqual(self.writer(cloud).apply(body(target, start, inv))[0], 409)
        self.assertEqual(len(cloud.writes), 1)
        cloud = FakeCloud(start, inv)
        cloud.fail_before.add(4)
        self.assertEqual(self.writer(cloud, ["e04"]).apply(body(target, start, inv))[1]["error"], "recovery_unverified")
        self.assertTrue(all(s["47"] == 10 for s in cloud.states))

    def test_partial_recovery_obeys_operator_lock(self):
        inv = expanded()
        start = dict.fromkeys(inv.ids, 10)
        target = {**start, "e04": 0, "e05": 20}
        cloud = FakeCloud(start, inv)
        writer = self.writer(cloud)
        writer.gate = lambda: not cloud.writes
        self.assertEqual(writer.apply(body(target, start, inv))[1]["error"], "recovery_unverified")
        self.assertEqual(len(cloud.writes), 1)

    def test_registry_bounds_and_staged_nodes(self):
        inv = expanded(3)
        staged = prepare.stage(inv, "e04", "203.0.113.4")
        self.assertFalse(staged.public()["nodes"][-1]["dns"])
        self.assertTrue(staged.valid_weights(START))
        self.assertFalse(staged.valid_weights({**START, "e04": 0}))
        for change in ({"id": "e04"}, {"address": inv.records["47"][0]}, {"address": "127.0.0.1"},
                       {"recordId": inv.records["115"][1]}, {"id": "../"}, {"plannedMbps": 4}, {"mbps": True}):
            with self.assertRaises(ValueError):
                Fleet([*(asdict(n) for n in staged.nodes), {**asdict(staged.nodes[-1]), "id": "e05",
                                                            "address": "203.0.113.5", **change}])
        with self.assertRaises(ValueError):
            expanded(11)

    def test_seven_independent_preparations_render_without_connections_or_keys(self):
        inv = expanded(3)
        for i in range(4, 11):
            slot = f"e{i:02}"
            inv = prepare.stage(inv, slot, f"203.0.113.{i}")
            dest = self.root / slot
            args = (inv, slot, f"edge-{slot}-demo", f"host-{i}", "SHA256:" + "A"*43, "10.222.0.7", dest)
            prepare.render(*args)
            self.assertEqual(load(dest / "fleet.json").revision, inv.revision)
            self.assertEqual(inv.ids, ("47", "115", "120"))
            with self.assertRaises(FileExistsError):
                prepare.render(*args)
            base = 21000 + 10*i
            self.assertIn(f"limit-{slot}.sock", (dest / f"origin-host/token-{slot}-limit.socket").read_text())
            self.assertIn(f"TOKEN_LIMIT_INSTANCE={slot}", (dest / f"origin-host/token-{slot}-origin.service").read_text())
            self.assertIn(f":{base+5}", (dest / "edge/edge.conf").read_text())
            self.assertIn(f", {base+2},", (dest / "origin-host/metrics/collect.py").read_text())
            self.assertIn(f"127.0.0.1:{base+1}", (dest / "origin-host/origin.conf").read_text())
            self.assertIn(f"edge-{slot}-demo", (dest / "origin-host/check-alias").read_text())
            for p in dest.rglob("*"):
                if not p.is_file() or p.name == "fleet.json":
                    continue
                text = p.read_text()
                self.assertNotRegex(text, r"PRIVATE KEY|ecs-wrq|token-wrq|edge-node2-demo|token-test|1985[125]|token-secondary-(?!control/)")
                if p.suffix == ".py":
                    compile(text, str(p), "exec")
                elif p.suffix == ".sh" or p.name == "check-alias":
                    subprocess.run(["bash", "-n", p], check=True)
            subprocess.run(["sha256sum", "--check", "--status", "SHA256SUMS"], cwd=dest, check=True)
