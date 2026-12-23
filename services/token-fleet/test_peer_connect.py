"""Transactional checks using in-memory provider responses only."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_peer_check import member
import peer_connect as pc


class PairTests(unittest.TestCase):
    def setUp(self):
        self.members = {"115": member("115", "1111111111111111", "Request"),
                        "120": member("120", "2222222222222222", "Accept")}
        self.keys = dict(zip(pc.SIDES, pc.SIDES))
        self.state = {"operation": str(uuid.uuid4()), "routes": {}}
        self.writes = []
        self.pair = None
        self.base = dict(InstanceId="pcc-example", Name="traffic-115-120", Status="Accepting", BizStatus="Normal",
                         OwnerId=1111111111111111, AcceptingOwnerUid=2222222222222222,
                         RegionId="cn-hangzhou", AcceptingRegionId="cn-hangzhou",
                         Vpc={"VpcId": self.members["115"]["VpcId"]},
                         AcceptingVpc={"VpcId": self.members["120"]["VpcId"]})
        self.enterContext(patch.object(pc, "persist"))
        self.enterContext(patch.object(pc.check, "call", self.read))
        self.enterContext(patch.object(pc, "send", self.send))
        self.enterContext(patch.object(pc.time, "sleep"))

    def read(self, key, action, **kwargs):
        self.assertEqual(action, "ListVpcPeerConnections")
        rows = [deepcopy(self.pair)] if self.pair else []
        return dict(VpcPeerConnects=rows, TotalCount=len(rows))

    def send(self, key, action, form, *, preview):
        self.writes.append((key, action, preview, form.copy()))
        if action == pc.dry.ACTION:
            self.assertEqual(key, "115")
            self.assertEqual(form["AcceptingAliUid"], "2222222222222222")
            self.assertEqual(form["RegionId"], form["AcceptingRegionId"])
            if not preview:
                self.pair = deepcopy(self.base)
                return {"InstanceId": self.base["InstanceId"]}
        elif action == pc.ACCEPT:
            self.assertEqual(key, "120")
            self.assertEqual(form["InstanceId"], self.base["InstanceId"])
            if not preview:
                self.pair["Status"] = "Activated"
                return {}
        else:
            self.fail("unknown write")

    def test_connect_accept_readback_and_idempotence(self):
        pc.connect(self.keys, self.members, self.state)
        self.assertTrue(self.state["activated"])
        pc.connect(self.keys, self.members, self.state)
        self.assertEqual([(k, a, p) for k, a, p, _ in self.writes],
                         [("115", pc.dry.ACTION, True), ("115", pc.dry.ACTION, False),
                          ("120", pc.ACCEPT, True), ("120", pc.ACCEPT, False)])
        self.assertEqual(len({f["ClientToken"] for _, _, _, f in self.writes}), 4)

    def test_no_adoption_or_accept_on_changed_ownership(self):
        self.pair = deepcopy(self.base)
        with self.assertRaises(pc.check.Stop):
            pc.connect(self.keys, self.members, self.state)
        self.state["peer"] = self.pair["InstanceId"]
        for change in ({"OwnerId": 1}, {"AcceptingRegionId": "elsewhere"}, {"InstanceId": "pcc-unexpected"},
                       {"Status": "Rejected"}, {"Name": "other"}):
            self.pair = {**self.base, **change}
            with self.assertRaises(pc.check.Stop):
                pc.connect(self.keys, self.members, self.state)
        self.assertEqual(self.writes, [])

    def test_uncertain_creation_never_retried(self):
        with patch.object(pc, "send", side_effect=[None, TimeoutError()]) as send:
            with self.assertRaises(TimeoutError):
                pc.connect(self.keys, self.members, self.state)
            with self.assertRaises(pc.check.Stop):
                pc.connect(self.keys, self.members, self.state)
            self.assertEqual(send.call_count, 2)
