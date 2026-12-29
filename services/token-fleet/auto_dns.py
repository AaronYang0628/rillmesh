#!/usr/bin/env python3
"""Local operator switch. No Aliyun credentials; only the pinned CAS publisher can write."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import math
import os
from pathlib import Path
import re
import socket
import sys
import tempfile
import threading
import time
import uuid

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE if (HERE / "controller.py").exists() else HERE.parent / "token-secondary/control"))
import controller
from alidns_adapter import health
from fleet import FLEET, unique
from slb import read as read_sample

CONTROL = "/run/token-secondary-control/"
METRICS = Path("/run/uptime-traffic")
STORE = Path("/var/lib/token-auto-dns/state.json")
COOLDOWN = 1200000


def clock():
    return time.time_ns() // 1000000


def rpc(path, body=None):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(55 if body else 3)
        sock.connect(CONTROL + "rollout.sock")
        conn = http.client.HTTPConnection("localhost")
        conn.sock = sock
        try:
            raw = json.dumps(body, separators=(",", ":")).encode() if body else None
            conn.request("POST" if body else "GET", path, raw, {"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read(4096), object_pairs_hook=unique)
        finally:
            conn.close()


def snapshot(inv, now):
    d = controller._read_json_file(METRICS / "status.json")
    w = d["weights"]
    if (d["fleet"] != inv.revision or d["error"] is not None or not inv.valid_weights(w)
            or d["primary"] != inv.records["47"][0] or d["weighted"] is not True or d["ttl"] != 600
            or d["shares"] != w or d["enabled"] != {k: v > 0 for k, v in w.items()}
            or type(d["observedAt"]) is not int or not -2000 <= now - d["observedAt"] <= 300000):
        raise ValueError("unsafe snapshot")
    return d["observedAt"], w


def numeric(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("missing measurement")
    return value


def pressure(data, budget, now):
    at, rows, totals = data["at"], data["history"], data["totals"]
    if not (0 <= now - at <= 35000 and 18 <= len(rows) <= 360 and rows[-1]["at"] == at):
        raise ValueError("stale")
    rows = [r for r in rows if at - r["at"] < COOLDOWN]
    if (at - rows[0]["at"] < 170000 or any(not 0 < b["at"] - a["at"] <= 20000 for a, b in zip(rows, rows[1:]))
            or not 8 <= rows[-1]["limit"] == totals["originLimit"] <= 24
            or numeric(data["pressure"]) >= 1 or numeric(rows[-1]["available"]) < numeric(data["total"]) * .2
            or numeric(data["edge"]["current"]) >= numeric(data["edge"]["max"]) * .8):
        raise ValueError("missing capacity")
    series = []
    for r in rows:
        if not 8 <= r["limit"] <= 24:
            raise ValueError("unknown limit")
        series.append(max(numeric(r["tx"]) / budget, numeric(r["active"]) / r["limit"], numeric(r["cpu"]) / 100))
    recent = [r for r in rows if at - r["at"] < 180000]
    errors = any(numeric(r[k]) for r in recent for k in
                 ("failures", "originFailures", "rejected", "originRejected", "upstream", "invalid"))
    hot = True
    for i in range(3):
        window = [r for r in recent if (at - r["at"]) // 60000 == i]
        if len(window) < 5:
            raise ValueError("short sample")
        tx = sum(r["tx"] for r in window) / len(window) / budget
        busy = sum(r["active"] / r["limit"] for r in window) / len(window)
        hot &= max(tx, busy) >= .85
    load = max(sorted(series)[math.ceil(len(series)*.95)-1], series[-1],
               numeric(totals["originActive"]) / totals["originLimit"])
    return load, hot, not errors, at - rows[0]["at"] >= 1180000


def measurements(inv, now):
    result = {}
    for node in inv.nodes:
        if node.id not in inv.ids:
            continue
        prefix = {"47": "p47", "115": "secondary", "120": "wrq"}.get(node.id, node.id)
        try:
            if node.id == "47":
                web = read_sample(METRICS / "primary-load.json")
                if not 0 <= now - web["at"] <= 35000 or not all(web["totals"][k] == 1 for k in ("wgUp", "sshUp")):
                    continue
            data = read_sample(METRICS / (prefix + "-load.json"))
            result[node.id] = pressure(data, node.plannedMbps, now)
        except Exception:
            continue
    return result


def decide(state, stats, streak, now):
    weights = state["weights"]
    active = [k for k in weights if weights[k]]
    target = weights.copy()
    debts = {k: v.copy() for k, v in state["debts"].items()}
    def hold(msg):
        return msg, None, None
    if streak.get("47", 0) < 1 or "47" not in stats:
        return hold("主入口或备用线路状态不明，暂停调整")
    failed = [k for k in active if streak.get(k, 0) <= -3]
    if len(failed) > 1 or any(streak.get(k, 0) < 1 for k in active if k not in failed):
        return hold("正在复核入口健康状态")

    def room(k):
        return (k in stats and stats[k][2] and stats[k][0] < .65 and streak.get(k, 0) >= 3
                and k not in debts and weights[k] > 0)

    def cost(k):
        return max(.1, stats[k][0]) * (target[k] + 1) / weights[k]

    def transfer(source, count, emergency):
        for _ in range(count):
            choices = [k for k in active if k != source and (emergency or k != "47") and room(k)
                       and cost(k) <= .85 and (emergency or target[k] < int(weights[k]*1.25))]
            if not choices:
                break
            dest = min(choices, key=lambda k: (cost(k), k))
            target[dest] += 1
            target[source] -= 1

    if failed:
        source = failed[0]
        if len(active) < 3 or debts and source not in debts:
            return hold("故障涉及多个入口，请手动确认可用容量")
        transfer(source, weights[source], True)
        if target[source]:
            return hold("其他节点余量不足，无法安全接管全部流量")
        debt = debts.setdefault(source, {})
        for k in active:
            if target[k] > weights[k]:
                debt[k] = debt.get(k, 0) + target[k] - weights[k]
        return "连续三次健康检查失败，暂停分流", target, debts

    if debts:
        source = next(iter(debts))
        if streak.get(source, 0) < 5 or source not in stats or not stats[source][2] or stats[source][0] >= .65:
            return hold("等待故障节点连续五次检查通过且有余量")
        if now - state["since"] < (COOLDOWN if weights[source] else 600000):
            return hold("等待上次调整的 DNS 缓存过期")
        for _ in range(5):
            if source not in debts:
                break
            donor = max(debts[source], key=debts[source].get)
            if target[donor] <= 1:
                return hold("恢复比例异常，等待人工核对")
            target[donor] -= 1
            target[source] += 1
            debts[source][donor] -= 1
            if not debts[source][donor]:
                del debts[source][donor]
            if not debts[source]:
                del debts[source]
        return "故障节点已恢复，逐步接回流量", target, debts
    if now - state["since"] < COOLDOWN:
        return hold("观察当前比例，常规调整至少间隔 20 分钟")
    if any(k not in stats or not stats[k][3] or not stats[k][2] for k in active):
        return hold("等待连续负载数据和正常的网关状态")
    hot = [k for k in active if stats[k][1] and stats[k][0] >= .85 and weights[k] > 1]
    if len(hot) != 1:
        return hold("当前无需调整或多台同时繁忙")
    transfer(hot[0], min(5, weights[hot[0]]-1), False)
    if target == weights:
        return hold("没有合适的接收节点")
    return "带宽或并发持续偏高，分担部分流量", target, debts


class Auto:
    def __init__(self, inv=FLEET, path=STORE, call=rpc):
        self.inv, self.path, self.call = inv, path, call
        self.lock = threading.Lock()
        self.streak = {}
        self.last = 0
        self.state = dict(fleet=inv.revision, revision=1, enabled=False, history=[], weights=None,
                          since=0, debts={}, pending=False, awaiting=False, reason="手动分流")
        if os.path.lexists(path):
            saved = read_sample(path)
            if saved["fleet"] == inv.revision:
                self.state = saved
                if saved["pending"]:
                    self.stop("上次调整结果未确认，已交还手动控制")
                elif saved["enabled"]:
                    self.state["since"] = clock()

    def save(self, reason, before=None, after=None):
        d = self.state
        d["revision"] += 1
        d["reason"] = reason
        d["history"] = [{"at": clock(), "reason": reason, "from": before, "to": after}] + d["history"][:99]
        with tempfile.NamedTemporaryFile(dir=self.path.parent, mode="w", delete=False) as f:
            try:
                json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
                os.replace(f.name, self.path)
                fd = os.open(self.path.parent, os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            finally:
                Path(f.name).unlink(missing_ok=True)

    def stop(self, reason):
        self.state.update(enabled=False, debts={}, awaiting=False, pending=False)
        self.streak.clear()
        self.save(reason)

    def view(self):
        d = self.state
        return dict(enabled=d["enabled"], revision=d["revision"], fleet=self.inv.revision,
                    history=d["history"][:10], reason=d["reason"], paused=list(d["debts"]))

    def mode(self, change=None):
        with self.lock:
            if change is not None:
                if type(change) is not dict or type(change.get("enabled")) is not bool:
                    return 400, {}
                d = self.state
                if set(change) == {"enabled", "revision", "fleet"}:
                    if (change["fleet"] != self.inv.revision or type(change["revision"]) is not int
                            or change["revision"] != d["revision"]):
                        return 409, {}
                elif change["enabled"] or set(change) != {"enabled"}:
                    return 400, {}
                if not change["enabled"]:
                    self.stop("手动接管，保留当前比例")
                elif not d["enabled"]:
                    code, result = self.call("/status")
                    if code != 200 or result["enabled"] is not True or result["fleet"] != self.inv.revision:
                        return 423, {}
                    _, weights = snapshot(self.inv, clock())
                    d.update(enabled=True, weights=weights, since=clock(), awaiting=False, debts={}, pending=False)
                    self.streak.clear()
                    try:
                        self.save("开启自动分流，开始观察")
                    except Exception:
                        d["enabled"] = False
                        raise
            return 200, self.view()

    def tick(self):
        with self.lock:
            if not self.state["enabled"]:
                return
            rev = self.state["revision"]
        with ThreadPoolExecutor(max_workers=10) as pool:
            checks = dict(zip(self.inv.ids, pool.map(lambda k: health(k, self.inv), self.inv.ids)))
        now = clock()
        stats = measurements(self.inv, now)
        with self.lock:
            if self.state["enabled"] and self.state["revision"] == rev:
                self.evaluate(checks, stats, now)

    def evaluate(self, checks, stats, now):
        d = self.state
        if not d["enabled"]:
            return
        observed, w = snapshot(self.inv, now)
        if d["awaiting"] and observed <= d["since"]:
            d["reason"] = "等待云端采集确认新比例"
            return
        if w != d["weights"]:
            self.stop("外部分流设置已变化，已交还手动控制")
            return
        d["awaiting"] = False
        if not 0 < now - self.last <= 100000:
            self.streak.clear()
            d["since"] = now
        self.last = now
        for key, ok in checks.items():
            prev = self.streak.get(key, 0)
            self.streak[key] = max(0, prev)+1 if ok else min(0, prev)-1
        reason, target, debts = decide(d, stats, self.streak, now)
        d["reason"] = reason
        if not target:
            return
        if not self.inv.valid_weights(target):
            raise ValueError("invalid proposal")
        d["pending"] = True
        self.save("准备调整：" + reason, w, target)
        try:
            code, result = self.call("/apply", dict(fleet=self.inv.revision, expected=w, target=target,
                                                    requestId=str(uuid.uuid4())))
            if code != 200 or result.get("weights") != target:
                self.stop("发布未获确认，停止自动分流，请核对云端比例")
                return
        except Exception:
            self.stop("无法确认发布结果，停止自动分流，请核对云端比例")
            return
        d.update(weights=target, since=clock(), debts=debts, awaiting=True, pending=False)
        self.save(reason, w, target)

    def run(self):
        while True:
            try:
                self.tick()
            except Exception:
                with self.lock:
                    if self.state["enabled"]:
                        self.stop("监控数据或配置不可用，已停止自动分流")
            time.sleep(60)


class Handler(controller.RequestHandler):
    def handle_expect_100(self):
        self._reply(417, {})
        return False

    def handle_auto(self):
        if self.peer_uid != 65532:
            return self._reply(403, {})
        post = self.command == "POST"
        if self.path != ("/mode" if post else "/status"):
            return self._reply(404, {})
        change = None
        if post:
            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get_all("Transfer-Encoding") or len(lengths) != 1
                    or not re.fullmatch("[1-9][0-9]{0,2}", lengths[0])
                    or self.headers.get_all("Content-Type") != ["application/json"]):
                return self._reply(400, {})
            try:
                raw = self.rfile.read(int(lengths[0]))
                change = json.loads(raw, object_pairs_hook=unique)
                if not isinstance(change, dict) or len(raw) != int(lengths[0]):
                    return self._reply(400, {})
            except (ValueError, RecursionError, OSError):
                return self._reply(400, {})
        try:
            result = self.server.auto.mode(change)
        except Exception:
            result = 503, {}
        self._reply(*result)

    do_GET = do_POST = handle_auto


if __name__ == "__main__":
    sock = controller.activated_socket_from_systemd()
    if (socket.gethostname() != "gateway-controller" or sock.getsockname() != CONTROL + "auto-dns.sock"
            or os.getuid() != 65532 or os.getgid() != 65532 or os.getgroups()):
        sys.exit("wrong control boundary")
    with controller.ActivatedUnixHTTPServer(sock) as server:
        server.RequestHandlerClass = Handler
        server.auto = Auto()
        threading.Thread(target=server.auto.run, daemon=True).start()
        server.serve_forever()
