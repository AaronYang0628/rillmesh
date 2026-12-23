"""Exercise systemd handoff and recovery in a disposable filesystem only."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
import release as r
from fleet_release import compare, TARGETS


class Handoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.enterContext(patch.multiple(r, ROOT=root, UNITS=root/"units", CURRENT=root/"current",
                                         DEST=root/"staged", LEGACY=root/"legacy"))
        (root/"jobs").mkdir()
        r.UNITS.mkdir()
        (r.UNITS/"timers.target.wants").mkdir()
        self.files = {}
        for path in r.HOST_FILES:
            rel = "services/" + path
            data = b"timer" if path.endswith(".timer") else b"ExecStart=" + bytes(r.CURRENT) + b"/services/check"
            self.files[rel] = data, 0o644
            legacy = r.LEGACY / rel
            legacy.parent.mkdir(exist_ok=True, parents=True)
            legacy.write_bytes(data.replace(bytes(r.CURRENT), bytes(r.LEGACY)))
        fleet = "services/token-secondary/control/fleet.json"
        (r.LEGACY/fleet).write_bytes(b"test")
        self.files[fleet] = b"test", 0o644
        for name, (data, _) in self.files.items():
            path = r.DEST/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.old, self.new = r.units(self.files)
        for name, value in self.old.items():
            r.replace(r.UNITS/name, value)
        self.enterContext(patch.object(r, "validate_release"))
        self.enterContext(patch.object(r, "states", return_value={r.TIMER: {"ActiveState": "active",
             "Result": "success", "NeedDaemonReload": "no"}}))
        self.system = self.enterContext(patch.object(r, "run"))
        self.request = str(uuid.uuid4())
        self.plan = r.plan(self.files)["planId"]

    def call(self, action="apply"):
        return r.operate(action, self.files, self.request, self.plan if action == "apply" else None)

    def test_retry_no_double_apply_and_restore_original_links(self):
        self.assertEqual(self.call()["phase"], "configured")
        self.assertEqual(self.call()["phase"], "configured")
        self.system.assert_called_once_with("systemctl", "daemon-reload")
        r.check_entries(r.UNITS, self.new)
        self.assertEqual(self.call("rollback")["phase"], "rolled_back")
        r.check_entries(r.UNITS, self.old)
        self.assertFalse(r.CURRENT.is_symlink())
        self.assertEqual(self.call()["phase"], "rolled_back")
        self.assertEqual(self.system.call_count, 2)

    def test_reload_failure_restores_links_and_preserves_receipt(self):
        self.system.side_effect = [RuntimeError(), None]
        with self.assertRaises(RuntimeError):
            self.call()
        r.check_entries(r.UNITS, self.old)
        self.assertEqual(json.loads(r.job_path(self.request).read_bytes())["phase"], "rolled_back")

    def test_drift_blocks_apply(self):
        (r.UNITS/"token-wrq-cert.service").write_text("other operator")
        with self.assertRaisesRegex(ValueError, "UNIT_DRIFT"):
            self.call()
        self.system.assert_not_called()

    def test_partial_rollback_refuses_foreign_unit(self):
        self.call()
        path = r.UNITS/"token-wrq-cert.service"
        path.write_text("other operator")
        with self.assertRaisesRegex(ValueError, "UNIT_DRIFT"):
            self.call("rollback")
        self.assertEqual(path.read_text(), "other operator")
        self.assertEqual((r.UNITS/"traffic-slb-feed@.service").read_bytes(), self.new["traffic-slb-feed@.service"])

    def test_completed_job_reports_new_drift_without_reapplying(self):
        self.call()
        (r.UNITS/"token-primary-metrics.service").write_text("edited")
        self.assertIn("token-primary-metrics.service", self.call()["drift"])
        self.system.assert_called_once_with("systemctl", "daemon-reload")


class Comparison(unittest.TestCase):
    def test_special_ingresses_and_pair_mismatch(self):
        self.assertNotIn("router", compare("47", {k: v for k,v in TARGETS.items() if k != "router"})["running"])
        with self.assertRaises(ValueError):
            compare("47", TARGETS)
        result = compare("115", {**TARGETS, "edge": "0" * 64})
        self.assertFalse(result["paired"])
        self.assertEqual(result["different"], ["edge"])
