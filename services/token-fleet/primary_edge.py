"""Fixed, argument-free HAProxy target on edge-node1-demo. No DNS or config writes."""
import csv
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import socket
import ssl
import stat
import sys
import time

HOST = "token.gateway.invalid"
BACKEND = "token47_compression"
SERVER = BACKEND + "/edge"
MASTER = "/run/haproxy-master.sock"
RULE = "use_backend token47_compression if { req.ssl_sni -i token.gateway.invalid } { nbsrv(token47_compression) gt 0 }"
FRAGMENT = """backend token47_compression
    mode tcp
    option httpchk
    http-check send meth GET uri /health ver HTTP/1.1 hdr Host token.gateway.invalid hdr Connection close
    http-check expect status 200
    timeout check 2s
    server edge 127.0.0.1:19843 disabled check check-ssl check-sni token.gateway.invalid verify required verifyhost token.gateway.invalid ca-file /etc/ssl/certs/ca-certificates.crt inter 2s fall 2 rise 2
"""
DEFAULT_FRAGMENT = FRAGMENT.replace("19843 disabled check", "19843 check")
SLB_RULE = ("use_backend token47_scheduler if { req.ssl_sni -i token.gateway.invalid } "
            "{ nbsrv(token47_scheduler) gt 0 } { nbsrv(token47_compression) gt 0 }")
# Health checks terminate TLS only on their own probe connections. The
# client stream is passed through byte-for-byte, without a second TLS layer.
SLB_FRAGMENT = r"""backend token47_scheduler
    mode tcp
    option tcp-check
    timeout check 2s
    tcp-check connect port 23444
    tcp-check send GET\ /ready\ HTTP/1.1\r\nHost:\ localhost\r\nConnection:\ close\r\n\r\n
    tcp-check expect string HTTP/1.1\ 200
    tcp-check connect port 23443 ssl sni token.gateway.invalid
    server front 127.0.0.1:23443 check verify required verifyhost token.gateway.invalid ca-file /etc/ssl/certs/ca-certificates.crt inter 2s fall 1 rise 2
"""


def schedule(config):
    """Add just the Token scheduler before the verified local edge rule."""
    if (config.count(DEFAULT_FRAGMENT) != 1 or config.count(RULE) != 1 or
            config.count("frontend web_https\n") != 1 or "token47_scheduler" in config or
            "23443" in config or "23444" in config or "load-server-state-from-file" in config):
        raise ValueError("unexpected scheduler baseline")
    section = config.split("frontend web_https\n")[1].split("default_backend web_https_backend")[0]
    if RULE not in section or "\nbackend " in section:
        raise ValueError("wrong SNI inspection point")
    return config.replace(RULE, SLB_RULE + "\n    " + RULE) + "\n" + SLB_FRAGMENT


def promote(config):
    """Only promote a previously staged, reviewed Token backend."""
    if (config.count(FRAGMENT) != 1 or config.count(RULE) != 1 or
            "load-server-state-from-file" in config):
        raise ValueError("unexpected primary configuration")
    return config.replace(FRAGMENT, DEFAULT_FRAGMENT)


def candidate(config):
    """Render only. Preserve every other SNI, Web fallback and mail listener."""
    if BACKEND in config or HOST in config or "load-server-state-from-file" in config:
        raise ValueError("unexpected routing or persisted state")
    marker = "default_backend web_https_backend"
    if config.count(marker) != 1 or config.count("frontend web_https\n") != 1:
        raise ValueError("unexpected HTTPS frontend")
    section = config.split("frontend web_https\n")[1].split(marker)[0]
    if "\nbackend " in section or "req.ssl_hello_type 1" not in section:
        raise ValueError("missing TLS inspection")
    return config.replace(marker, RULE + "\n    " + marker) + "\n" + FRAGMENT


def cli(command):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(2)
        sock.connect(MASTER)
        sock.sendall(f"@1 {command}\nquit\n".encode("ascii"))
        sock.shutdown(socket.SHUT_WR)
        with sock.makefile("r") as stream:
            return stream.read(262144)


def status():
    rows = {(r["pxname"], r["svname"]): r for r in
            csv.DictReader(io.StringIO(cli("show stat").lstrip("# ")))}
    if rows["web_https", "FRONTEND"]["status"] != "OPEN":
        raise RuntimeError("frontend unavailable")
    paths = [rows["web_https_backend", k]["status"] == "UP" for k in ("origin-host_wg", "origin-host_ssh")]
    if (BACKEND, "BACKEND") not in rows:
        return "native", all(paths)
    edge = rows[BACKEND, "edge"]["status"].split()[0]
    if edge == "MAINT":
        return "passthrough", all(paths)
    if edge in ("UP", "DOWN"):
        return ("compressed" if edge == "UP" else "fallback"), all(paths)
    raise RuntimeError("unexpected server state")


def ready():
    # A root-owned acceptance record pins the exact reviewed HAProxy config.
    # An absent, replaced or expired readiness dependency never blocks OFF.
    receipt = Path("/etc/token-primary/accepted.sha256")
    config = Path("/etc/haproxy/haproxy.cfg")
    try:
        for path in (receipt.parent, receipt, config):
            meta = path.lstat()
            if (meta.st_uid != 0 or meta.st_mode & 0o022 or
                    not (stat.S_ISDIR(meta.st_mode) if path == receipt.parent else stat.S_ISREG(meta.st_mode))):
                return False
        source = config.read_bytes()
        if (receipt.read_text().strip() != hashlib.sha256(source).hexdigest() or
                RULE.encode() not in source or not any(
                    f.encode() in source for f in (FRAGMENT, DEFAULT_FRAGMENT))):
            return False
        client = http.client.HTTPSConnection(HOST, timeout=2)
        with socket.create_connection(("127.0.0.1", 19843), timeout=2) as raw:
            client.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=HOST)
            try:
                client.request("GET", "/health", headers={"Connection": "close", "Accept": "application/json"})
                response = client.getresponse()
                return response.status == 200 and json.loads(response.read(4096)).get("status") == "ok"
            finally:
                client.close()
    except Exception:
        return False


def operate(action):
    if action not in ("status", "off", "on"):
        raise ValueError("unknown action")
    mode, both = status()
    if action == "off":
        if mode not in ("native", "passthrough"):
            cli("disable server " + SERVER)
            mode, _ = status()
        if mode not in ("native", "passthrough"):
            raise RuntimeError("disable unconfirmed")
        return {"mode": mode, "ready": False}
    eligible = mode == "passthrough" and both and ready()
    if action == "on":
        if not eligible:
            return {"mode": mode, "ready": False, "locked": True}
        enabled = False
        try:
            cli("enable server " + SERVER)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                mode, _ = status()
                if mode == "compressed":
                    enabled = True
                    return {"mode": mode, "ready": False}
                time.sleep(0.2)
            raise RuntimeError("enable unconfirmed")
        finally:
            if not enabled:
                cli("disable server " + SERVER)
    return {"mode": mode, "ready": eligible}


if __name__ == "__main__":
    if os.geteuid() != 0 or len(sys.argv) != 2:
        sys.exit(1)
    try:
        print(json.dumps(operate(sys.argv[1])))
    except Exception:
        sys.exit(1)
