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

sys.path.insert(0, str(Path.home() / "Ops/docs/scripts/token-gateway"))
import probe


def counts(front, members):
    raw = stage.remote(front, """curl -q -fsS --noproxy '*' --max-time 3 \
http://127.0.0.1:23444/metrics""").decode("ascii")
    values = dict(line.split() for line in raw.splitlines())
    if any(values[f'slb_ready{{node="{k}"}}'] != "1" for k in members):
        raise ValueError("not ready")
    return {k: int(values[f'slb_requests_total{{node="{k}"}}']) for k in members}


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


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--front", choices=tuple(stage.NODES), required=True)
    actions = args.add_mutually_exclusive_group()
    actions.add_argument("--call", action="store_true", help="一次可能计费的 SSE 推理")
    actions.add_argument("--ws", action="store_true", help="鉴权后 WebSocket Ping/Pong")
    args.add_argument("--protocol", choices=("chat","responses"), default="responses")
    args.add_argument("--model")
    args.add_argument("--pad", action="store_true")
    opts = args.parse_args()
    if (opts.call != bool(opts.model) or (opts.pad and not opts.call) or
            (opts.model and not re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,128}", opts.model))):
        args.error("--call 需要明确指定 --model；--pad 仅适用于 --call")
    if socket.gethostname() != "72602-minipc" or os.getuid() != 1000:
        raise SystemExit("仅限 72602-minipc 运维终端。")
    headers = {}
    if opts.call or opts.ws:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise SystemExit("鉴权验收仅允许交互终端。")
        what = "一次可能计费的模型推理" if opts.call else "一次 WebSocket 握手及 Ping"
        if input(f"经隔离入口 {opts.front} 发送{what}？输入 yes 确认：").strip() != "yes":
            raise SystemExit("已取消。")
        warnings.simplefilter("error", getpass.GetPassWarning)
        key = getpass.getpass("专用测试用户 API Key（不回显）：").strip()
        if not key or not key.isascii() or not key.isprintable() or " " in key or key.startswith("tt-"):
            raise SystemExit("测试用户凭证格式无效。")
        headers["Authorization"] = "Bearer " + key
    config = stage.staged_routes(stage.slb.load(), opts.front)
    members = config["members"]
    before = counts(opts.front, members)
    with connect(opts.front) as client:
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
    after = counts(opts.front, members)
    delta = {k: after[k]-before[k] for k in members}
    if sorted(delta.values()) != [0]*(len(delta)-1)+[1]:
        raise SystemExit("无法唯一归属执行节点，请核对矩阵。不要重试推理。")
    worker = max(delta, key=delta.get)
    print(opts.front, "→", worker, "跨机" if worker != opts.front else "本机")


if __name__=="__main__":
    try:
        main()
    except (KeyboardInterrupt, Exception) as err:
        sys.exit(f"验收未确认（{type(err).__name__}），未自动重试。")
