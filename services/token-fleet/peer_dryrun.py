#!/home/meshoperator/.local/venvs/alidns/bin/python -IB
"""Single-purpose, fail-closed provider validation. No apply mode."""
import json
from pathlib import Path
import sys
from urllib.parse import parse_qsl

sys.path.insert(0, str(Path(__file__).resolve().parent))
import peer_check as check

ACTION = "CreateVpcPeerConnection"
HOST = "vpcpeer.aliyuncs.com"
VERSION = "2022-01-01"
KNOWN = {
    "OperationFailed.CdtNotOpened", "OperationFailed.CrossBorderCdtNotOpened",
    "OperationFailed.AcceptUserCdtNotOpened", "OperationFailed.AcceptUserCrossBorderCdtNotOpened",
    "IncorrectStatus.Vpc", "IncorrectStatus.AcceptingVpc", "ResourceAlreadyExist.VpcPeer",
    "ResourceAlreadyExist.RouterInterface", "QuotaExceeded.VpcPeerCountPerVpc", "UnsupportedRegion",
    "OperationFailed.CrossBusinessNotAllowed", "OperationDenied.OperateShareResource",
    "IncorrectBusinessStatus.VpcPeer", "IncorrectBusinessStatus.AcceptUserVpcPeer",
}


def form_for(members, sides=("115", "120")):
    a, b = (members[n] for n in sides)
    name = "traffic-" + "-".join(sides)
    return {"RegionId": check.REGION, "AcceptingRegionId": check.REGION,
            "VpcId": a["VpcId"], "AcceptingVpcId": b["VpcId"],
            "AcceptingAliUid": b["MemberRoleArn"].split(":")[3],
            "Name": name, "ClientToken": name + "-dryrun-v1", "DryRun": "true"}


def verify_form(request, runtime, expected):
    h = request.headers
    check.require(request.method == "POST" and request.protocol.lower() == "https"
                  and request.pathname == "/" and not request.query and not runtime.get("ignoreSSL")
                  and h.get("host") == HOST and h.get("x-acs-action") == ACTION
                  and h.get("x-acs-version") == VERSION
                  and h.get("content-type") == "application/x-www-form-urlencoded", "预检请求目标不符")
    raw = request.body.decode("ascii") if isinstance(request.body, bytes) else request.body
    fields = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
    check.require(len(fields) == len(expected) and dict(fields) == expected
                  and ("DryRun", "true") in fields, "预检参数不符")


def dry_run(key, members):
    from alibabacloud_tea_openapi.client import Client, DaraCore
    from alibabacloud_tea_openapi import utils_models as models
    from alibabacloud_tea_openapi.utils import Utils
    from darabonba.runtime import RuntimeOptions

    client = Client(models.Config(endpoint=HOST, region_id=check.REGION, protocol="https",
                                 connect_timeout=5000, read_timeout=10000, **key))
    params = models.Params(action=ACTION, version=VERSION, protocol="HTTPS", pathname="/",
                           method="POST", auth_type="AK", style="RPC", req_body_type="formData", body_type="json")
    form = form_for(members)
    req = models.OpenApiRequest(body=Utils.parse_to_map(form.copy()))
    # This standalone process only: inspect the final serialized form immediately
    # before the SDK sends it. Reject omissions, duplicates and second attempts.
    send = DaraCore.do_action
    sent = False

    def guarded(request, runtime):
        nonlocal sent
        check.require(not sent, "禁止重复发送预检")
        verify_form(request, runtime, form)
        sent = True
        return send(request, runtime)

    DaraCore.do_action = staticmethod(guarded)
    try:
        client.call_api(params, req, RuntimeOptions(autoretry=False))
    except Exception as exc:
        code = getattr(exc, "code", None)
        if sent and code == "DryRunOperation":
            return
        reason = code if code in KNOWN else check.error_category(exc)
        raise check.Stop(("已发送：" if sent else "未发送：") + reason) from None
    finally:
        DaraCore.do_action = staticmethod(send)
    raise check.Stop("未返回 DryRunOperation，停止并核对云端状态")


def preflight(cfg, source, api, submit):
    check.validate(cfg)
    members = cfg["members"]
    check.authenticate(source, cfg, api)
    for name, other in (("115", "120"), ("120", "115")):
        check.require(check.read_member(source, members[name], members[other], api) == (0, 0),
                      name + " 已存在匹配路由或对等连接")
    print("两端只读核验通过。", flush=True)
    session = "traffic-dryrun-115"
    policy = {"Version": "1", "Statement": [{"Effect": "Allow", "Action": ["vpc:" + ACTION], "Resource": "*"}]}
    grant = api(source, "AssumeRole", RoleArn=members["115"]["MemberRoleArn"],
                RoleSessionName=session, DurationSeconds=900, Policy=json.dumps(policy, separators=(",", ":")))
    key = check.verified_session(grant, members["115"], session, api)
    print("115 发起端预检会话已核实。", flush=True)
    submit(key, members)


def main():
    check.require(sys.argv[1:] == ["--dry-run"], "仅允许 --dry-run")
    cfg = check.load_config()
    source = json.loads(check.crypt("decrypt", check.private_file(check.SEALED)))
    preflight(cfg, source, check.call, dry_run)
    print("DryRunOperation：创建参数预检通过，未创建连接。")


if __name__ == "__main__":
    try:
        main()
    except check.Stop as exc:
        sys.exit(str(exc))
    except (Exception, KeyboardInterrupt):
        sys.exit("预检未确认，停止。")
