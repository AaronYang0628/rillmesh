import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import slb_trial as trial


class Trial(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(trial, "DIRECTORY", self.root))
        self.enterContext(patch.object(trial, "CONFIG", self.root))
        self.fleet = "a" * 64
        self.live = dict(local="e05", fleet=self.fleet, at=100000, mode="direct")

    def weights(self, target=2, **changes):
        (self.root / "slb-e05.json").write_text(json.dumps({**self.live, **changes}))
        nodes = {"e05":{"weight":3}, "115":{"weight":target}, "120":{"weight":0}}
        trial.restrict(dict(nodes=nodes, fleet=self.fleet, at=100000), "e05", self.root)
        return [v["weight"] for v in nodes.values()]

    def test_lease_only_withdraws_and_expires(self):
        with trial.hold("e05", "115", self.fleet) as expires:
            self.assertEqual(self.weights(), [0,2,0])
            self.assertEqual(self.weights(target=0), [0,0,0])
            with self.assertRaises(BlockingIOError):
                with trial.hold("e05", "120", self.fleet):
                    self.fail("concurrent verifier")
            for changes in (dict(at=1), dict(mode="slb"), dict(mode="unknown"), dict(local="115"), dict(fleet="other")):
                self.assertEqual(self.weights(**changes), [3,2,0])
            with patch.object(trial,"now_ms",return_value=expires):
                self.assertEqual(self.weights(), [3,2,0])
        self.assertEqual(self.weights(), [3,2,0])

    def test_dead_verifier_cannot_leave_a_filter(self):
        with trial.hold("e05","115",self.fleet):
            old = trial.lease_path("e05").read_bytes()
            self.assertEqual(self.weights(), [0,2,0])
        trial.lease_path("e05").write_bytes(old)
        self.assertEqual(self.weights(), [3,2,0])

    def test_production_interlock_overrides_lease_and_observer(self):
        with trial.hold("e05","115",self.fleet):
            (self.root / "production-e05").touch()
            self.assertEqual(self.weights(), [3,2,0])
