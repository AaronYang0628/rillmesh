"""Offline only: no SSH, cloud or live unit access."""
from dataclasses import asdict
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import commission
from members import Reservations, Fleet, FLEET


class Onboard(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "state"
        self.fleet = Fleet([asdict(n) for n in FLEET.nodes if n.id in ("47", "115", "120")])
        self.manager = Reservations(self.db, self.fleet)
        self.clock = 1800000000000
        self.enterContext(patch("members.now", side_effect=lambda: self.clock))
        self.enterContext(patch.object(commission, "PLANS", Path(folder.name) / "empty"))
        self.node = Mock()
        self.plan = "a"*64
        self.manager.response(dict(action="add", fleet=self.fleet.revision, revision=1, address="203.0.113.44", mbps=3))

    def submit(self, action, code=200, **extra):
        _, view = self.manager.response()
        update = dict(id="e04", action=action, revision=view["revision"], fleet=view["fleet"])
        result, data = self.manager.response({**update, **extra})
        self.assertEqual(result, code)
        if result == 200:
            self.assertNotIn("token", str(data))
            self.assertNotIn(self.plan, str(data))
        return data

    def claim(self):
        result, item = self.manager.work({"claim": True})
        self.assertEqual(result, 200)
        return item

    def complete(self, task, expected):
        with patch.object(commission, "approved", return_value=(self.node, self.plan)):
            outcome, plan = commission.execute(task)
        self.assertEqual(outcome, expected)
        receipt = dict(token=task["token"], status=outcome, plan=plan)
        self.assertEqual(self.manager.work(receipt)[0], 200)
        self.assertEqual(self.manager.work(receipt)[0], 409)

    def test_unapproved_never_connects_and_operator_cannot_forge_results(self):
        self.submit("deploy", 409)
        self.submit("preflight", 400, alias="edge-node1-demo")
        self.submit("preflight", 400, status="ready")
        self.submit("preflight")
        with patch.object(commission, "run", side_effect=AssertionError) as command:
            self.assertEqual(commission.execute(self.claim()), ("unbound", ""))
            command.assert_not_called()
        self.submit("deploy", 409)
        self.submit("cancel", 409)

    def test_deploy_once_across_restart_then_verify_only(self):
        self.submit("preflight")
        self.complete(self.claim(), "ready")
        self.submit("deploy")
        self.submit("deploy", 409)
        job = self.claim()
        self.manager = Reservations(self.db, self.fleet)
        self.assertEqual(self.claim(), {})
        self.submit("cancel", 409)
        self.node.verify.side_effect = TimeoutError
        self.complete(job, "unverified")
        self.submit("deploy", 409)
        self.submit("verify")
        self.node.verify.side_effect = None
        self.complete(self.claim(), "healthy")
        self.node.install.assert_called_once()
        self.assertEqual(self.node.preflight.call_count, 2)
        self.submit("preflight", 409)
        self.submit("cancel", 409)
        self.assertNotIn("e04", self.fleet.ids)

    def test_stale_plan_and_queue(self):
        self.submit("preflight")
        self.clock += 90001
        self.assertFalse(self.claim())
        self.submit("preflight")
        self.complete(self.claim(), "ready")
        self.clock += 600001
        self.submit("deploy", 409)
        self.submit("preflight")
        self.complete(self.claim(), "ready")
        self.submit("deploy")
        job = self.claim()
        with patch.object(commission, "approved", return_value=(self.node, "b"*64)):
            self.assertEqual(commission.execute(job), ("expired", self.plan))
        self.node.install.assert_not_called()

    def test_unknown_deployment_never_replayed_or_cancelled(self):
        self.submit("preflight")
        self.complete(self.claim(), "ready")
        self.submit("deploy")
        self.node.install.side_effect = TimeoutError
        self.complete(self.claim(), "review")
        for action in ("deploy", "preflight", "cancel"):
            self.submit(action, 409)
        self.node.verify.assert_not_called()
        self.submit("verify")
        self.complete(self.claim(), "healthy")
        self.node.install.assert_called_once()
