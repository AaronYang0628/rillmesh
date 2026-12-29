"""Collect read-only scheduler metrics on fixed hosts; never pass raw SSH output to Traffic."""
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import slb_stage as stage

RUNTIME = Path("/run/uptime-traffic")
WINDOWS = (5, 15, 20, 60)
TOTALS = ("queued", "rejected")
PEER = ("requests", "diverted", "backend_503", "transport_failures")

# No files installed on the gateway. One bounded response per tick, over
# the pinned management channel. EOF or a stalled controller ends the reader.
REMOTE = r'''
import csv,hashlib,http.client,io,json,os,pathlib,signal,socket,subprocess,sys
P=pathlib.Path
name,service,digest=sys.argv[1:]
def prop(unit,key):
    return subprocess.check_output(["systemctl","show",unit,"-p",key,"--value"],timeout=3,text=True).strip()
def mode():
    if name=="47":
        cfg=P("/etc/haproxy/haproxy.cfg").read_bytes()
        if (prop("haproxy","ActiveState")!="active" or
            hashlib.sha256(cfg).hexdigest()!=P("/etc/token-primary/accepted.sha256").read_text().strip()
            or b"use_backend token47_compression " not in cfg):
            return "unknown"
        if b"23443" not in cfg:return "direct"
        if b"use_backend token47_scheduler " not in cfg:return "unknown"
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as cli:
            cli.settimeout(2)
            cli.connect("/run/haproxy-master.sock")
            cli.sendall(b"@1 show stat\nquit\n")
            cli.shutdown(socket.SHUT_WR)
            with cli.makefile("r") as stream:
                rows=csv.DictReader(io.StringIO(stream.read(262144).lstrip("# ")))
                status={(r["pxname"],r["svname"]):r["status"].split()[0] for r in rows if r.get("status")}
        return "slb" if (status["token47_scheduler","front"]=="UP" and
                         status["token47_compression","edge"]=="UP") else "direct"
    pid=int(prop(service+"-direct","MainPID"))
    if pid<=1:return "unknown"
    args=(P("/proc")/str(pid)/"cmdline").read_bytes().split(b"\0")[:-1]
    expected=[("/opt/"+service+"/candidate/token-direct").encode(),b"-direct-test" if name=="115" else b"-dedicated"]
    if args==expected:return "direct"
    if args==expected+[b"-slb"]:
        if not P("/etc/traffic-slb/public-enabled").exists():
            return "direct"
        return "slb"
    return "unknown"
def sample():
    if hashlib.sha256(P("/etc/traffic-slb/routes.json").read_bytes()).hexdigest()!=digest:
        raise ValueError()
    state=json.loads(P("/run/traffic-slb/state.json").read_bytes())
    gen=prop("traffic-slb","InvocationID")
    conn=http.client.HTTPConnection("127.0.0.1",23444,timeout=2)
    try:
        conn.request("GET","/metrics")
        response=conn.getresponse()
        buf=response.read(8193)
        if response.status!=200 or len(buf)>8192:raise ValueError()
    finally:
        conn.close()
    if gen!=prop("traffic-slb","InvocationID"):raise ValueError()
    return [mode(),gen,state["fleet"],state["at"],{k:v["weight"] for k,v in state["nodes"].items()},buf.decode("ascii")]
while True:
    signal.alarm(30)
    if sys.stdin.buffer.readline(3)!=b"?\n":break
    signal.alarm(12)
    try: print(json.dumps(sample(),separators=(",",":")),flush=True)
    except Exception: print("null",flush=True)
'''


def number(x, upper=2**53-1):
    if type(x) is not int or not 0 <= x <= upper:
        raise ValueError("invalid counter")
    return x


