#!/usr/bin/env python3
"""Single-consumer bridge. No HTTP-supplied host, credential, script or path."""
import http.client
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys


def exchange(message):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(5)
        sock.connect("/run/token-secondary-control/members.sock")
        conn = http.client.HTTPConnection("localhost")
        conn.sock = sock
        conn.request("POST", "/work", json.dumps(message).encode(), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError("worker state changed")
        return json.loads(response.read(2048))


def main():
    if socket.gethostname() != "gateway-controller" or os.getuid() or len(sys.argv) != 1:
        sys.exit("wrong execution boundary")
    job = exchange({"claim": True})
    while job:
        # A crash after claiming a deployment requires local reconciliation.
        # Never retry a write on a timer, including after a timeout.
        status = {"preflight": "environment", "deploy": "review", "verify": "unverified"}[job["action"]]
        digest = job["plan"]
        try:
            result = subprocess.run([
                "/usr/sbin/runuser", "-u", "meshoperator", "--", "/usr/bin/env", "-i",
                "PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin", "HOME=/home/meshoperator",
                "XDG_RUNTIME_DIR=/run/user/1000", "USER=meshoperator", "LANG=C.UTF-8",
                "/usr/bin/python3", "-IB", Path(__file__).with_name("commission.py"),
            ], input=json.dumps(job).encode(), capture_output=True, check=True, timeout=1200)
            status, digest = json.loads(result.stdout)
            if re.fullmatch(rb"[A-Za-z]+:[0-9]+:-?[0-9]+\n", result.stderr):
                print("onboarding check stopped", result.stderr.decode().strip(), flush=True)
        except (subprocess.SubprocessError, ValueError, OSError):
            pass
        exchange({"token": job["token"], "status": status, "plan": digest})
        job = exchange({"claim": True})


if __name__ == "__main__":
    main()
