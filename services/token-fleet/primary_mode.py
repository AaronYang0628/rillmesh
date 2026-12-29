#!/usr/bin/env python3
"""Read-only HAProxy status for the Traffic dashboard."""
import json
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE if (HERE / "controller.py").exists() else HERE.parent / "token-secondary/control"))
import controller

SOCKET = "/run/token-secondary-control/primary-mode.sock"
SSH = ["/usr/bin/ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=4",
       "-oUpdateHostKeys=no", "-oForwardAgent=no", "-oClearAllForwardings=yes", "-oControlPath=none",
       "-oLogLevel=ERROR"]


def remote():
    if socket.gethostname() != "gateway-controller":
        raise RuntimeError("wrong execution context")
    config = subprocess.check_output(SSH + ["-G", "edge-node1-demo"], timeout=3, text=True)
    for key, value in (("user", "root"), ("hostname", "198.51.100.11"), ("port", "22")):
        if [l.split()[1] for l in config.splitlines() if l.startswith(key + " ")] != [value]:
            raise RuntimeError("wrong target")
    raw = subprocess.check_output(SSH + ["edge-node1-demo", "python3", "-IB", "-", "status"],
                                  input=(HERE / "primary_edge.py").read_bytes(), timeout=14,
                                  stderr=subprocess.DEVNULL)
    return json.loads(raw)


class Status:
    def __init__(self, run=remote):
        self.run = run
        self.lock = threading.Lock()
        self.cached = None

    def response(self):
        with self.lock:
            if self.cached and time.monotonic() < self.cached[0]:
                return 200, self.cached[1]
            mode = self.run()["mode"]
            if mode not in ("native", "passthrough", "compressed", "fallback"):
                return 503, {}
            view = {"mode": mode}
            self.cached = (time.monotonic() + 5, view)
            return 200, view


class Handler(controller.RequestHandler):
    def handle_expect_100(self):
        self._reply(417, {})
        return False

    def handle_mode(self):
        if self.peer_uid != 65532:
            return self._reply(403, {})
        if self.path != "/mode":
            return self._reply(404, {})
        if self.command != "GET":
            self.close_connection = True
            return self._reply(405, {})
        try:
            code, data = self.server.status.response()
        except Exception:
            code, data = 503, {}
        self._reply(code, data)

    do_GET = do_POST = handle_mode


if __name__ == "__main__":
    sock = controller.activated_socket_from_systemd()
    if sock.getsockname() != SOCKET:
        sys.exit("unexpected listener")
    with controller.ActivatedUnixHTTPServer(sock) as server:
        server.RequestHandlerClass = Handler
        server.status = Status()
        server.serve_forever()
