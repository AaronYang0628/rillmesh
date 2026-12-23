"""Private grant handoff never creates network resources or credentials."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh_grants


class OwnerGrants(unittest.TestCase):
    def test_only_add_request_to_existing_receiver(self):
        template = mesh_grants.extra_request()
        resource, = template["Resources"].values()
        self.assertEqual(resource["Type"], "ALIYUN::RAM::ManagedPolicy")
        self.assertEqual(resource["Properties"]["Roles"], ["traffic-vpc-peer"])
        self.assertEqual(resource["Properties"]["PolicyDocument"]["Statement"], [
            {"Effect": "Allow", "Action": ["vpc:CreateVpcPeerConnection"], "Resource": ["*"]}])

    def test_center_binds_only_selected_table_and_dedicated_identity(self):
        identity = "acs:ram::1111111111111111:user/traffic-vpc-ops"
        info = dict(InstanceId="i-example", VpcId="vpc-example", SwitchId="vsw-example", GroupIds=[])
        template = mesh_grants.center_role(identity, info)
        resources = template["Resources"]
        self.assertNotIn("AccessMode", json.dumps(template))
        self.assertEqual({r["Type"] for r in resources.values()}, {
            "DATASOURCE::VPC::VSwitch", "DATASOURCE::ECS::Instances",
            "ALIYUN::RAM::Role", "ALIYUN::RAM::ManagedPolicy"})
        self.assertEqual(resources["Member"]["Properties"]["AssumeRolePolicyDocument"]
                         ["Statement"][0]["Principal"]["RAM"], [identity])
        assume = resources["AssumeLocal"]["Properties"]
        self.assertEqual(assume["Users"], ["traffic-vpc-ops"])
        self.assertEqual(assume["PolicyDocument"]["Statement"][0]["Resource"],
                         [{"Fn::GetAtt": ["Member", "Arn"]}])
        peers, routes = resources["PeerPolicy"]["Properties"]["PolicyDocument"]["Statement"]
        self.assertCountEqual(peers["Action"], ["vpc:CreateVpcPeerConnection", "vpc:AcceptVpcPeerConnection"])
        self.assertIn("RouteTableId", json.dumps(routes["Resource"]))
        self.assertNotIn("*", json.dumps(routes["Resource"]))
        with self.assertRaises(ValueError):
            mesh_grants.center_role(identity.replace("user/traffic-vpc-ops", "root"), info)
