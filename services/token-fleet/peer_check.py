#!/home/meshoperator/.local/venvs/alidns/bin/python -IB
"""Owner-run 47 enrollment and read-only verification of two pinned peer grants."""
import getpass
import ipaddress
import json
import logging
import os
from pathlib import Path
import pwd
import re
import resource
import socket
import stat
import subprocess
import sys
import tempfile
import warnings

STATE = Path("/home/meshoperator/.local/state/traffic-vpc-ops")
SEALED = STATE / "operator.cred"
REGION = "cn-example"
API = {
    "GetCallerIdentity": ("sts.cn-example.aliyuncs.com", "2015-04-01"),
    "AssumeRole": ("sts.cn-example.aliyuncs.com", "2015-04-01"),
    "DescribeVpcAttribute": ("vpc.cn-example.aliyuncs.com", "2016-04-28"),
    "DescribeVSwitchAttributes": ("vpc.cn-example.aliyuncs.com", "2016-04-28"),
    "DescribeRouteEntryList": ("vpc.cn-example.aliyuncs.com", "2016-04-28"),
    "DescribeSecurityGroupAttribute": ("ecs.cn-example.aliyuncs.com", "2014-05-26"),
    "ListVpcPeerConnections": ("vpcpeer.aliyuncs.com", "2022-01-01"),
}
READS = ["vpc:DescribeVpcAttribute", "vpc:DescribeVSwitchAttributes", "vpc:DescribeRouteEntryList",
         "ecs:DescribeSecurityGroupAttribute", "vpc:ListVpcPeerConnections"]


class Stop(Exception):
    """Only fixed diagnostic labels may reach the terminal."""


def require(ok, label):
    if not ok:
        raise Stop(label)


def private_file(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and
                stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 16384, "私有文件权限或大小异常")
        return stream.read(16385)


def validate(cfg):
    require(re.fullmatch(r"acs:ram::[0-9]{10,20}:user/traffic-vpc-ops", cfg["operator"]),
            "47 专用身份未固定")
    members = cfg["members"]
    require(set(members) == {"115", "120"}, "缺少成员")
    for name, mode in (("115", "Request"), ("120", "Accept")):
        m = members[name]
        require(m["Node"] == name and m["AccessMode"] == mode and
                re.fullmatch(r"acs:ram::[0-9]{10,20}:role/traffic-vpc-peer", m["MemberRoleArn"]),
                "成员角色或方向错误")
        for field, prefix in (("VpcId", "vpc"), ("SwitchId", "vsw"), ("TableId", "vtb"), ("GroupId", "sg")):
            require(re.fullmatch(prefix + r"-[a-z0-9]{10,32}", m[field]), "网络资源标识错误")
        require(ipaddress.IPv4Address(m["privateIp"]).is_private, "不是私网地址")
    ids = {cfg["operator"].split(":")[3]} | {m["MemberRoleArn"].split(":")[3] for m in members.values()}
    require(len(ids) == 3 and all(members["115"][k] != members["120"][k]
            for k in ("VpcId", "SwitchId", "TableId", "GroupId", "privateIp")), "账号或网络标识重复")


def crypt(direction, data):
    args = ["/usr/bin/systemd-creds", "--user", "--name=traffic-vpc-ops.json"]
    if direction == "encrypt":
        args.append("--with-key=host")
    result = subprocess.run(args + [direction, "-", "-"], input=data, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=15)
    require(result.returncode == 0 and result.stdout, "本机凭据保护不可用")
    return result.stdout


