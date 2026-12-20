"""Synthetic local inputs only. No cloud SDK, subprocess or network."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import slb


class SLBProjection(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.inventory = slb.load()
        self.now = 1800000000000
        self.policy = {"fleet": self.inventory.revision,
                       "weights": {n.id: 0 for n in slb.members(self.inventory)}}
        self.policy["weights"].update({"115": 4, "120": 5})
        self.sample = {"at": self.now, "history": [{"at": self.now, "tx": 2.85, "limit": 24, "active": 8}],
                       "totals": {"originLimit": 24, "originActive": 9}, "other": "omit"}
        slb.publish(self.directory / "secondary-load.json", self.sample)

    def result(self):
        return slb.project(self.inventory, self.policy, self.directory, self.now)

    def test_static_membership_and_independent_weights(self):
        routes = slb.routes(self.inventory, "115")
        self.assertNotIn("47", routes["members"])
        self.assertEqual(routes["local"], "115")
        state = self.result()
        self.assertEqual(set(routes["members"]), set(state["nodes"]))
        self.assertEqual(state["nodes"]["115"], {"at": self.now, "limit": 24, "active": 9,
                                                 "txKbps": 2850, "budgetKbps": 3000, "weight": 4})
        self.assertEqual(state["nodes"]["120"]["at"], 0)
        self.assertNotIn("omit", json.dumps(state))
        self.assertNotIn(self.inventory.records["115"][1], json.dumps([routes, state]))
        with self.assertRaises(ValueError):
            slb.routes(self.inventory, "47")
        self.policy["weights"]["115"] = 0
        self.assertEqual(self.result()["nodes"]["115"]["weight"], 0)

    def test_invalid_one_node_never_fills_from_another(self):
        for bad in [{"at": self.now - 36000}, {"history": []}, {"totals": {"originActive": None, "originLimit": 24}},
                    {"totals": {"originActive": 8, "originLimit": 12}}, {"at": self.now + 10000}]:
            slb.publish(self.directory / "wrq-load.json", {**self.sample, **bad})
            state = self.result()
            self.assertEqual(state["nodes"]["120"]["limit"], 0)
            self.assertEqual(state["nodes"]["115"]["limit"], 24)

    def test_invalid_pool_never_partially_applied(self):
        for bad in [{"fleet": "0" * 64}, {"weights": {"115": 4}},
                    {"weights": {**self.policy["weights"], "47": 1}},
                    {"weights": {**self.policy["weights"], "120": True}}, {"address": "example.invalid"}]:
            with self.assertRaises(ValueError):
                slb.project(self.inventory, {**self.policy, **bad}, self.directory, self.now)
