#!/home/meshoperator/.local/venvs/alidns/bin/python -IB
"""One owner-approved Hangzhou peer. Both endpoints are fixed by the receipts."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import peer_check as check
import peer_dryrun as dry

JOURNAL = check.STATE / "hangzhou-115-120.json"
SIDES = ("115", "120")
ACCEPT = "AcceptVpcPeerConnection"
ROUTE = "CreateRouteEntry"
REMOVE = "DeleteRouteEntry"
require = check.require


def persist(state):
    """Only numeric identifiers, rollback references and operation status; never credentials."""
    with tempfile.NamedTemporaryFile(mode="w", dir=check.STATE, delete=False) as out:
        tmp = Path(out.name)
        try:
            json.dump(state, out, separators=(",", ":"))
            out.flush()
            os.fsync(out.fileno())
            destination = journal_for(tuple(state["sides"])) if "sides" in state else JOURNAL
            os.replace(tmp, destination)
            fd = os.open(check.STATE, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            tmp.unlink(missing_ok=True)


def journal_for(sides):
    require(len(sides) == 2 and sides[0] != sides[1] and
            all(re.fullmatch(r"47|115|120|e(?:0[4-9]|[1-9][0-9])", name) for name in sides),
            "invalid pair")
    return check.STATE / ("hangzhou-" + "-".join(sides) + ".json")


def scoped(source, m, phase, initiator="115"):
    statements = [{"Effect": "Allow", "Action": check.READS, "Resource": "*"}]
    if phase == "connect":
        action = dry.ACTION if m["Node"] == initiator else ACCEPT
        statements.append({"Effect": "Allow", "Action": ["vpc:" + action], "Resource": "*"})
    elif phase in ("routes", "rollback"):
        account = m["MemberRoleArn"].split(":")[3]
        table = f"acs:vpc:{check.REGION}:{account}:routetable/{m['TableId']}"
        actions = ["vpc:" + REMOVE] if phase == "rollback" else ["vpc:" + ROUTE, "vpc:" + REMOVE]
        statements.append({"Effect": "Allow", "Action": actions, "Resource": table})
    name = "traffic-" + phase + "-" + m["Node"]
    grant = check.call(source, "AssumeRole", RoleArn=m["MemberRoleArn"], RoleSessionName=name,
                       DurationSeconds=900, Policy=json.dumps({"Version": "1", "Statement": statements},
                                                              separators=(",", ":")))
    return check.verified_session(grant, m, name, check.call)


def send(key, action, values, *, preview):
    """RPC with an explicit DryRun choice and no automatic mutation retries."""
    from alibabacloud_tea_openapi.client import Client
    from alibabacloud_tea_openapi import utils_models as models
    from alibabacloud_tea_openapi.utils import Utils
    from darabonba.runtime import RuntimeOptions

    require(action in (dry.ACTION, ACCEPT, ROUTE, REMOVE) and type(preview) is bool
            and "DryRun" not in values and key.get("security_token"), "请求不符合约束")
    peering = action in (dry.ACTION, ACCEPT)
    endpoint, version = ((dry.HOST, dry.VERSION) if peering else check.API["DescribeRouteEntryList"])
    client = Client(models.Config(endpoint=endpoint, region_id=check.REGION, protocol="https",
                                  connect_timeout=5000, read_timeout=12000, **key))
    params = models.Params(action=action, version=version, protocol="HTTPS", pathname="/",
                           method="POST", auth_type="AK", style="RPC", req_body_type="formData", body_type="json")
    fields = {**values, "DryRun": "true" if preview else "false"}
    req = (models.OpenApiRequest(body=Utils.parse_to_map(fields)) if peering
           else models.OpenApiRequest(query=Utils.query(fields)))
    require((req.body if peering else req.query) == fields, "SDK 参数不符")
    try:
        result = client.call_api(params, req, RuntimeOptions(autoretry=False))["body"]
    except Exception as exc:
        code = getattr(exc, "code", None)
        if preview and code == "DryRunOperation":
            return
        safe = dry.KNOWN | {"InvalidCidrBlock.Malformed", "InvalidCIDRBlock.Duplicate",
                            "IncorrectStatus.VpcPeer", "OperationFailed.RouteEntryConflict",
                            "ResourceNotFound.InstanceId", "IllegalParam.CidrBlock"}
        reason = code if code in safe else check.error_category(exc)
        raise check.Stop(action + (" 预检：" if preview else "：") + reason) from None
    require(not preview, action + " 预检结果不明确，请回读")
    return result


def token(state, label):
    return str(uuid.uuid5(uuid.UUID(state["operation"]), label))


def find_pair(key, members, sides=SIDES):
    a, b = (members[n] for n in sides)
    rows = check.query_rows(check.call, key, "ListVpcPeerConnections", ("VpcPeerConnects",), "InstanceId",
                            VpcId=[a["VpcId"], b["VpcId"]], MaxResults=100)
    require(len(rows) <= 1, "匹配到多条对等连接")
    if not rows:
        return None
    row = rows[0]
    require(row["RegionId"] == row["AcceptingRegionId"] == check.REGION
            and row["Vpc"]["VpcId"] == a["VpcId"] and row["AcceptingVpc"]["VpcId"] == b["VpcId"]
            and str(row["OwnerId"]) == a["MemberRoleArn"].split(":")[3]
            and str(row["AcceptingOwnerUid"]) == b["MemberRoleArn"].split(":")[3]
            and re.fullmatch("pcc-[a-z0-9]+", row["InstanceId"]), "连接方向、所有者或地域不匹配")
    return row


def confirm_pair(keys, members, state, *, accepting=False):
    """Bounded readback of an asynchronous operation, never repeat the write."""
    sides = tuple(state.get("sides", SIDES))
    ready = {"Activated", "Accepting"} if accepting else {"Activated"}
    for delay in (0, 1, 2, 3, 5, 8, 10):
        if delay:
            time.sleep(delay)
        pair = [find_pair(keys[n], members, sides) for n in sides]
        for row in pair:
            if row is not None:
                require(row["InstanceId"] == state["peer"] and
                        row["Status"] in ("Creating", "Accepting", "Updating", "Activated"),
                        "连接标识或状态不符合预期")
        if all(pair) and pair[0]["Status"] == pair[1]["Status"] and pair[0]["Status"] in ready:
            require(pair[0].get("Name") == "traffic-" + "-".join(sides), "发起端连接名称不符")
            if pair[0]["Status"] == "Activated":
                require(all(r.get("BizStatus") == "Normal" for r in pair), "对等连接商业状态未确认")
            return pair[0]["Status"]
    raise check.Stop("对等连接状态尚未收敛，禁止重复提交")


def connect(keys, members, state):
    sides = tuple(state.get("sides", SIDES))
    first, second = sides
    require(set(keys) == set(members) == set(sides) and first != second, "成员与本次连接不符")
    if not state.get("peer"):
        require(not state.get("creating"), "先核对上一次发起请求")
        require(all(find_pair(keys[n], members, sides) is None for n in sides), "已有对等连接，不接管")
        form = dry.form_for(members, sides)
        del form["DryRun"]
        form["ClientToken"] = token(state, "pre-create")
        send(keys[first], dry.ACTION, form, preview=True)
        form["ClientToken"] = token(state, "create")
        state["creating"] = True
        persist(state)
        result = send(keys[first], dry.ACTION, form, preview=False)
        require(re.fullmatch("pcc-[a-z0-9]+", result["InstanceId"]), "创建回执缺少连接标识")
        state["peer"] = result["InstanceId"]
        persist(state)
        print(first, "已收到创建回执。", flush=True)
    status = confirm_pair(keys, members, state, accepting=True)
    if status == "Accepting":
        require(not state.get("accepting"), "先核对上次接收结果")
        form = {"InstanceId": state["peer"], "ClientToken": token(state, "pre-accept")}
        send(keys[second], ACCEPT, form, preview=True)
        require(confirm_pair(keys, members, state, accepting=True) == "Accepting", "接收前连接状态变化")
        form["ClientToken"] = token(state, "accept")
        state["accepting"] = True
        persist(state)
        send(keys[second], ACCEPT, form, preview=False)
        print(second, "已收到接收回执。", flush=True)
    confirm_pair(keys, members, state)
    state["activated"] = True
    persist(state)
    print("两端回读：Activated / Normal。")


def run(phase, fingerprint):
    cfg = check.load_config()
    require(hashlib.sha256(check.private_file(check.STATE / "members.json")).hexdigest() == fingerprint
            and cfg == json.loads(check.private_file(check.STATE / "members.json")), "成员清单版本变化")
    members = cfg["members"]
    require([members[n]["privateIp"] for n in SIDES] == ["10.202.0.10", "10.203.0.10"],
            "主机地址与授权不符")
    state = (json.loads(check.private_file(JOURNAL)) if os.path.lexists(JOURNAL)
             else {"operation": str(uuid.uuid4()), "inventory": fingerprint, "routes": {}})
    require(state["inventory"] == fingerprint, "历史清单不匹配")
    source = json.loads(check.crypt("decrypt", check.private_file(check.SEALED)))
    check.authenticate(source, cfg, check.call)
    for n, other in (SIDES, SIDES[::-1]):
        counts = check.read_member(source, members[n], members[other], check.call)
        if phase == "connect" and not state.get("peer"):
            require(counts == (0, 0), "已存在目标主机路由或对等连接")
    keys = {n: scoped(source, members[n], phase) for n in SIDES}
    if phase == "connect":
        connect(keys, members, state)
    else:
        require(state.get("peer"), "无本次连接回执")
        print("两端回读：" + confirm_pair(keys, members, state, accepting=True))


def main():
    require(len(sys.argv) == 3 and sys.argv[1] in ("--connect", "--verify"), "操作或清单摘要缺失")
    check.load_config()
    fd = os.open(check.STATE / "connection.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(sys.argv[1][2:], sys.argv[2])
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except check.Stop as exc:
        sys.exit(str(exc))
    except (Exception, KeyboardInterrupt) as exc:
        sys.exit("操作中止，先核对云端状态：" + type(exc).__name__)
