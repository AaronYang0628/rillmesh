#!/usr/bin/env python3
"""Build one offline, owner-reviewed ROS handoff per verified gateway."""
import argparse
import html
import json
import os
from pathlib import Path
import re

import yaml

BASE = Path(__file__).resolve().parent


def member(operator, info, mode):
    """Use the same permissions as peer-member.ros.yaml, with fixed inputs."""
    doc = yaml.safe_load((BASE / "peer-member.ros.yaml").read_text())
    params = doc["Parameters"]
    if not re.fullmatch(params["OperatorArn"]["AllowedPattern"], operator):
        raise ValueError("expected the dedicated Traffic operator ARN")
    if mode not in ("Request", "Accept"):
        raise ValueError("expected one permitted peering direction")
    if set(info) != {"VpcId", "SwitchId", "InstanceId", "GroupIds"}:
        raise ValueError("unexpected inventory fields")
    for field in ("VpcId", "SwitchId"):
        if not re.fullmatch(params[field]["AllowedPattern"], info[field]):
            raise ValueError("invalid VPC or switch")
    if not re.fullmatch(r"i-[a-z0-9]+", info["InstanceId"]):
        raise ValueError("invalid instance")
    groups = info["GroupIds"]
    if type(groups) is not list or not all(re.fullmatch(params["GroupId"]["AllowedPattern"], g) for g in groups):
        raise ValueError("invalid security group")

    # Resolve the *bound* route table inside the member account. No region
    # default, broad route wildcard or requirement to look up a table ID.
    lookups = {
        "GatewaySwitch": {"Type": "DATASOURCE::VPC::VSwitch",
                          "Properties": {"VSwitchId": info["SwitchId"]}},
    }
    table = {"Fn::GetAtt": ["GatewaySwitch", "RouteTableId"]}
    if len(groups) == 1:
        group = groups[0]
    else:
        lookups["Gateway"] = {
            "Type": "DATASOURCE::ECS::Instances",
            "Properties": {k: info[k] for k in ("InstanceId", "VpcId")} | {"VSwitchId": info["SwitchId"]},
        }
        instance = {"Fn::Select": [0, {"Fn::GetAtt": ["Gateway", "Instances"]}]}
        group = {"Fn::Select": [0, {"Fn::Select": ["SecurityGroupIds", instance]}]}

    verb = "发起" if mode == "Request" else "接受"
    doc["Description"] = f"信任 {operator}。默认只读；{mode} 允许{verb}对等连接及管理本机路由表内的自定义路由。"
    doc["Parameters"] = {"AccessMode": {
        "Type": "String", "Default": "Inspect", "AllowedValues": ["Inspect", mode],
        "Description": f"Inspect：仅查询。{mode}：另可在本账号{verb}对等连接（不限单个 VPC），并增删所选路由表内的自定义路由。",
    }}
    doc["Conditions"] = {"Manage": {"Fn::Equals": [{"Ref": "AccessMode"}, mode]}}
    resources = doc["Resources"]
    role = resources["Member"]
    role["DependsOn"] = list(lookups)
    role["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]["Principal"]["RAM"] = [operator]
    policy = resources["PeerPolicy"]["Properties"]["PolicyDocument"]["Statement"]
    policy[0]["Action"] = [f"vpc:{'Create' if mode == 'Request' else 'Accept'}VpcPeerConnection"]
    values = {"VpcId": info["VpcId"], "SwitchId": info["SwitchId"], "TableId": table, "GroupId": group}
    for name in ("InspectPolicy", "PeerPolicy"):
        for rule in resources[name]["Properties"]["PolicyDocument"]["Statement"]:
            if rule["Resource"] == ["*"]:
                continue
            template = rule["Resource"][0]["Fn::Sub"]
            parts = re.split(r"(\$\{[^}]+\})", template)
            rule["Resource"] = [{"Fn::Join": ["", [
                {"Ref": "ALIYUN::TenantId"} if part == "${ALIYUN::TenantId}" else
                values[part[2:-1]] if part.startswith("${") else part
                for part in parts if part
            ]]}]
    doc["Resources"] = {**lookups, **resources}
    # No other account's resource identifiers are needed on the owner's page.
    doc["Outputs"]["NetworkReceipt"] = {
        "Description": "本次网络委派的回执，交给运维方即可，不含密钥。",
        "Value": {"Fn::Join": [" | ", [{"Ref": "AccessMode"}, {"Fn::GetAtt": ["Member", "Arn"]},
                                        info["VpcId"], info["SwitchId"], table, group]]},
    }
    return doc


def render(node, operator, info, mode):
    if not re.fullmatch(r"115|120|e(?:0[4-9]|[1-9][0-9])", node):
        raise ValueError("expected a dedicated gateway")
    doc = member(operator, info, mode)

    class LiteralYaml(yaml.SafeDumper):
        def ignore_aliases(self, data):
            return True

    body = yaml.dump(doc, Dumper=LiteralYaml, sort_keys=False, allow_unicode=True, width=160)
    if yaml.safe_load(body) != doc:
        raise ValueError("template serialization failed")
    return (BASE / "peer-card.html").read_text().replace("@NODE@", node).replace(
        "@MODE@", mode).replace("@VERB@", "发起" if mode == "Request" else "接受").replace(
        "@OPERATOR@", html.escape(operator)).replace("@TEMPLATE@", html.escape(body))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("node")
    parser.add_argument("direction", choices=["Request", "Accept"])
    parser.add_argument("output", type=Path)
    parser.add_argument("--operator", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    data = json.loads(args.inventory.read_bytes())
    page = render(args.node, args.operator, data[args.node], args.direction)
    with args.output.open("x", encoding="utf-8") as f:
        f.write(page)
