"""Build private ROS templates for account owners. No SDK, SSH, or cloud writes."""
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import peer_card
import peer_check


def extra_request():
    # Already enrolled as Accept. Preserve the original restrictive read
    # and route grants. The new stack owns only this additional permission.
    return {
        "ROSTemplateFormatVersion": "2015-09-01",
        "Description": "仅供已加入的 120 或 yh 账号。允许现有 traffic-vpc-peer 角色发起对等连接（不限单个 VPC）。不直接创建连接或路由。",
        "Resources": {"RequestPeer": {
            "Type": "ALIYUN::RAM::ManagedPolicy",
            "Properties": {
                "PolicyName": "TrafficPeerAdditionalRequest", "IgnoreExisting": False,
                "Roles": ["traffic-vpc-peer"],
                "PolicyDocument": {"Version": "1", "Statement": [
                    {"Effect": "Allow", "Action": ["vpc:CreateVpcPeerConnection"], "Resource": ["*"]}
                ]},
            },
        }},
    }


def center_role(operator, network):
    """Separate assumable network role. Use the same scoped SDK path for every pair."""
    doc = peer_card.member(operator, network, "Request")
    doc["Description"] = ("仅供 47 所属示例区域账号：创建本机网络角色和指定用户的角色扮演权限。"
                          "允许本账号发起和接受对等连接（不限单个 VPC），增删本机所绑路由表的自定义路由。"
                          "不直接创建连接或路由。")
    del doc["Parameters"], doc["Conditions"]
    res = doc["Resources"]
    del res["PeerPolicy"]["Condition"]
    res["PeerPolicy"]["Properties"]["PolicyDocument"]["Statement"][0]["Action"].append(
        "vpc:AcceptVpcPeerConnection")
    res["AssumeLocal"] = {
        "Type": "ALIYUN::RAM::ManagedPolicy",
        "Properties": {
            "PolicyName": "TrafficPeerAssumeLocal", "IgnoreExisting": False, "Users": ["traffic-vpc-ops"],
            "PolicyDocument": {"Version": "1", "Statement": [{
                "Effect": "Allow", "Action": ["sts:AssumeRole"], "Resource": [{"Fn::GetAtt": ["Member", "Arn"]}],
            }]},
        },
    }
    doc["Outputs"]["NetworkReceipt"]["Value"]["Fn::Join"][1][0] = "Both"
    del doc["Outputs"]["AccessMode"]
    return doc


def main():
    if len(sys.argv) != 3:
        sys.exit("mesh_grants.py PRIVATE_NETWORK_JSON NEW_DIRECTORY")
    cfg = peer_check.load_config()
    nodes = json.loads(peer_check.private_file(Path(sys.argv[1])))
    output = Path(sys.argv[2])
    docs = {"47": center_role(cfg["operator"], nodes["47"]), "120-yh": extra_request()}
    output.mkdir(mode=0o700)
    for name, doc in docs.items():
        path = output / f"traffic-peer-{name}.json"
        with path.open("x", encoding="utf8") as dest:
            json.dump(doc, dest, ensure_ascii=False, indent=2)
        if json.loads(peer_check.private_file(path)) != doc:
            sys.exit("check generated template")


if __name__ == "__main__":
    os.umask(0o077)
    main()
