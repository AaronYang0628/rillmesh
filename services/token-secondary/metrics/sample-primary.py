"""Read the fixed HAProxy web_https frontend, Web paths and host counters."""
import csv
import io
from pathlib import Path
import socket
import time

GROUP = Path("/sys/fs/cgroup/system.slice/haproxy.service")


def haproxy():
    # The master socket is local and privileged. No arguments, request data
    # or browser input ever enter the command; do not forward raw CSV.
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stream:
        stream.settimeout(3)
        stream.connect("/run/haproxy-master.sock")
        stream.sendall(b"@1 show stat\nquit\n")
        stream.shutdown(socket.SHUT_WR)
        with stream.makefile("r") as reply:
            data = reply.read(256 * 1024)
    rows = {(r["pxname"], r["svname"]): r for r in csv.DictReader(io.StringIO(data.lstrip("# ")))}
    front = rows["web_https", "FRONTEND"]
    wg = rows["web_https_backend", "origin-host_wg"]
    ssh = rows["web_https_backend", "origin-host_ssh"]
    if front["mode"] != "tcp" or front["status"] != "OPEN":
        raise ValueError("unexpected frontend")
    return {
        "tcp": int(front["scur"]), "connections": int(front["conn_tot"]),
        "peakConnections": int(front["smax"]), "bytesIn": int(front["bin"]),
        "bytesOut": int(front["bout"]), "wgUp": int(wg["status"] == "UP"),
        "sshUp": int(ssh["status"] == "UP"), "wgCurrent": int(wg["scur"]),
        "sshCurrent": int(ssh["scur"]),
    }


def sample():
    cpu = Path("/proc/stat").read_text().splitlines()
    ticks = [int(x) for x in cpu[0].split()[1:9]]
    memory = {line.split(":")[0]: int(line.split()[1]) * 1024
              for line in Path("/proc/meminfo").read_text().splitlines()
              if line.startswith(("MemTotal:", "MemAvailable:", "SwapTotal:", "SwapFree:"))}
    load = Path("/proc/loadavg").read_text().split()[:3]
    events = dict(line.split() for line in (GROUP / "memory.events").read_text().splitlines())
    limit = (GROUP / "memory.max").read_text().strip()
    values = {
        **memory, **haproxy(), "ticks": sum(ticks), "idle": ticks[3]+ticks[4],
        "cores": sum(line.startswith("cpu") for line in cpu)-1,
        "load1": load[0], "load5": load[1], "load15": load[2],
        "pressure": Path("/proc/pressure/memory").read_text().split()[1].split("=")[1],
        "uptime": Path("/proc/uptime").read_text().split()[0],
        "edgeId": GROUP.stat().st_ino, "edge_killed": events["oom_kill"],
        "edge_current": int((GROUP / "memory.current").read_text()),
        "edge_peak": int((GROUP / "memory.peak").read_text()),
        "edge_max": 0 if limit == "max" else int(limit),
    }
    for direction in ("rx", "tx"):
        values[direction] = int(Path("/sys/class/net/eth0/statistics", direction+"_bytes").read_text())
    return values


if __name__ == "__main__":
    while True:
        print("\n".join(f"{key} {value}" for key, value in sample().items()), "END", sep="\n", flush=True)
        time.sleep(10)
