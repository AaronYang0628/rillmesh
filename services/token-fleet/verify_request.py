#!/usr/bin/env python3
"""Operator-only, one-shot acceptance via a pinned, isolated scheduler.

No public listener, HTTP proxy, redirect, retry, persisted user data or
credentials in arguments. One HTTP request for each explicit invocation.
"""
import argparse
import base64
from contextlib import contextmanager
import getpass
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import subprocess
import sys
import time
import warnings

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import slb_stage as stage
import slb_trial

sys.path.insert(0, str(HERE.parents[1] / "scripts/token-gateway"))
import probe


def counts(front, members, via=None, wait=0, *, attribution=False):
    expected = {via} if via else set(members)
    until = time.monotonic() + wait
    while True:
        raw = stage.remote(front, """systemctl show traffic-slb -p InvocationID --value
python3 -IB - <<'STATE'
import json,time
data=json.load(open('/run/traffic-slb/state.json'))
assert -2000 <= time.time()*1000-data['at'] < 15000
print(json.dumps([k for k,v in data['nodes'].items() if v['weight']]))
STATE
curl -q -fsS --noproxy '*' --max-time 3 http://127.0.0.1:23444/metrics""").decode("ascii")
        generation, enabled, *lines = raw.splitlines()
        values = dict(line.split() for line in lines)
        ready = {k for k in members if values[f'slb_ready{{node="{k}"}}'] == "1"}
        if attribution or ready == expected == set(json.loads(enabled)):
            return generation, {k: int(values[f'slb_requests_total{{node="{k}"}}']) for k in members}
        if time.monotonic() >= until:
            raise SystemExit("隔离调度就绪集合未确认，请核对面板，勿重复提交推理。")
        time.sleep(1)


@contextmanager
def directed(front, config, via):
    members = config["members"]
    generation, before = counts(front, members, wait=15)
    if via is None:
        yield generation, before, None
        return
    if via == front or via not in members or front not in stage.staged_routes(stage.slb.load(), via)["members"]:
        raise SystemExit("目标必须是双向验证的远端节点。")
    try:
        with slb_trial.hold(front, via, config["fleet"]) as expires:
            active, current = counts(front, members, via, wait=16)
            if (generation, before) != (active, current):
                raise SystemExit("已有其他验收请求或进程切换，未发起本次请求。")
            yield generation, before, expires
    finally:
        # Check that the ordinary feed restored all peers even on cancellation.
        try:
            counts(front, members, wait=25)
        except (SystemExit, Exception):
            print("常规候选尚未全部确认就绪，请核对面板，不要重发请求。", file=sys.stderr)


@contextmanager
def connect(front):
    alias, *_ = stage.metadata(front)
    pem = stage.remote(front, "cat /etc/traffic-slb/front.pem").decode("ascii")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_verify_locations(cadata=pem)
    # No listening socket, even on localhost. The SSH child only sees TLS.
    with tunnel(alias) as raw:
        raw.settimeout(12)
        with ctx.wrap_socket(raw, server_hostname=probe.HOST) as tls:
            if tls.getpeercert(binary_form=True) != ssl.PEM_cert_to_DER_cert(pem):
                raise ValueError("unexpected leaf")
            tls.settimeout(120)
            client = http.client.HTTPSConnection(probe.HOST, context=ctx)
            client.sock = tls
            client.auto_open = False
            try:
                yield client
            finally:
                client.close()


@contextmanager
def tunnel(alias):
    local, remote = socket.socketpair()
    with local, remote, subprocess.Popen(
        [*stage.SSH, "-W", "127.0.0.1:23443", alias],
        stdin=remote, stdout=remote, stderr=subprocess.DEVNULL,
    ) as proc:
        remote.close()
        try:
            yield local
        finally:
            proc.terminate()


