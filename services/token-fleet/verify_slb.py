"""Temporary minipc -> real edges over pinned SSH. No public ingress changes."""
import contextlib
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import slb

TARGETS = (("47", "ecs-99", "47.110.67.161", 23001),
           ("115", "ecs-lc-99", "115.29.224.174", 23002),
           ("120", "ecs-wrq-99", "120.55.74.105", 23003))
SSH = ["/usr/bin/ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=6", "-oStrictHostKeyChecking=yes",
       "-oHostKeyAlgorithms=ssh-ed25519", "-oForwardAgent=no", "-oExitOnForwardFailure=yes",
       "-oUpdateHostKeys=no", "-oControlPath=none"]


def check(inventory, alias, slot, address):
    cfg = subprocess.check_output(SSH + ["-G", alias], text=True, timeout=6).splitlines()
    if (inventory.records[slot][0] != address or
            not {"user root", "hostname " + address, "port 22"} <= set(cfg) or
            any(line.startswith(("localforward ", "remoteforward ", "proxyjump ", "proxycommand ")) for line in cfg)):
        raise RuntimeError("unverified peer")


def verify(binary):
    if socket.gethostname() != "72602-minipc" or os.getuid() == 0:
        raise RuntimeError("use operator account on 72602-minipc")
    inventory = slb.load()
    if inventory.ids != tuple(row[0] for row in TARGETS):
        raise RuntimeError("review the live test membership first")
    subprocess.run(["sh", HERE.parent / "token-wrq/check-alias"], check=True, timeout=8)
    for slot, alias, address, _ in TARGETS:
        check(inventory, alias, slot, address)
    with contextlib.ExitStack() as stack:
        folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp/opencode")))
        for _, alias, _, port in TARGETS:
            cmd = SSH + ["-L", f"127.0.0.1:{port}:127.0.0.1:19843", alias, 'printf "ready\\n"; exec cat >/dev/null']
            proc = stack.enter_context(subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE))
            stack.callback(proc.terminate)
            if not select.select([proc.stdout], [], [], 9)[0] or proc.stdout.readline() != b"ready\n":
                raise RuntimeError("private path unavailable")
        policy = {"fleet": inventory.revision, "weights": {slot: 1 for slot in inventory.ids}}
        state = slb.project(inventory, policy, Path("/run/uptime-traffic"), time.time_ns() // 1000000, True)
        if not all(n["at"] for n in state["nodes"].values()):
            raise RuntimeError("incomplete live samples")
        slb.publish(folder / "state.json", state)
        subprocess.run([binary, "-test.v", "-test.run=^TestDirectedHealthDispatch$", "-test.timeout=28s"],
                       env={**os.environ, "SLB_HEALTH_STATE": str(folder / "state.json")}, check=True, timeout=32)


if __name__ == "__main__":
    verify(Path(sys.argv[1]).resolve(strict=True))
