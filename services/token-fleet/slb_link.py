#!/usr/bin/env python3
"""Launch one fixed, non-forwarding SSH stream per commissioned front."""
from pathlib import Path
import os
import socket
import subprocess
import sys

if __name__ == "__main__":
    if socket.gethostname() != "72602-minipc" or os.getuid() == 0 or len(sys.argv) != 2:
        sys.exit("invalid execution context")
    base = Path(__file__).resolve().parent
    sys.path.insert(0, str(base))
    from verify_slb import SSH, check
    from slb import load
    slot = sys.argv[1]
    alias, ip, folder = {
        "47": ("ecs-99", "47.110.67.161", Path("/opt/token-p47/candidate")),
        "115": ("ecs-lc-99", "115.29.224.174", base.parent/"token-secondary"),
        "120": ("ecs-wrq-99", "120.55.74.105", base.parent/"token-wrq"),
        "e04": ("ecs-yh-99", "101.37.21.9", Path("/opt/token-e04/candidate")),
        "e05": ("ecs-rxt-99", "121.41.120.210", Path("/opt/token-e05/candidate")),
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