def parse(data, cfg, now):
    mode, generation, fleet, at, weights, text = data
    ids = cfg["members"]
    if (mode not in ("direct", "slb", "unknown") or not re.fullmatch("[a-f0-9]{32}", generation)
            or fleet != cfg["fleet"] or set(weights) != set(ids) or not 0 < number(at) <= now + 2000):
        raise ValueError("unverified front")
    values = {}
    for line in text.splitlines():
        label, raw = line.split()
        if label in values or not re.fullmatch("[0-9]{1,16}", raw):
            raise ValueError("invalid sample")
        values[label] = number(int(raw))
    counters = {k:values.pop(f"slb_{k}_total") for k in TOTALS}
    gauges = {"waiting":values.pop("slb_waiting"), "nodes":{}}
    for k in ids:
        suffix = '{node="' + k + '"}'
        gauges["nodes"][k] = {"ready":number(values.pop("slb_ready"+suffix), 1),
                              "inflight":values.pop("slb_inflight"+suffix), "weight":number(weights[k], 100)}
        for metric in PEER:
            counters[f"{k}:{metric}"] = values.pop(f"slb_{metric}_total"+suffix)
    if values:
        raise ValueError("unexpected metrics")
    return generation, counters, dict(mode=mode, feedAt=at, **gauges)


def project(history, cfg, data, now):
    generation, counters, gauges = parse(data, cfg, now)
    if history:
        last, gen, prev = history[-1]
        if (not 0 < now-last <= 35000 or gen != generation or
                any(counters[k] < v for k,v in prev.items())):
            history.clear()
    history.append((now,generation,counters))
    while now-history[0][0] > 3600000:
        history.popleft()
    windows = {}
    for minutes in WINDOWS:
        start, _, base = next(row for row in history if row[0] >= now-minutes*60000)
        if start == now:
            continue
        delta = {k:v-base[k] for k,v in counters.items()}
        nodes = {k:{m:delta[f"{k}:{m}"] for m in PEER} for k in cfg["members"]}
        windows[str(minutes)] = dict(since=start, nodes=nodes, **{k:delta[k] for k in TOTALS})
    return dict(fleet=cfg["fleet"], local=cfg["local"], at=now, windows=windows, **gauges)


def publish(slot, value):
    with tempfile.NamedTemporaryFile(dir=RUNTIME,delete=False) as out:
        try:
            out.write(stage.encoded(value))
            out.flush()
            os.fchmod(out.fileno(),0o644)
            os.replace(out.name,RUNTIME/f"slb-{slot}.json")
        finally:
            Path(out.name).unlink(missing_ok=True)


def run(slot):
    if socket.gethostname()!="gateway-controller" or os.getuid()!=1000 or slot not in stage.NODES:
        raise ValueError("unknown host")
    alias, address, service, hostname = stage.metadata(slot)
    path=stage.CONF/f"routes-{slot}.json"
    cfg=stage.slb.read(path)
    if cfg != stage.routes(stage.slb.load(),slot,cfg["members"][1:]):
        raise ValueError("route mismatch")
    digest=hashlib.sha256(stage.encoded(cfg)).hexdigest()
    command=f'''set -eu
test "$(hostname)" = {hostname}
test "$(id -u)" = 0
test "$(ip -4 -o addr show dev eth0 | awk '{{print $4}}')" = {address}/20
exec /usr/bin/python3 -IB -u -c {shlex.quote(REMOTE)} {slot} {service} {digest}'''
    history=deque(maxlen=365)
    args=[*stage.SSH,"-oServerAliveInterval=8","-oServerAliveCountMax=2",alias,command]
    with subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL) as ssh:
        try:
            while True:
                start=time.monotonic()
                if cfg!=stage.slb.read(path) or stage.slb.load().revision!=cfg["fleet"]:
                    raise ValueError("inventory changed")
                signal.alarm(20)
                ssh.stdin.write(b"?\n")
                ssh.stdin.flush()
                line=ssh.stdout.readline(12289)
                signal.alarm(0)
                if not line.endswith(b"\n") or len(line)>12288:
                    raise ValueError("invalid frame")
                data=json.loads(line)
                if data is None:
                    history.clear()
                    publish(slot,dict(local=slot,fleet=cfg["fleet"],unavailable=True))
                else:
                    publish(slot,project(history,cfg,data,time.time_ns()//1000000))
                time.sleep(max(0,10-(time.monotonic()-start)))
        finally:
            ssh.terminate()


if __name__=="__main__":
    try:
        run(sys.argv[1])
    except Exception as error:
        sys.exit("scheduler observer unavailable: "+type(error).__name__)
