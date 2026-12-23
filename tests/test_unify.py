"""Offline gates for the reviewed one-off 579ae9d maintenance."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
fake = Mock(CONF=Path("/not-used"), NODES={k:(None,None,None,"token-"+k) for k in ("e04","e05","47")})
with patch.dict(sys.modules, {"slb_stage": fake}):
    import unify


class Gates(unittest.TestCase):
    def test_only_exact_pause_and_full_ttl(self):
        stamp = unify.PAUSED_AT
        with patch.object(unify, "dns", return_value=stamp + 600000) as read:
            unify.check_window("e05", stamp)
            read.assert_called_once_with(True)
            for bad in (None, stamp - 1, stamp + 1):
                with self.assertRaises(ValueError):
                    unify.check_window("e05", bad)
            for bad in (stamp + 599999, stamp + 3600000):
                read.return_value = bad
                with self.assertRaises(ValueError):
                    unify.check_window("e05", stamp)

    def test_upgrade_scope_preserves_scheduler_and_shared_haproxy(self):
        for slot in unify.PORT:
            before, after = unify.expected(slot, False), unify.expected(slot, True)
            self.assertEqual(before.keys(), after.keys())
            changes = {k for k in after if before[k] != after[k]}
            self.assertEqual(changes, {"edge", "origin", "router"} if slot == "e05" else {"edge", "origin"})
            self.assertEqual("router" in before, slot != "47")
            self.assertEqual(before["origin"], before["edge"])
            self.assertEqual(after["origin"], after["edge"])

    def test_offline_render_rechecks_empty_router_and_exact_host_paths(self):
        from subprocess import run
        for node, component in [("e05", "router"), ("47", "edge"), ("e04", "edge")]:
            with patch.object(unify.g, "remote") as remote, patch("builtins.print"):
                unify.replace(node, component)
                script = remote.call_args.args[1]
                run(["bash", "-n"], input=script, text=True, check=True)
                self.assertIn(unify.expected(node, True)[component], script)
                self.assertIn(unify.expected(node, False)[component], script)
                self.assertIn("relay_inflight 0", script)
                self.assertNotIn("restart haproxy", script)
                if component == "router":
                    self.assertLess(script.index("sport = :443"), script.index("mv -T"))
                if node == "47":
                    self.assertIn("/usr/local/bin/token-p47-gateway", script)
