"""No live credentials, cloud SDK calls, writes to the operational home or network."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))
import peer_check as check
import peer_dryrun as dry


def member(node, account, mode):
    return dict(Node=node, MemberRoleArn=f"acs:ram::{account}:role/traffic-vpc-peer", AccessMode=mode,
                VpcId=f"vpc-example{node}", SwitchId=f"vsw-example{node}", TableId=f"vtb-example{node}",
                GroupId=f"sg-example{node}", privateIp=f"172.19.0.{node}")


class PeerCheckTests(unittest.TestCase):
    def setUp(self):
        self.first = member("115", "1111111111111111", "Request")
        self.second = member("120", "2222222222222222", "Accept")
        self.cfg = {"operator": "acs:ram::3333333333333333:user/traffic-vpc-ops",
                    "members": {"115": self.first, "120": self.second}}
        self.calls = []
        self.grant = {"Arn": self.first["MemberRoleArn"] + "/traffic-check-115",
                      "AssumedRoleId": "444444444444444444:traffic-check-115"}
        self.caller = {"IdentityType": "AssumedRoleUser", "AccountId": "1111111111111111",
                       "Arn": "acs:ram::1111111111111111:assumed-role/traffic-vpc-peer/traffic-check-115",
                       "PrincipalId": self.grant["AssumedRoleId"], "RoleId": "444444444444444444"}

    def api(self, key, action, **args):
        self.calls.append(action)
        m = self.first
        if action == "AssumeRole":
            self.assertEqual(args["RoleArn"], m["MemberRoleArn"])
            self.assertEqual(args["DurationSeconds"], 900)
            policy = json.loads(args["Policy"])
            self.assertEqual(len(policy["Statement"]), 1)
            for name in policy["Statement"][0]["Action"]:
                self.assertRegex(name, r"^(ecs|vpc):(Describe|List)[a-zA-Z]+$")
            return {"AssumedRoleUser": self.grant, "Credentials":
                    {"AccessKeyId": "fixture", "AccessKeySecret": "fixture", "SecurityToken": "short-lived"}}
        self.assertEqual(key.get("security_token"), "short-lived")
        if action == "GetCallerIdentity":
            return self.caller
        self.assertEqual(args["RegionId"], "cn-hangzhou")
        if action == "DescribeVpcAttribute":
            return {**args, "Status": "Available"}
        if action == "DescribeVSwitchAttributes":
            return {**args, "VpcId": m["VpcId"], "CidrBlock": "172.19.0.0/24",
                    "RouteTable": {"RouteTableId": "vtb-example115"}}
        if action == "DescribeSecurityGroupAttribute":
            return {**args, "VpcId": m["VpcId"]}
        if action == "DescribeRouteEntryList":
            self.assertEqual(args["DestinationCidrBlock"], "172.19.0.120/32")
            return {"RouteEntrys": {"RouteEntry": []}}
        if action == "ListVpcPeerConnections":
            self.assertEqual(args["VpcId"], [m["VpcId"], self.second["VpcId"]])
            return {"TotalCount": 1, "VpcPeerConnects": [
                {"InstanceId": "pcc-sample", "Vpc": {"VpcId": self.second["VpcId"]},
                 "AcceptingVpc": {"VpcId": m["VpcId"]}}]}
        self.fail("unexpected cloud operation")

    def test_only_pinned_operator_and_distinct_members(self):
        check.validate(self.cfg)
        with self.assertRaises(check.Stop):
            check.authenticate({}, self.cfg, lambda *_: {
                "IdentityType": "RAMUser", "Arn": "acs:ram::3333333333333333:user/other"})
        for change in ({"MemberRoleArn": self.second["MemberRoleArn"]}, {"AccessMode": "Accept"},
                       {"MemberRoleArn": "acs:ram::1111111111111111:role/*"}, {"TableId": self.second["TableId"]}):
            with self.assertRaises(check.Stop):
                check.validate({**self.cfg, "members": {"115": {**self.first, **change}, "120": self.second}})

    def test_session_restricted_and_bound_to_specific_resources(self):
        self.assertEqual(check.read_member({}, self.first, self.second, self.api), (0, 1))
        self.assertEqual(set(self.calls), set(check.API))

    def test_session_arn_variants_still_require_the_same_grant_id(self):
        self.caller["Arn"] = self.grant["Arn"]
        self.assertEqual(check.read_member({}, self.first, self.second, self.api), (0, 1))
        self.calls.clear()
        self.grant["AssumedRoleId"] = "444444444444444444:traffic-check-120"
        with self.assertRaises(check.Stop):
            check.read_member({}, self.first, self.second, self.api)
        self.assertEqual(self.calls, ["AssumeRole"])

    def test_wrong_grant_stops_before_using_temporary_identity(self):
        valid = self.grant.copy()
        for arn in (self.first["MemberRoleArn"], self.second["MemberRoleArn"] + "/traffic-check-115",
                    valid["Arn"].replace("traffic-vpc-peer", "other"), valid["Arn"] + "/suffix",
                    valid["Arn"].replace("check-115", "check-120")):
            self.calls.clear()
            self.grant = {**valid, "Arn": arn}
            with self.assertRaises(check.Stop):
                check.read_member({}, self.first, self.second, self.api)
            self.assertEqual(self.calls, ["AssumeRole"])

    def test_wrong_caller_stops_before_network_queries(self):
        valid = self.caller.copy()
        for diff in ({"IdentityType": "RAMUser"}, {"AccountId": "2222222222222222"},
                     {"Arn": valid["Arn"].replace("check-115", "check-120")},
                     {"Arn": valid["Arn"].replace("traffic-vpc-peer", "other")},
                     {"PrincipalId": "555555555555555555:traffic-check-115"}):
            self.calls.clear()
            self.caller = {**valid, **diff}
            with self.assertRaises(check.Stop):
                check.read_member({}, self.first, self.second, self.api)
            self.assertEqual(self.calls, ["AssumeRole", "GetCallerIdentity"])

    def test_mismatch_stops_before_further_queries(self):
        with self.assertRaises(check.Stop):
            check.read_member({}, {**self.first, "TableId": "vtb-wrongtable"}, self.second, self.api)
        self.assertEqual(self.calls[-1], "DescribeVSwitchAttributes")

    def test_bad_seal_is_never_persisted(self):
        with patch.object(check, "crypt", side_effect=[b"sealed", b"wrong"]), \
                patch.object(check.tempfile, "NamedTemporaryFile") as tmp:
            with self.assertRaises(check.Stop):
                check.save({"test": "fixture"})
            tmp.assert_not_called()

    def test_wrapped_errors_are_classified_without_exposing_requests(self):
        failure = Exception("sensitive request")
        failure.inner_exception = TimeoutError("sensitive URL")
        self.assertEqual(check.error_category(failure), "请求超时")
        failure.inner_exception = ConnectionRefusedError("sensitive endpoint")
        self.assertEqual(check.error_category(failure), "网络连接失败")
        failure.inner_exception = Exception("sensitive response")
        failure.inner_exception.status_code = 429
        self.assertEqual(check.error_category(failure), "接口限流")
        failure.code = "InvalidAccessKeyId.NotFound"
        self.assertEqual(check.error_category(failure), "认证失败")
        failure.code = "Forbidden.RAM"
        self.assertEqual(check.error_category(failure), "权限不足")

    def test_retry_only_transient_identity_read(self):
        api = Mock(side_effect=[check.Stop("GetCallerIdentity：请求超时"), self.caller])
        self.assertIs(check.identify({}, api), self.caller)
        self.assertEqual(api.call_count, 2)
        denied = Mock(side_effect=check.Stop("GetCallerIdentity：权限不足"))
        with self.assertRaises(check.Stop):
            check.identify({}, denied)
        denied.assert_called_once_with({}, "GetCallerIdentity")

    def test_dry_run_refuses_changed_destination_ambiguous_flags_and_query_overrides(self):
        form = dry.form_for(self.cfg["members"])
        req = SimpleNamespace(method="POST", protocol="HTTPS", pathname="/", query={},
                              headers={"host": dry.HOST, "x-acs-action": dry.ACTION,
                                       "x-acs-version": dry.VERSION,
                                       "content-type": "application/x-www-form-urlencoded"})
        req.body = urlencode(form)
        dry.verify_form(req, {}, form)
        for body in (urlencode({**form, "DryRun": "false"}), urlencode({**form, "AcceptingRegionId": "other"}),
                     urlencode({k: v for k, v in form.items() if k != "DryRun"}),
                     urlencode(form) + "&DryRun=true", urlencode({**form, "AcceptingVpcId": "wrong"})):
            req.body = body
            with self.assertRaises(check.Stop):
                dry.verify_form(req, {}, form)
        req.body = urlencode(form)
        req.query = {"DryRun": "false"}
        with self.assertRaises(check.Stop):
            dry.verify_form(req, {}, form)

    def test_failed_dry_run_identity_never_reaches_transport(self):
        source = {"IdentityType": "RAMUser", "Arn": self.cfg["operator"], "AccountId": "3333333333333333"}
        grant = {"AssumedRoleUser": {"Arn": self.first["MemberRoleArn"] + "/traffic-dryrun-115",
                                     "AssumedRoleId": "444444444444444444:traffic-dryrun-115"},
                 "Credentials": {"AccessKeyId": "fixture", "AccessKeySecret": "fixture", "SecurityToken": "fixture"}}
        api = Mock(side_effect=[source, grant, self.caller])
        submit = Mock()
        with patch.object(check, "read_member", return_value=(0, 0)), self.assertRaises(check.Stop):
            dry.preflight(self.cfg, {}, api, submit)
        submit.assert_not_called()

    def test_next_token_without_total_and_invalid_responses(self):
        params = {"RouteTableId": self.first["TableId"], "DestinationCidrBlock": "172.19.0.120/32"}
        def fetch(pages):
            def api(key, action, **args):
                self.assertEqual(args["RouteTableId"], params["RouteTableId"])
                self.assertEqual(args["DestinationCidrBlock"], params["DestinationCidrBlock"])
                return pages[args.get("NextToken")]
            return check.query_rows(api, {}, "DescribeRouteEntryList", ("RouteEntrys", "RouteEntry"),
                                    "RouteEntryId", **params)
        def page(*ids, **kwargs):
            return {"RouteEntrys": {"RouteEntry": [{"RouteEntryId": i} for i in ids]}, **kwargs}
        first = page("rte-1", NextToken="second")
        self.assertEqual(len(fetch({None: first, "second": page("rte-2", NextToken="")})), 2)
        self.assertEqual(fetch({None: page()}), [])
        for bad in ({}, {"RouteEntrys": {}}, page(TotalCount=False), page("a", TotalCount=2),
                    page(NextToken="second"), page("a", NextToken=3)):
            with self.assertRaises(check.Stop):
                fetch({None: bad})
        for last in (page("rte-1"), page("rte-2", NextToken="second"), page("rte-2", TotalCount=3)):
            with self.assertRaises(check.Stop):
                fetch({None: first, "second": last})

    def test_wrong_route_or_peer_rejected_even_when_counts_match(self):
        invalid = {
            "DescribeRouteEntryList": {"TotalCount": 1, "RouteEntrys": {"RouteEntry": [
                {"RouteTableId": self.second["TableId"], "RouteEntryId": "rte-1",
                 "DestinationCidrBlock": "172.19.0.120/32"}]}},
            "ListVpcPeerConnections": {"TotalCount": 1, "VpcPeerConnects": [
                {"InstanceId": "pcc-other", "Vpc": {"VpcId": self.first["VpcId"]},
                 "AcceptingVpc": {"VpcId": "vpc-unrelated"}}]},
        }
        for bad in invalid:
            def api(key, action, **args):
                return invalid[bad] if action == bad else self.api(key, action, **args)
            with self.assertRaises(check.Stop):
                check.read_member({}, self.first, self.second, api)
