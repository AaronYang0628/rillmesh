"""Offline: isolate journals, memberships and route receivers for each new pair."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import peer_expand as expand

pc, routes = expand.pc, expand.routes


class Expand(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(operator="acs:ram::1111111111111111:user/traffic-vpc-ops", members={})
        for i, (name, ip) in enumerate(expand.ADDRESSES.items(), 2):
            suffix = str(i)*16
            self.cfg["members"][name] = dict(
                Node=name, privateIp=ip, AccessMode="Request" if name=="115" else "Accept",
                MemberRoleArn=f"acs:ram::{suffix}:role/traffic-vpc-peer", VpcId="vpc-"+suffix,
                SwitchId="vsw-"+suffix, GroupId="sg-"+suffix, TableId="vtb-"+suffix)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(pc.check, "STATE", Path(tmp.name)))
        self.enterContext(patch.object(pc.time, "sleep"))

    def test_scope_and_drift(self):
        for pair in (("115", "120"), ("e04", "115"), ("e05", "e04")):
            with self.assertRaises(pc.check.Stop):
                expand.select(self.cfg, pair)
        for key, wrong in (("AccessMode", "Request"), ("privateIp", "172.31.153.1"),
                           ("TableId", self.cfg["members"]["120"]["TableId"])):
            with patch.dict(self.cfg["members"]["e04"], {key: wrong}), self.assertRaises(pc.check.Stop):
                expand.select(self.cfg, ("115", "e04"))

    def test_local_role_and_additional_request_are_independent(self):
        self.cfg["members"]["47"] = dict(Node="47", privateIp="172.31.239.47", AccessMode="Both",
            MemberRoleArn="acs:ram::1111111111111111:role/traffic-vpc-peer", VpcId="vpc-111111111111",
            SwitchId="vsw-111111111111", GroupId="sg-111111111111", TableId="vtb-111111111111")
        for sides in expand.REMAINING:
            if "47" in sides:
                expand.select(self.cfg, sides)
            else:
                with self.assertRaises(pc.check.Stop):
                    expand.select(self.cfg, sides)
        self.cfg["extraRequest"] = ["120", "e04"]
        for sides in expand.REMAINING:
            self.assertEqual(tuple(expand.select(self.cfg, sides)), sides)
        self.cfg["members"]["47"]["MemberRoleArn"] = "acs:ram::9999999999999999:role/traffic-vpc-peer"
        with self.assertRaises(pc.check.Stop):
            expand.select(self.cfg, ("47", "120"))

    def test_staggered_grants_do_not_repin_the_other_requester(self):
        yh = expand.inventory_for(("e04", "e05"))
        wrq = expand.inventory_for(("120", "e04"))
        self.assertEqual(yh[1], ["e04"])
        self.assertEqual(wrq[1], ["120"])
        self.assertEqual(wrq, expand.inventory_for(("120", "e05")))
        self.assertNotEqual(yh[0], wrq[0])
        self.assertEqual(expand.inventory_for(("47", "e05")), ("mesh-grants-5/mesh-47.json", []))
        self.assertEqual(expand.inventory_for(("115", "e05")), ("mesh-members.json", []))
        with self.assertRaises(pc.check.Stop):
            expand.inventory_for(("e05", "e04"))

    def test_distinct_pairs(self):
        journals = []
        for target in ("e04", "e05"):
            sides = ("115", target)
            members = expand.select(self.cfg, sides)
            keys = {k:k for k in sides}
            state = dict(operation=str(uuid.uuid4()), routes={}, sides=list(sides))
            pair, tables, calls = [], {}, []
            def send(key, action, form, *, preview):
                if preview:
                    return
                calls.append((key,action))
                if action == pc.dry.ACTION:
                    self.assertEqual(form["AcceptingVpcId"], members[target]["VpcId"])
                    pair.append(dict(InstanceId="pcc-"+target, Name=form["Name"], Status="Accepting",
                        BizStatus="Normal", Vpc={"VpcId": form["VpcId"]},
                        AcceptingVpc={"VpcId":form["AcceptingVpcId"]}, RegionId=form["RegionId"],
                        AcceptingRegionId=form["AcceptingRegionId"], OwnerId=2222222222222222,
                        AcceptingOwnerUid=form["AcceptingAliUid"]))
                    return pair[0]
                if action == pc.ACCEPT:
                    pair[0]["Status"] = "Activated"
                    return
                self.assertEqual(form["RouteTableId"], members[key]["TableId"])
                if action == pc.REMOVE:
                    del tables[key]
                    return
                peer = "115" if key==target else target
                self.assertEqual(form["DestinationCidrBlock"], members[peer]["privateIp"]+"/32")
                tables[key] = dict(form, RouteEntryId="rte-"+key, Type="Custom", Status="Available",
                    NextHops={"NextHop":[dict(NextHopType="VpcPeer",NextHopId=pair[0]["InstanceId"])]})
                return tables[key]
            def read(key, action, **kwargs):
                if action=="ListVpcPeerConnections":
                    return {"VpcPeerConnects":pair,"TotalCount":len(pair)}
                return {"RouteEntrys":{"RouteEntry":[tables[key]] if key in tables else []}}
            with patch.object(pc, "send", send), patch.object(pc.check, "call", read):
                pc.connect(keys, members, state)
                routes.reconcile(keys, members, state, "routes")
                routes.reconcile(keys, members, state, "verify")
                self.assertEqual(calls,[("115",pc.dry.ACTION),(target,pc.ACCEPT),("115",pc.ROUTE),(target,pc.ROUTE)])
                journals.append(pc.journal_for(sides))
                self.assertEqual(json.loads(journals[-1].read_text()),state)
                routes.reconcile(keys, members, state, "rollback")
                self.assertFalse(tables)
        self.assertEqual(len(set(journals)),2)
        self.assertFalse(pc.journal_for(pc.SIDES).exists())
