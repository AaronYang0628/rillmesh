#!/usr/bin/env python3
"""Operator-only 47 compression switch, separate from reservations and DNS."""
import json
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE if (HERE / "controller.py").exists() else HERE.parent / "token-secondary/control"))
import controller
from fleet import unique

SOCKET = "/run/token-secondary-control/primary-mode.sock"
SSH = ["/usr/bin/ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oConnectTimeout=4",
       "-oUpdateHostKeys=no", "-oForwardAgent=no", "-oClearAllForwardings=yes", "-oControlPath=none",
       "-oLogLevel=ERROR"]


def remote(action):
    if socket.gethostname() != "72602-minipc" or action not in ("status", "on", "off"):
        raise RuntimeError("wrong execution context")
    config = subprocess.check_output(SSH + ["-G", "ecs-99"], timeout=3, text=True)
    for key, value in (("user", "root"), ("hostname", "47.110.67.161"), ("port", "22")):
        if [l.split()[1] for l in config.splitlines() if l.startswith(key + " ")] != [value]:
            raise RuntimeError("wrong target")
    raw = subprocess.check_output(SSH + ["ecs-99", "python3", "-IB", "-", action],
                                  input=(HERE / "primary_edge.py").read_bytes(), timeout=14,
                                  stderr=subprocess.DEVNULL)
    return json.loads(raw)


class Switch:
    def __init__(self, run=remote):
        self.run = run
        self.lock = threading.Lock()
        self.ticket = None
        self.until = 0
        self.cached = None

    def response(self, change=None):
        with self.lock:
            action = "status"
            if change is not None:
                if change == {"mode": "passthrough"}:
                    action = "off"
                elif (isinstance(change, dict) and set(change) == {"mode", "ticket"}
                      and change["mode"] == "compressed" and isinstance(change["ticket"], str)):
                    if (not self.ticket or self.ticket != change["ticket"] or time.monotonic() >= self.until):
                        return 409, {}
                    action = "on"
                else:
                    return 400, {}
                self.ticket = self.cached = None
            elif self.cached and time.monotonic() < self.cached[0]:
                return 200, self.cached[1]
            result = self.run(action)
            mode = result["mode"]
            if result.get("locked"):
                return 423, {}
            if (mode not in ("native", "passthrough", "compressed", "fallback")
                    or action == "on" and mode != "compressed"
                    or action == "off" and mode not in ("native", "passthrough")):
                return 503, {}
            now = time.monotonic()
            if mode == "passthrough" and result["ready"] is True and action == "status":
                if not self.ticket or now >= self.until:
                    self.ticket, self.until = secrets.token_hex(16), now + 90
            else:
                self.ticket = None
            view = {"mode": mode, "ticket": self.ticket}
            self.cached = (now + 5, view) if action == "status" else None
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
        change = None
        if self.command == "POST":
            lengths = self.headers.get_all("Content-Length", [])
            if (self.headers.get_all("Transfer-Encoding") or len(lengths) != 1
                    or not re.fullmatch("[1-9][0-9]?", lengths[0])
                    or self.headers.get_all("Content-Type") != ["application/json"]):
                return self._reply(400, {})
            try:
                raw = self.rfile.read(int(lengths[0]))
                change = json.loads(raw, object_pairs_hook=unique)
                if not isinstance(change, dict) or len(raw) != int(lengths[0]):
                    return self._reply(400, {})
            except (ValueError, OSError):
                return self._reply(400, {})
        try:
            code, data = self.server.switch.response(change)
        except Exception:
            code, data = 503, {}
        if change is not None:
            print("primary-mode", "off" if change.get("mode") == "passthrough" else "on", code,
                  data.get("mode", "unconfirmed"), flush=True)
        self._reply(code, data)

    do_GET = do_POST = handle_mode


if __name__ == "__main__":
    sock = controller.activated_socket_from_systemd()
    if sock.getsockname() != SOCKET:
        sys.exit("unexpected listener")
    with controller.ActivatedUnixHTTPServer(sock) as server:
        server.RequestHandlerClass = Handler
        server.switch = Switch()
        server.serve_forever()
