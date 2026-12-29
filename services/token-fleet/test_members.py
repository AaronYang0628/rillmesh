import concurrent.futures
from dataclasses import asdict
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from members import FLEET, Fleet, Reservations
from prepare import reserved
from retire import proposal


class Members(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "reservations.json"
        self.base = Fleet([asdict(n) for n in FLEET.nodes if n.id in ("47", "115", "120")])
        self.manager = Reservations(self.db, self.base)

    def send(self, revision, **kw):
        return self.manager.response(dict(fleet=self.base.revision, revision=revision, **kw))

    def add(self, revision, address="203.0.113.44"):
        return self.send(revision, action="add", address=address, mbps=3)

    def test_slot_lifecycle_and_cas(self):
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            codes = [result[0] for result in pool.map(self.add, (1, 1))]
        self.assertCountEqual(codes, [200, 409])
        self.manager = Reservations(self.db, self.base)
        code, data = self.manager.response()
        self.assertEqual(code, 200)
        self.assertEqual(data["pending"], [{"id": "e04", "address": "203.0.113.44", "mbps": 3}])
        self.assertEqual(self.add(2)[0], 400)
        for k in ("47", "115", "120", "e05"):
            self.assertEqual(self.send(2, action="cancel", id=k)[0], 409)
        self.assertFalse(self.send(2, action="cancel", id="e04")[1]["pending"])
        self.assertEqual(self.add(3)[1]["pending"][0]["id"], "e05")

    def test_no_alias_or_dns_injection_and_exact_promotion(self):
        for ip in ("127.0.0.1", "172.16.0.5", "224.0.0.1", self.base.records["47"][0], "localhost"):
            self.assertEqual(self.add(1, ip)[0], 400)
        self.assertEqual(self.send(1, action="add", address="203.0.113.44", mbps=3, alias="edge-node1-demo")[0], 400)
        self.assertEqual(self.send(1, action="add", address="203.0.113.44", mbps=True)[0], 400)
        data = self.add(1)[1]
        with self.assertRaises(ValueError):
            reserved(self.base, "e04", "203.0.113.45", data)
        staged = reserved(self.base, "e04", "203.0.113.44", data)
        self.assertEqual(staged.records, self.base.records)
        self.assertFalse(staged.public()["nodes"][-1]["dns"])
        promoted = Reservations(self.db, staged)
        self.assertFalse(promoted.response()[1]["pending"])
        self.assertEqual(promoted.response(dict(action="cancel", revision=2, id="e04", fleet=staged.revision))[0], 409)
        self.assertFalse(self.manager.response()[1]["pending"])
        self.assertEqual(self.add(3)[1]["pending"][0]["id"], "e05")

    def test_capacity_and_corrupt_store(self):
        for i in range(1, 8):
            self.assertEqual(self.add(i, f"203.0.113.{i}")[0], 200)
        self.assertEqual(self.add(8, "203.0.113.8")[0], 409)
        self.db.write_text('{"revision":1,"revision":2}')
        with self.assertRaises(Exception):
            self.add(1)
        self.assertEqual(self.db.read_text(), '{"revision":1,"revision":2}')

    def test_aliases_survive_promotion_and_cannot_change_node_identity(self):
        self.db.write_text('{"revision":1,"next":4,"pending":[]}')
        def rename(revision, key, name):
            return self.send(revision, action="rename", id=key, alias=name)
        for bad in ("115", "E04", "a\nb", "203.0.113.171", "x" * 17, " x", "<tag>", None):
            self.assertEqual(rename(1, "47", bad)[0], 400)
        self.assertEqual(rename(1, "e04", "备用")[0], 400)
        self.assertEqual(rename(1, "47", "示例区域 A")[0], 200)
        self.assertEqual(rename(1, "120", "东区")[0], 409)
        self.assertEqual(rename(2, "115", "示例区域 a")[0], 400)
        self.assertEqual(self.add(2)[0], 200)
        data = rename(3, "e04", "新节点")[1]
        self.assertEqual(data["fleet"], self.base.revision)
        staged = reserved(self.base, "e04", "203.0.113.44", data)
        self.assertEqual(staged.records, self.base.records)
        self.assertEqual(Reservations(self.db, staged).response()[1]["aliases"],
                         {"47": "示例区域 A", "e04": "新节点"})
        self.assertEqual(self.manager.response()[1]["aliases"], {"47": "示例区域 A"})
        self.assertEqual(rename(6, "47", "")[1]["aliases"], {})
        self.add(7)
        self.assertEqual(rename(8, "e05", "候选")[0], 200)
        self.assertEqual(self.send(9, action="cancel", id="e05")[1]["aliases"], {})

    def test_retire_only_a_quiet_paused_expansion_slot(self):
        entry = dict(id="e04", address="203.0.113.44", mbps=3, plannedMbps=3,
                     mode="relay", recordId="991")
        fleet = Fleet([*(asdict(n) for n in self.base.nodes), entry])
        weights = {"47": 40, "115": 30, "120": 30, "e04": 0}
        now = 1800000000000
        snap = dict(fleet=fleet.revision, error=None, weighted=True, ttl=600, observedAt=now - 10000,
                    weights=weights, shares=weights, enabled={k: v > 0 for k, v in weights.items()})
        first = dict(snap, observedAt=now - 620000)
        history = [dict(at=now - i * 10000, requests=0, active=0, limit=24, rejected=0, originRejected=0)
                   for i in range(60, -1, -1)]
        sample = dict(at=now, tcp=0, totals=dict(originActive=0, originLimit=24), history=history)
        def remove(before=first, after=snap, stats=sample, slot="e04", address=entry["address"]):
            return proposal(fleet, slot, address, before, after, stats, now)
        self.assertEqual(remove().revision, self.base.revision)
        for kw in (dict(before=snap), dict(after=dict(snap, fleet=self.base.revision)),
                   dict(stats=dict(sample, tcp=1)), dict(address="203.0.113.45"),
                   dict(slot="120", address=self.base.records["120"][0])):
            with self.assertRaises(ValueError):
                remove(**kw)
        weights.update({"115": 29, "e04": 1})
        snap["enabled"]["e04"] = True
        with self.assertRaises(ValueError):
            remove()
        weights.update({"115": 30, "e04": 0})
        snap["enabled"]["e04"] = False
        history[12]["requests"] = 1
        with self.assertRaises(ValueError):
            remove()
        history[12]["requests"] = 0
        del history[8:11]
        with self.assertRaises(ValueError):
            remove()