def ws(client, headers):
    nonce = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
    accept = base64.b64encode(hashlib.sha1(
        (nonce+"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
    ).digest()).decode("ascii")
    headers.update({"Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Key": nonce,
                    "Sec-WebSocket-Version": "13", "OpenAI-Beta": "responses_websockets=2026-02-06"})
    client.sock.settimeout(12)
    client.request("GET", "/v1/responses", headers=headers)
    with client.getresponse() as response:
        if (response.status != 101 or response.getheader("Upgrade", "").lower() != "websocket"
                or "upgrade" not in [v.strip().lower() for v in response.getheader("Connection","").split(",")]
                or response.getheader("Sec-WebSocket-Accept") != accept):
            raise SystemExit(f"WebSocket 升级未通过，HTTP {response.status}，未重试。")
        # A masked ping tests both directions without sending a model request.
        data, mask = secrets.token_bytes(8), secrets.token_bytes(4)
        client.sock.sendall(b"\x89\x88"+mask+bytes(b ^ mask[i%4] for i,b in enumerate(data)))
        if response.fp.read(10) != b"\x8a\x08"+data:
            raise SystemExit("未确认 WebSocket Pong，未重试。")
        client.sock.sendall(b"\x88\x80"+secrets.token_bytes(4))
        print("WebSocket 101，双向 Ping/Pong 通过。")


def request(client, opts, headers):
    if opts.call:
        path, body = probe.payload(opts.model, opts.protocol, opts.pad)
        headers.update({"Content-Type":"application/json", "Accept":"text/event-stream"})
        start = time.monotonic()
        client.request("POST", path, body, headers)
        with client.getresponse() as response:
            probe.receive(response, start)
    elif opts.ws:
        ws(client, headers)
    else:
        client.request("GET", "/health", headers={"Accept":"application/json"})
        with client.getresponse() as response:
            if response.status != 200 or json.loads(response.read(4096)).get("status") != "ok":
                raise ValueError("bad health")
        print("隔离入口 TLS 1.3 与健康检查通过。")


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--front", choices=tuple(stage.NODES), required=True)
    args.add_argument("--via", choices=tuple(stage.NODES), help="仅在隔离验收中指定一个远端处理节点")
    actions = args.add_mutually_exclusive_group()
    actions.add_argument("--call", action="store_true", help="一次可能计费的 SSE 推理")
    actions.add_argument("--ws", action="store_true", help="鉴权后 WebSocket Ping/Pong")
    args.add_argument("--protocol", choices=("chat","responses"), default="responses")
    args.add_argument("--model")
    args.add_argument("--pad", action="store_true")
    opts = args.parse_args()
    if opts.via == opts.front:
        args.error("--via 必须是其他节点")
    if (opts.call != bool(opts.model) or (opts.pad and not opts.call) or
            (opts.model and not re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,128}", opts.model))):
        args.error("--call 需要明确指定 --model；--pad 仅适用于 --call")
    if socket.gethostname() != "gateway-controller" or os.getuid() != 1000:
        raise SystemExit("仅限 gateway-controller 运维终端。")
    headers = {}
    if opts.call or opts.ws:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise SystemExit("鉴权验收仅允许交互终端。")
        what = "一次可能计费的模型推理" if opts.call else "一次 WebSocket 握手及 Ping"
        route = opts.front + (" → " + opts.via if opts.via else "")
        if input(f"经隔离入口 {route} 发送{what}？输入 yes 确认：").strip() != "yes":
            raise SystemExit("已取消。")
        warnings.simplefilter("error", getpass.GetPassWarning)
        key = getpass.getpass("专用测试用户 API Key（不回显）：").strip()
        if not key or not key.isascii() or not key.isprintable() or " " in key or key.startswith("tt-"):
            raise SystemExit("测试用户凭证格式无效。")
        headers["Authorization"] = "Bearer " + key
    config = stage.staged_routes(stage.slb.load(), opts.front)
    members = config["members"]
    with directed(opts.front, config, opts.via) as (generation, before, expires):
        with connect(opts.front) as client:
            if expires is not None:
                if (counts(opts.front, members, opts.via) != (generation, before)
                        or expires - slb_trial.now_ms() < 10000):
                    raise SystemExit("定向窗口已变化，未发送。")
            request(client, opts, headers)
    current, after = counts(opts.front, members, attribution=True)
    delta = {k: after[k]-before[k] for k in members}
    if generation != current or sorted(delta.values()) != [0]*(len(delta)-1)+[1]:
        raise SystemExit("无法唯一归属执行节点，请核对矩阵。不要重试推理。")
    worker = max(delta, key=delta.get)
    print(opts.front, "→", worker, "跨机" if worker != opts.front else "本机")
    if opts.via and worker != opts.via:
        raise SystemExit("实际节点与目标不符，验收未通过，勿重复提交推理。")


if __name__=="__main__":
    try:
        main()
    except (KeyboardInterrupt, Exception) as err:
        sys.exit(f"验收未确认（{type(err).__name__}），未自动重试。")
