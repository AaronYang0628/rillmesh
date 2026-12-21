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


def select(cfg, sides):
    require(sides in PAIRS, "未登记的连接方向")
    members = cfg["members"]
    require(set(members) == set(ADDRESSES) and
            re.fullmatch("acs:ram::[0-9]{10,20}:user/traffic-vpc-ops", cfg["operator"]), "清单范围不符")
    owners = {cfg["operator"].split(":")[3]}
    for name, address in ADDRESSES.items():
        m = members[name]
        require(m["Node"] == name and m["privateIp"] == address
                and re.fullmatch("acs:ram::[0-9]{10,20}:role/traffic-vpc-peer", m["MemberRoleArn"]),
                "账号或主机不符")
        owners.add(m["MemberRoleArn"].split(":")[3])
    require(len(owners) == len(members)+1, "账号重复")
    for attr, prefix in (("TableId", "vtb"), ("GroupId", "sg"), ("SwitchId", "vsw"), ("VpcId", "vpc")):
        values = {m[attr] for m in members.values()}
        require(len(values) == len(members) and all(re.fullmatch(prefix+r"-[a-z0-9]{10,32}", v) for v in values),
                "网络标识重复或错误")
    require(members[sides[0]]["AccessMode"] == "Request" and members[sides[1]]["AccessMode"] == "Accept",
            "连接方向不在授权内")
    return {n: members[n] for n in sides}


def run(phase, sides, fingerprint):
    cfg = check.load_config()
    raw = check.private_file(check.STATE / "mesh-members.json")
    require(hashlib.sha256(raw).hexdigest() == fingerprint, "新清单版本不匹配")
    mesh = json.loads(raw)
    require(mesh["operator"] == cfg["operator"] and
            all(mesh["members"][n] == row for n, row in cfg["members"].items()), "原两端身份发生变化")
    members = select(mesh, sides)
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
