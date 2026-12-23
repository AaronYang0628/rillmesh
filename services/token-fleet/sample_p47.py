"""47 restricts /proc, /sys and /usr/bin. Open fixed counters before dropping UID."""
import http.client
import os
import re
import time

os.chdir("/")
files = {}
for key in ("stat", "meminfo", "loadavg", "pressure/memory", "uptime", "net/tcp"):
    files[key] = open("/proc/" + key, encoding="ascii")
for key in ("rx", "tx"):
    files[key] = open("/sys/class/net/eth0/statistics/" + key + "_bytes", encoding="ascii")
values = {}
for role, service in (("edge", "token-p47-edge"), ("direct", "haproxy")):
    base = f"/sys/fs/cgroup/system.slice/{service}.service"
    values[role + "Id"] = os.stat(base).st_ino
    for key in ("current", "peak", "max", "events"):
        files[role + "_" + key] = open(base + "/memory." + key, encoding="ascii")

os.setgroups([])
os.setgid(65534)
os.setuid(65534)
if os.getuid() != 65534 or os.getgid() != 65534:
    raise RuntimeError("unexpected sampler identity")


def read(key):
    files[key].seek(0)
    return files[key].read().strip()


while True:
    cpu = read("stat").splitlines()
    ticks = list(map(int, cpu[0].split()[1:9]))
    values.update(ticks=sum(ticks), idle=ticks[3]+ticks[4], cores=sum(l.startswith("cpu") for l in cpu)-1)
    for line in read("meminfo").splitlines():
        key, _, raw = line.partition(":")
        if key in ("MemAvailable", "MemTotal", "SwapFree", "SwapTotal"):
            values[key] = int(raw.split()[0]) * 1024
    values["load1"], values["load5"], values["load15"] = read("loadavg").split()[:3]
    values["pressure"] = read("pressure/memory").split()[1].split("=")[1]
    values["uptime"] = read("uptime").split()[0]
    values["tcp"] = sum(l.split()[1].endswith(":4D83") and l.split()[3] == "01"
                        for l in read("net/tcp").splitlines()[1:])
    values.update(rx=int(read("rx")), tx=int(read("tx")))
    for role in ("edge", "direct"):
        for field in ("current", "peak", "max"):
            key = role + "_" + field
            raw = read(key)
            values[key] = 0 if raw == "max" else int(raw)
        values[role + "_killed"] = dict(row.split() for row in read(role + "_events").splitlines())["oom_kill"]
    conn = http.client.HTTPConnection("127.0.0.1", 19844, timeout=3)
    conn.request("GET", "/metrics")
    response = conn.getresponse()
    if response.status != 200:
        raise RuntimeError("metrics unavailable")
    relay = [line for line in response.read(8192).decode("ascii").splitlines()
             if re.fullmatch(r"relay_((requests|failures|encoded|plain_bytes|wire_bytes|rejected)_total|inflight|peak_hour|limit|started_ms) [0-9]+", line)]
    conn.close()
    print("\n".join([*(f"{k} {v}" for k, v in values.items()), *relay, "END"]), flush=True)
    time.sleep(10)
