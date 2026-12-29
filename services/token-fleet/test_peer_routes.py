"""No network: exercise rollback, next-hop ownership and both route prechecks."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import peer_routes as routes
from test_peer_check import member

pc = routes.pc


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.members = {"115": member("115", "1111111111111111", "Request"),
                        "120": member("120", "2222222222222222", "Accept")}
        self.keys = dict(zip(pc.SIDES, pc.SIDES))
        self.state = {"peer": "pcc-test", "activated": True, "operation": str(uuid.uuid4()), "routes": {}}
        self.rows = {}
        self.writes = []
        self.fail = None
        self.lose = None
        self.enterContext(patch.object(pc, "confirm_pair", return_value="Activated"))
        self.enterContext(patch.object(pc, "persist"))
        self.enterContext(patch.object(pc, "send", self.send))
        self.enterContext(patch.object(pc.check, "call", self.read))
        self.enterContext(patch.object(routes.time, "sleep"))

    def read(self, key, action, **params):
        self.assertEqual(action, "DescribeRouteEntryList")
        self.assertEqual(params["RouteTableId"], self.members[key]["TableId"])
        rows = [deepcopy(self.rows[key])] if key in self.rows else []
        return {"RouteEntrys": {"RouteEntry": rows}}

    def send(self, key, action, form, *, preview):
        self.assertEqual(form["RouteTableId"], self.members[key]["TableId"])
        self.assertEqual(form["NextHopId"], "pcc-test")
        self.writes.append((key, action, preview))
        if self.fail == (key, preview):
            raise pc.check.Stop("fixture failure")
        if action == pc.ROUTE:
            other = "120" if key == "115" else "115"
            self.assertEqual(form["DestinationCidrBlock"], self.members[other]["privateIp"] + "/32")
            if not preview:
                self.assertNotIn(key, self.rows)
                rid = "rte-" + key
                self.rows[key] = dict(form, RouteEntryId=rid, Status="Available", Type="Custom",
                                      NextHops={"NextHop": [{"NextHopType": "VpcPeer", "NextHopId": "pcc-test"}]})
                if self.lose == key:
                    raise TimeoutError()
                return {"RouteEntryId": rid}
        else:
            self.assertEqual(action, pc.REMOVE)
            self.assertEqual(form["RouteEntryId"], self.rows[key]["RouteEntryId"])
            if not preview:
                del self.rows[key]

    def reconcile(self, mode="routes"):
        routes.reconcile(self.keys, self.members, self.state, mode)

    def test_both_previews_first_then_idempotent_readback_after_lost_response(self):
        self.lose = "115"
        self.reconcile()
        self.reconcile()
        self.reconcile("verify")
        self.assertEqual(self.writes, [(n, pc.ROUTE, preview) for preview in (True, False) for n in pc.SIDES])
        self.reconcile("rollback")
        self.assertEqual(self.rows, {})

    def test_second_failure_never_leaves_first_route(self):
        for preview in (True, False):
            self.fail = ("120", preview)
            with self.assertRaises(pc.check.Stop):
                self.reconcile()
            self.assertFalse(self.rows)
            if preview:
                self.assertTrue(all(w[2] for w in self.writes))
        self.assertEqual(self.writes[-1], ("115", pc.REMOVE, False))

    def test_no_overwrite_or_delete_on_drift(self):
        self.reconcile()
        self.rows["120"]["NextHops"]["NextHop"][0]["NextHopId"] = "pcc-other"
        self.writes.clear()
        for mode in ("routes", "rollback"):
            with self.assertRaises(pc.check.Stop):
                self.reconcile(mode)
        self.assertEqual(self.writes, [])

    def test_covering_route_blocks_mutation(self):
        self.rows["115"] = {"DestinationCidrBlock": "172.19.0.0/24", "RouteEntryId": "rte-unrelated",
                            "RouteTableId": self.members["115"]["TableId"]}
        with self.assertRaises(pc.check.Stop):
            self.reconcile()
        self.assertFalse(self.writes)

    def test_empty_provider_ids_only_for_unique_implicit_routes_across_pages(self):
        spec = routes.request(self.members, self.state, "115")
        first = dict(RouteTableId=spec["RouteTableId"], RouteEntryId="", Type="System",
                     DestinationCidrBlock="100.64.0.0/10", Status="Available")
        second = {**first, "DestinationCidrBlock": "192.168.16.0/20"}
        def read(key, action, **args):
            if args.get("NextToken") == "second":
                return {"RouteEntrys": {"RouteEntry": [second]}, "NextToken": ""}
            return {"RouteEntrys": {"RouteEntry": [first]}, "NextToken": "second"}
        with patch.object(pc.check, "call", read):
            self.assertIsNone(routes.route("115", spec, full=True))
            with self.assertRaises(pc.check.Stop):
                routes.route("115", spec)
            for diff in ({"Type": "Custom"}, {"RouteTableId": "vtb-unrelated"}, {"Status": "Pending"},
                         {"DestinationCidrBlock": "172.19.0.0/24"},
                         {"DestinationCidrBlock": spec["DestinationCidrBlock"]},
                         {"DestinationCidrBlock": first["DestinationCidrBlock"]}):
                second = {**first, "DestinationCidrBlock": "192.168.16.0/20", **diff}
                with self.assertRaises(pc.check.Stop):
                    routes.route("115", spec, full=True)
