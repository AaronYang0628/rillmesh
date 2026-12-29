#!/home/meshoperator/.local/venvs/alidns/bin/python -IB
"""Bind just the two approved ECS private addresses to their activated peer."""
import fcntl
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import peer_connect as pc

check = pc.check
require = check.require


def request(members, state, name):
    a, b = state.get("sides", pc.SIDES)
    require(name in (a, b) and a != b, "未知路由端点")
    other = b if name == a else a
    return {"RegionId": check.REGION, "RouteTableId": members[name]["TableId"],
            "DestinationCidrBlock": str(ipaddress.IPv4Address(members[other]["privateIp"])) + "/32",
            "NextHopId": state["peer"], "NextHopType": "VpcPeer",
            "RouteEntryName": f"traffic-{name}-to-{other}-{state['operation'][:8]}"}


def route(key, spec, *, full=False):
    dest = ipaddress.IPv4Network(spec["DestinationCidrBlock"])

    def table_identity(row):
        # Implicit VPC routes can have an empty RouteEntryId. Their prefix
        # is unique within the table; this key is never used in a mutation.
        rid = row.get("RouteEntryId")
        if rid != "":
            return rid
        require(row.get("RouteTableId") == spec["RouteTableId"] and row.get("Type") == "System"
                and row.get("Status") == "Available", "无标识的非系统路由或状态不符")
        prefix = ipaddress.IPv4Network(row["DestinationCidrBlock"])
        require(prefix != dest, "目标地址已被系统路由占用")
        return f"system:{spec['RouteTableId']}:{prefix}"

    args = {"RouteTableId": spec["RouteTableId"], "MaxResult": 100, "IpVersion": "ipv4"}
    if not full:
        args["DestinationCidrBlock"] = spec["DestinationCidrBlock"]
    rows = check.query_rows(check.call, key, "DescribeRouteEntryList",
                            ("RouteEntrys", "RouteEntry"), table_identity if full else "RouteEntryId", **args)
    found = []
    for r in rows:
        require(r["RouteTableId"] == spec["RouteTableId"], "路由表不符")
        prefix = ipaddress.IPv4Network(r["DestinationCidrBlock"])
        if prefix == dest:
            found.append(r)
        else:
            require(full and (not prefix.prefixlen or not prefix.overlaps(dest)), "发现覆盖对端的其他路由")
    require(len(found) <= 1, "同目的路由不唯一")
    return found[0] if found else None


def owned(r, spec, rid):
    if not r or not rid:
        return False
    hops = r.get("NextHops", {}).get("NextHop", [])
    return (r.get("RouteEntryId") == rid and r.get("Type") == "Custom"
            and all(r.get(k) == spec[k] for k in ("RouteTableId", "DestinationCidrBlock", "RouteEntryName"))
            and len(hops) == 1 and hops[0].get("NextHopId") == spec["NextHopId"]
            and hops[0].get("NextHopType") == "VpcPeer")


def settled(key, spec, rid, deleting=False):
    for delay in (0, 1, 2, 3, 5, 8, 10):
        if delay:
            time.sleep(delay)
        r = route(key, spec)
        if r is None and deleting:
            return
        if r is not None:
            require(r["RouteEntryId"] == rid, "路由 ID 变化")
            if not deleting and r["Status"] == "Available":
                require(owned(r, spec, rid), "路由下一跳或标识不匹配")
                return
    raise check.Stop("路由未收敛")


def remove(key, spec, rid):
    current = route(key, spec)
    if not current:
        return
    require(owned(current, spec, rid) and current["Status"] == "Available", "回退对象不一致，停止删除")
    params = {"RegionId": check.REGION, "RouteTableId": spec["RouteTableId"],
              "RouteEntryId": rid, "NextHopId": spec["NextHopId"]}
    pc.send(key, pc.REMOVE, params, preview=True)
    require(route(key, spec) == current, "删除预检后路由已变化")
    pc.send(key, pc.REMOVE, params, preview=False)
    settled(key, spec, rid, deleting=True)