def save(key):
    raw = json.dumps(key).encode()
    sealed = crypt("encrypt", raw)
    require(crypt("decrypt", sealed) == raw, "本机凭据保护校验失败")
    with tempfile.NamedTemporaryFile(dir=STATE, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(sealed)
            f.flush()
            os.fsync(f.fileno())
            os.link(tmp, SEALED)  # Never replace another enrollment.
        finally:
            tmp.unlink(missing_ok=True)


def error_category(exc):
    """The SDK wraps transport errors; never format an exception or its request."""
    for _ in range(5):
        code = str(getattr(exc, "code", "")).lower()
        status = getattr(exc, "status_code", None)
        if code.startswith(("invalidaccesskey", "invalidsecuritytoken", "signaturedoesnotmatch")):
            return "认证失败"
        if code.startswith(("invalidtimestamp", "invalidsignaturedate", "requesttimetooskewed")):
            return "签名时间异常"
        if code.startswith(("forbidden", "accessdenied", "nopermission")) or status == 403:
            return "权限不足"
        if code.startswith("throttling") or status == 429:
            return "接口限流"
        if type(status) is int and 500 <= status < 600:
            return "云端服务暂不可用"
        kind = type(exc).__name__
        if kind in ("SSLError", "SSLCertVerificationError"):
            return "TLS 连接失败"
        if isinstance(exc, socket.gaierror) or kind == "NameResolutionError":
            return "域名解析失败"
        if isinstance(exc, TimeoutError) or kind in ("ConnectTimeout", "ReadTimeout", "Timeout"):
            return "请求超时"
        inner = getattr(exc, "inner_exception", None) or getattr(exc, "reason", None) or exc.__context__
        if not isinstance(inner, BaseException):
            if isinstance(exc, ConnectionError) or kind in ("ConnectionError", "ProxyError"):
                return "网络连接失败"
            break
        exc = inner
    return "接口未确认"


def call(key, action, **params):
    from alibabacloud_tea_openapi.client import Client
    from alibabacloud_tea_openapi import utils_models as models
    from alibabacloud_tea_openapi.utils import Utils
    from darabonba.runtime import RuntimeOptions

    endpoint, version = API[action]
    require(key.get("access_key_id") and key.get("access_key_secret"), "未提供专用凭据")
    config = models.Config(endpoint=endpoint, region_id=REGION, protocol="https",
                           access_key_id=key["access_key_id"], access_key_secret=key["access_key_secret"],
                           security_token=key.get("security_token"), connect_timeout=4000, read_timeout=8000)
    operation = models.Params(action=action, version=version, protocol="HTTPS", pathname="/",
                              method="POST", auth_type="AK", style="RPC", req_body_type="formData", body_type="json")
    if action == "ListVpcPeerConnections":
        params["VpcId"] = Utils.array_to_string_with_specified_style(params["VpcId"], "VpcId", "simple")
        request = models.OpenApiRequest(body=Utils.parse_to_map(params))
    else:
        request = models.OpenApiRequest(query=Utils.query(params))
    try:
        return Client(config).call_api(operation, request, RuntimeOptions(autoretry=False))["body"]
    except Exception as exc:
        raise Stop(action + "：" + error_category(exc)) from None


def authenticate(source, cfg, api):
    who = identify(source, api)
    require(who["IdentityType"] == "RAMUser" and who["Arn"] == cfg["operator"] and
            str(who["AccountId"]) == cfg["operator"].split(":")[3], "不是 47 的 traffic-vpc-ops，停止")


def identify(key, api):
    # Exactly one retry for a transient identity lookup. Never retry a
    # mismatched identity, permission error, role issuance or network change.
    try:
        return api(key, "GetCallerIdentity")
    except Stop as exc:
        if str(exc) not in {"GetCallerIdentity：请求超时", "GetCallerIdentity：网络连接失败",
                            "GetCallerIdentity：云端服务暂不可用"}:
            raise
    return api(key, "GetCallerIdentity")


def query_rows(api, key, action, path, identity, **filters):
    """NextToken is authoritative; some VPC endpoints omit TotalCount."""
    label = action + "：分页回读不完整"
    tokens = set()
    rows = {}
    total = None
    for _ in range(20):
        page = api(key, action, RegionId=REGION, **filters)
        token = page.get("NextToken")
        if "TotalCount" in page:
            count = page["TotalCount"]
            require(type(count) is int and count >= 0 and total in (None, count), label)
            total = count
        items = page
        for field in path:
            require(isinstance(items, dict), label)
            if field not in items and total == 0 and not rows and token in (None, ""):
                return []
            items = items.get(field)
        require(isinstance(items, list), label)
        for row in items:
            require(isinstance(row, dict), label)
            rid = identity(row) if callable(identity) else row.get(identity)
            require(isinstance(rid, str) and rid and rid not in rows, label)
            rows[rid] = row
        if token in (None, ""):
            require(total is None or total == len(rows), label)
            return list(rows.values())
        require(isinstance(token, str) and token.strip() and token not in tokens and items, label)
        tokens.add(token)
        filters["NextToken"] = token
    raise Stop(label)


def verified_session(grant, m, session, api):
    # AssumeRole can return role/<name>/<session>, whereas GetCallerIdentity
    # documents assumed-role/<name>/<session>. Pin the complete resource in
    # either representation, and bind the second response to this grant.
    role = m["MemberRoleArn"]
    expected = {role + "/" + session, role.replace(":role/", ":assumed-role/") + "/" + session}
    assumed = grant["AssumedRoleUser"]
    principal = assumed.get("AssumedRoleId", "")
    require(assumed.get("Arn") in expected and re.fullmatch(r"[0-9]+:" + re.escape(session), principal),
            "角色回读不匹配")
    c = grant["Credentials"]
    key = dict(access_key_id=c["AccessKeyId"], access_key_secret=c["AccessKeySecret"],
               security_token=c["SecurityToken"])
    require(all(key.values()), "临时授权不完整")
    who = identify(key, api)
    require(who.get("IdentityType") == "AssumedRoleUser", "临时身份类型不匹配")
    require(str(who.get("AccountId")) == role.split(":")[3], "临时身份账号不匹配")
    require(who.get("Arn") in expected, "临时身份角色或会话名不匹配")
    require(who.get("PrincipalId") == principal, "临时身份会话编号不匹配")
    return key


def read_member(source, m, peer, api):
    session = "traffic-check-" + m["Node"]
    # Intersect the member role with a read-only policy even if it permits writes.
    policy = {"Version": "1", "Statement": [{"Effect": "Allow", "Action": READS, "Resource": "*"}]}
    grant = api(source, "AssumeRole", RoleArn=m["MemberRoleArn"], RoleSessionName=session,
                DurationSeconds=900, Policy=json.dumps(policy, separators=(",", ":")))
    key = verified_session(grant, m, session, api)
    vpc = api(key, "DescribeVpcAttribute", RegionId=REGION, VpcId=m["VpcId"])
    require(vpc["VpcId"] == m["VpcId"] and vpc["RegionId"] == REGION and vpc["Status"] == "Available",
            "VPC 不匹配或未就绪")
    switch = api(key, "DescribeVSwitchAttributes", RegionId=REGION, VSwitchId=m["SwitchId"])
    require(switch["VpcId"] == m["VpcId"] and switch["VSwitchId"] == m["SwitchId"]
            and switch["RouteTable"]["RouteTableId"] == m["TableId"]
            and ipaddress.IPv4Address(m["privateIp"]) in ipaddress.IPv4Network(switch["CidrBlock"]),
            "交换机、地址或路由表与回执不符")
    group = api(key, "DescribeSecurityGroupAttribute", RegionId=REGION, SecurityGroupId=m["GroupId"])
    require(group["VpcId"] == m["VpcId"] and group["SecurityGroupId"] == m["GroupId"], "安全组与回执不符")
    target = peer["privateIp"] + "/32"
    routes = query_rows(api, key, "DescribeRouteEntryList", ("RouteEntrys", "RouteEntry"),
                        "RouteEntryId", RouteTableId=m["TableId"], DestinationCidrBlock=target, MaxResult=100)
    require(all(r.get("RouteTableId") == m["TableId"] and r.get("DestinationCidrBlock") == target
                for r in routes), "路由表或目的地址与查询不符")
    vpcs = [m["VpcId"], peer["VpcId"]]
    pairs = query_rows(api, key, "ListVpcPeerConnections", ("VpcPeerConnects",),
                       "InstanceId", VpcId=vpcs, MaxResults=100)
    require(all({p["Vpc"]["VpcId"], p["AcceptingVpc"]["VpcId"]} == set(vpcs)
                for p in pairs), "对等连接端点与查询不符")
    return len(routes), len(pairs)


def load_config():
    logging.disable(logging.CRITICAL)
    os.environ.pop("DEBUG", None)
    warnings.simplefilter("error", getpass.GetPassWarning)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    require(socket.gethostname() == "gateway-controller" and pwd.getpwuid(os.getuid()).pw_name == "meshoperator",
            "请在 gateway-controller 以 meshoperator 运行")
    meta = STATE.lstat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.getuid() and stat.S_IMODE(meta.st_mode) == 0o700,
            "专用目录权限异常")
    cfg = json.loads(private_file(STATE / "members.json"))
    validate(cfg)
    return cfg


