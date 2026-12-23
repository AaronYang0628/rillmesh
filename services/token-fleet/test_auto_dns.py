"""Isolated policy tests. Neither SSH nor provider sockets are used."""
from dataclasses import asdict
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto_dns as a
from fleet import Fleet


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "state"
        self.now = 1800000000000
        self.inv = Fleet([asdict(n) for n in a.FLEET.nodes if n.id in ("47", "115", "120")])
        self.w = {"47": 40, "115": 30, "120": 30}
        self.good = {k: (.2, False, True, True) for k in self.w}
        self.calls = []
        self.timeout = False
        self.start = self.enterContext(patch.object(a, "clock", side_effect=lambda: self.now))
        self.snap = self.enterContext(patch.object(a, "snapshot", side_effect=lambda *args: (self.now, self.w)))
        self.auto = a.Auto(self.inv, self.file, self.call)
        self.assertFalse(self.auto.mode()[1]["enabled"])
        self.assertEqual(self.auto.mode(dict(enabled=True, fleet=self.inv.revision, revision=1))[0], 200)

    def call(self, path, body=None):
        if path == "/status":
            return 200, dict(enabled=True, fleet=self.inv.revision)
        self.assertEqual(path, "/apply")
        self.assertEqual(body["expected"], self.w)
        self.assertTrue(self.inv.valid_weights(body["target"]))
        self.calls.append(body)
        if self.timeout:
            raise TimeoutError()
        self.w = body["target"]
        return 200, {"weights": self.w}

    def steps(self, count, failed=()):
        for _ in range(count):
            self.now += 60000
            self.auto.evaluate({k: k not in failed for k in self.w}, self.good, self.now)

    def test_failure_recovery_and_persisted_audit(self):
        self.steps(2, ["115"])
        self.assertFalse(self.calls)
        self.steps(1, ["115"])
        self.assertEqual(self.w["115"], 0)
        self.assertEqual(self.auto.view()["paused"], ["115"])
        self.steps(9)
        self.assertEqual(len(self.calls), 1)
        self.steps(1)
        self.assertEqual(self.w["115"], 5)
        self.steps(100)
        self.assertEqual(self.w, {"47": 40, "115": 30, "120": 30})
        self.assertFalse(self.auto.view()["paused"])
        self.assertEqual(a.Auto(self.inv, self.file, self.call).view(), self.auto.view())
        self.assertEqual(len({b["requestId"] for b in self.calls}), 7)

    def test_normal_load_and_takeover(self):
        self.good["115"] = (.96, True, True, True)
        self.steps(20)
        self.assertFalse(self.calls)
        self.steps(1)
        self.assertEqual(self.w, {"47": 40, "115": 25, "120": 35})
        self.steps(19)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.auto.mode(dict(enabled=False, fleet=self.inv.revision, revision=1))[0], 409)
        self.assertEqual(self.auto.mode(dict(enabled=False))[0], 200)
        self.steps(30)
        self.assertEqual(len(self.calls), 1)

    def test_loss_of_control_and_unattributed_state(self):
        self.steps(4, ["47"])
        self.steps(5, ["115", "120"])
        self.assertFalse(self.calls)
        self.w = {"47": 70, "115": 0, "120": 30}
        self.steps(1)
        self.assertFalse(self.auto.view()["enabled"])
        self.assertFalse(self.calls)

    def test_ambiguous_commit_never_replayed(self):
        self.timeout = True
        self.steps(5, ["120"])
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.auto.view()["enabled"])
        saved = json.loads(self.file.read_bytes())
        saved.update(enabled=True, pending=True)
        self.file.write_text(json.dumps(saved))
        self.assertFalse(a.Auto(self.inv, self.file, self.call).view()["enabled"])

    def test_respect_paused_and_recovery_entry_at_scale(self):
        for count in (4, 10):
            weights = {"47": 40, "115": 30, "120": 30, "e04": 0}
            for i in range(5, count+1):
                weights[f"e{i:02}"] = 5
                weights["47"] -= 5
            d = dict(weights=weights, debts={}, since=0)
            stats = {k: (.1, False, True, True) for k in weights}
            stats["115"] = (.95, True, True, True)
            streak = dict.fromkeys(weights, 6)
            _, target, _ = a.decide(d, stats, streak, self.now)
            self.assertEqual(target["e04"], 0)
            self.assertEqual(target["47"], weights["47"])
            self.assertEqual(sum(target.values()), 100)
            streak["115"] = -3
            _, target, debt = a.decide(d, stats, streak, self.now)
            self.assertEqual(target["115"], 0)
            self.assertEqual(target["e04"], 0)
            self.assertEqual(sum(debt["115"].values()), 30)

    def test_transient_spike_does_not_trigger(self):
        rows = [dict(at=self.now-j*10000, available=800, cpu=10, limit=24, active=1,
                     failures=0, originFailures=0, rejected=0, originRejected=0, upstream=0,
                     invalid=0, tx=2.9 if j < 12 else .2) for j in reversed(range(120))]
        sample = dict(at=self.now, totals=dict(originLimit=24, originActive=2), history=rows,
                      pressure=0, total=1000, edge=dict(current=20, max=100))
        self.assertFalse(a.pressure(sample, 3, self.now)[1])
        for r in rows[-18:]:
            r["active"] = 23
        self.assertTrue(a.pressure(sample, 3, self.now)[1])
        sample["totals"]["originLimit"] = 12
        with self.assertRaises(ValueError):
            a.pressure(sample, 3, self.now)
