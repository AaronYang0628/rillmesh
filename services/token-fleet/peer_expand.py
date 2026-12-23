#!/usr/bin/env python3
"""Apply one reviewed pair at a time. The original 115/120 journal is out of scope."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import peer_routes as routes

pc = routes.pc
check = pc.check
require = check.require
ADDRESSES = {"115": "172.19.239.145", "120": "172.29.168.162",
             "e04": "172.31.153.0", "e05": "172.29.28.238"}
PAIRS = {("115", "e04"), ("115", "e05")}
REMAINING = {("115", "47"), ("47", "120"), ("47", "e04"), ("47", "e05"),
             ("120", "e04"), ("120", "e05"), ("e04", "e05")}


def inventory_for(sides):
    require(sides in PAIRS | REMAINING, "未登记的连接方向")
    if sides in PAIRS:
        return "mesh-members.json", []
    if "47" in sides:
        return "mesh-grants-5/mesh-47.json", []
    # Each requester is approved independently. A later grant must not
    # change the digest required to verify or roll back an earlier pair.
    return f"mesh-grants-5/mesh-request-{sides[0]}.json", [sides[0]]


def select(cfg, sides):
    require(sides in PAIRS | REMAINING, "未登记的连接方向")
    members = cfg["members"]
    expected = ADDRESSES if sides in PAIRS else {**ADDRESSES, "47": "172.31.239.47"}
    require(set(members) == set(expected) and
            re.fullmatch("acs:ram::[0-9]{10,20}:user/traffic-vpc-ops", cfg["operator"]), "清单范围不符")
    own = cfg["operator"].split(":")[3]
    owners = set()
    for name, address in expected.items():
        m = members[name]
        require(m["Node"] == name and m["privateIp"] == address
                and re.fullmatch("acs:ram::[0-9]{10,20}:role/traffic-vpc-peer", m["MemberRoleArn"]),
                "账号或主机不符")
        owner = m["MemberRoleArn"].split(":")[3]
        require((name == "47") == (owner == own), "中心账号不匹配")
        owners.add(owner)
    require(len(owners) == len(members), "账号重复")
    for attr, prefix in (("TableId", "vtb"), ("GroupId", "sg"), ("SwitchId", "vsw"), ("VpcId", "vpc")):
        values = {m[attr] for m in members.values()}
        require(len(values) == len(members) and all(re.fullmatch(prefix+r"-[a-z0-9]{10,32}", v) for v in values),
                "网络标识重复或错误")
    extra = cfg.get("extraRequest", [])
    require(isinstance(extra, list) and set(extra) <= {"120", "e04"} and
            (not extra or sides in REMAINING), "额外授权范围不符")
    require(all(members[k]["AccessMode"] == ("Request" if k=="115" else "Accept") for k in ADDRESSES)
            and ("47" not in members or members["47"]["AccessMode"] == "Both"), "清单授权模式不符")
    require((members[sides[0]]["AccessMode"] in ("Request", "Both") or sides[0] in extra)
            and members[sides[1]]["AccessMode"] in ("Accept", "Both"),
            "连接方向不在授权内")
    return {n: members[n] for n in sides}


def run(phase, sides, fingerprint):
    cfg = check.load_config()
    name, approved = inventory_for(sides)
    raw = check.private_file(check.STATE / name)
    require(hashlib.sha256(raw).hexdigest() == fingerprint, "新清单版本不匹配")
    mesh = json.loads(raw)
    require(mesh.get("extraRequest", []) == approved, "清单与发起授权不匹配")
    require(mesh["operator"] == cfg["operator"] and
            all(mesh["members"][n] == row for n, row in cfg["members"].items()), "原两端身份发生变化")
    members = select(mesh, sides)
    if sides in REMAINING:
        prior = json.loads(check.private_file(check.STATE / "mesh-members.json"))
        require(prior["operator"] == mesh["operator"] and all(
            mesh["members"][n] == prior["members"][n] for n in ADDRESSES), "原成员回执不符")
        center = json.loads(check.private_file(check.STATE / "mesh-grants-5/receipt-47.json"))
        require(mesh["members"]["47"] == center, "本地角色或网络回执不符")
    journal = pc.journal_for(sides)
    require(not os.path.lexists(pc.journal_for(sides[::-1])), "已有反向连接回执")
    state = (json.loads(check.private_file(journal)) if os.path.lexists(journal) else
             dict(inventory=fingerprint, operation=str(uuid.uuid4()), sides=list(sides), routes={}))
    require(state["inventory"] == fingerprint and state["sides"] == list(sides), "历史连接身份不符")
    source = json.loads(check.crypt("decrypt", check.private_file(check.SEALED)))
    check.authenticate(source, cfg, check.call)
    for n, other in (sides, sides[::-1]):
        counts = check.read_member(source, members[n], members[other], check.call)
        if phase == "connect" and not state.get("peer"):
            require(counts == (0, 0), "已有连接或路由，拒绝接管")
    keys = {n: pc.scoped(source, members[n], phase, sides[0]) for n in sides}
    if phase == "connect":
        if not state.get("peer"):
            for n, other in (sides, sides[::-1]):
                query = {"RouteTableId": members[n]["TableId"],
                         "DestinationCidrBlock": members[other]["privateIp"] + "/32"}
                require(routes.route(keys[n], query, full=True) is None, "目标已存在路由")
        pc.connect(keys, members, state)
    else:
        routes.reconcile(keys, members, state, phase)


if __name__ == "__main__":
    try:
        require(len(sys.argv) == 5 and sys.argv[1] in ("--connect", "--routes", "--verify", "--rollback"),
                "需要阶段、两端编号和已核清单摘要")
        check.load_config()
        with open(check.STATE / "connection.lock", "rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            run(sys.argv[1][2:], tuple(sys.argv[2:4]), sys.argv[4])
    except check.Stop as exc:
        sys.exit(str(exc))
    except (Exception, KeyboardInterrupt) as exc:
        sys.exit("操作中止，需检查回执：" + type(exc).__name__)