def main():
    require(sys.argv[1:] in (["--setup"], ["--check"]), "请选择 --setup 或 --check")
    cfg = load_config()
    setup = sys.argv[1:] == ["--setup"] and not os.path.lexists(SEALED)
    if setup:
        require(sys.stdin.isatty() and sys.stderr.isatty(), "需要本人交互终端")
        print("仅限 47 的 traffic-vpc-ops。核对身份后使用本机用户密钥加密保存，仅做只读检查。")
        source = {"access_key_id": getpass.getpass("AccessKey ID（不回显）: ").strip(),
                  "access_key_secret": getpass.getpass("AccessKey Secret（不回显）: ").strip()}
        require(all(v.isascii() and v.isprintable() and " " not in v and 12 <= len(v) <= 128
                    for v in source.values()), "输入格式不正确")
    else:
        require(SEALED.exists(), "尚未配置专用身份")
        source = json.loads(crypt("decrypt", private_file(SEALED)))
    authenticate(source, cfg, call)
    if setup:
        save(source)
    print("47 专用身份已核实。", flush=True)
    ok = True
    for name, other in (("115", "120"), ("120", "115")):
        try:
            routes, pairs = read_member(source, cfg["members"][name], cfg["members"][other], call)
            print(f"{name} 只读核验通过；对端 /32 路由 {routes}，两端对等连接 {pairs}。", flush=True)
        except Stop as exc:
            ok = False
            print(f"{name}：{exc}", flush=True)
        except Exception:
            ok = False
            print(f"{name}：网络回读不完整。", flush=True)
    print("检查完成，未修改云网络。")
    return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Stop as exc:
        sys.exit(str(exc))
    except (Exception, KeyboardInterrupt):
        sys.exit("核验中止；未确认结果。")
