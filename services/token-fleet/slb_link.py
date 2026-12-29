#!/usr/bin/env python3
"""Launch one fixed, non-forwarding SSH stream per commissioned front."""
from pathlib import Path
import os
import socket
import subprocess
import sys

if __name__ == "__main__":
    if socket.gethostname() != "gateway-controller" or os.getuid() == 0 or len(sys.argv) != 2:
        sys.exit("invalid execution context")
    base = Path(__file__).resolve().parent
    sys.path.insert(0, str(base))
    from verify_slb import SSH, check
    from slb import load
    slot = sys.argv[1]
    alias, ip, folder = {
        "47": ("edge-node1-demo", "198.51.100.11", Path("/opt/token-p47/candidate")),
        "115": ("edge-node2-demo", "198.51.100.12", base.parent/"token-secondary"),
        "120": ("edge-node3-demo", "198.51.100.13", base.parent/"token-wrq"),
        "e04": ("edge-node4-demo", "198.51.100.14", Path("/opt/token-e04/candidate")),
        "e05": ("edge-node5-demo", "198.51.100.15", Path("/opt/token-e05/candidate")),
    }[slot]
    check(load(), alias, slot, ip)
    subprocess.run(["sh", folder / "check-alias"], check=True, timeout=8)
    key = Path.home() / ".local/state/traffic-slb" / ("feed-" + slot)
    if key.is_symlink() or not key.is_file() or key.stat().st_uid != os.getuid() or key.stat().st_mode & 0o077:
        sys.exit("invalid transfer identity")
    ssh = SSH + ["-oClearAllForwardings=yes", "-oIdentityAgent=none", "-oIdentitiesOnly=yes",
                 "-oServerAliveInterval=8", "-oServerAliveCountMax=2", "-i", key, "-l", "traffic-feed"]
    cfg = subprocess.check_output(ssh + ["-G", alias], text=True, timeout=6).splitlines()
    if (not {"user traffic-feed", "hostname " + ip, "port 22"} <= set(cfg)
            or any(row.startswith(("proxyjump ", "proxycommand ", "remotecommand ", "localcommand ")) for row in cfg)):
        sys.exit("unexpected transfer destination")
    cmd = [sys.executable, "-IB", base / "slb_stream.py", "send", "--policy", "/etc/traffic-slb/policy.json",
           "--front", slot]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE) as source:
        try:
            result = subprocess.run(ssh + [alias], stdin=source.stdout, stdout=subprocess.DEVNULL)
        finally:
            source.terminate()
    sys.exit(result.returncode or source.returncode or 1)