def reconcile(keys, members, state, mode):
    require(state.get("activated") is True and re.fullmatch("pcc-[a-z0-9]+", state["peer"]),
            "没有已激活的本次连接回执")
    sides = tuple(state.get("sides", pc.SIDES))
    require(len(sides) == 2 and set(sides) == set(keys) == set(members), "清单与路由两端不符")
    specs = {n: request(members, state, n) for n in sides}
    if mode == "rollback":
        for n in reversed(sides):
            if n in state["routes"]:
                remove(keys[n], specs[n], state["routes"][n])
                del state["routes"][n]
                pc.persist(state)
        return
    pc.confirm_pair(keys, members, state)
    missing = []
    for n in sides:
        row = route(keys[n], specs[n], full=True)
        if not row:
            require(n not in state["routes"] and n not in state.get("attempted", []), "已提交过的路由缺失")
            missing.append(n)
        else:
            require(owned(row, specs[n], state["routes"].get(n)) and row["Status"] == "Available",
                    "非本次路由或未就绪，拒绝覆盖")
    require(not missing or mode == "routes", "双向路由尚未齐备")
    for n in missing:
        form = dict(specs[n], ClientToken=pc.token(state, "pre-route-" + n))
        pc.send(keys[n], pc.ROUTE, form, preview=True)
        print(n, "主机路由预检通过。", flush=True)
    added = []
    try:
        for n in missing:
            pc.confirm_pair(keys, members, state)
            require(route(keys[n], specs[n], full=True) is None, "预检后出现其他路由")
            form = dict(specs[n], ClientToken=pc.token(state, "route-" + n))
            state.setdefault("attempted", []).append(n)
            pc.persist(state)
            try:
                rid = pc.send(keys[n], pc.ROUTE, form, preview=False)["RouteEntryId"]
            except Exception:
                # Do not replay a lost response. A unique per-operation name,
                # exact destination and peer must match before adopting a row.
                r = route(keys[n], specs[n])
                if not r or not owned(r, specs[n], r["RouteEntryId"]):
                    raise
                rid = r["RouteEntryId"]
            require(re.fullmatch("rte-[a-z0-9]+", rid), "缺少路由回执")
            state["routes"][n] = rid
            added.append(n)
            pc.persist(state)
            settled(keys[n], specs[n], rid)
            print(n, "对端 /32 路由已回读。", flush=True)
        for n in sides:
            r = route(keys[n], specs[n], full=True)
            require(owned(r, specs[n], state["routes"][n]) and r["Status"] == "Available",
                    "最终路由回读不符")
        print("两张路由表均已核实正确 /32、下一跳及 Available 状态。")
    except (Exception, KeyboardInterrupt):
        for n in reversed(added):
            try:
                remove(keys[n], specs[n], state["routes"][n])
                del state["routes"][n]
                pc.persist(state)
                print(n, "已撤回本次路由。", flush=True)
            except Exception:
                print(n, "回退未确认，请按本机回执核对。", flush=True)
        raise


def main():
    require(len(sys.argv) == 3 and sys.argv[1] in ("--routes", "--verify", "--rollback"), "需指定操作及清单摘要")
    mode = sys.argv[1][2:]
    cfg = check.load_config()
    with open(check.STATE / "connection.lock", "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        raw = check.private_file(check.STATE / "members.json")
        state = json.loads(check.private_file(pc.JOURNAL))
        require(cfg == json.loads(raw) and hashlib.sha256(raw).hexdigest() == state["inventory"] == sys.argv[2],
                "清单或回执变化")
        members = cfg["members"]
        require([members[n]["privateIp"] for n in pc.SIDES] == ["10.202.0.10", "10.203.0.10"],
                "主机地址不匹配")
        source = json.loads(check.crypt("decrypt", check.private_file(check.SEALED)))
        check.authenticate(source, cfg, check.call)
        for n, other in (pc.SIDES, pc.SIDES[::-1]):
            check.read_member(source, members[n], members[other], check.call)
        keys = {n: pc.scoped(source, members[n], mode) for n in pc.SIDES}
        reconcile(keys, members, state, mode)


if __name__ == "__main__":
    try:
        main()
    except check.Stop as exc:
        sys.exit(str(exc))
    except (Exception, KeyboardInterrupt) as exc:
        sys.exit("路由操作未确认：" + type(exc).__name__)
