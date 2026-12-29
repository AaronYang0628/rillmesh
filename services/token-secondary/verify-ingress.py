"""Verify a direct or source-limited candidate using the real Host and strict TLS.

Only safe GETs with empty credentials, no sessions, redirects or model calls.
Run after confirming the candidate ingress guard is active. Never print bodies,
cookies, redirects (which may include OAuth state) or certificate material.
"""
import contextlib
import hashlib
import http.client
import json
import os
import pathlib
import socket
import ssl
import subprocess
import sys
import tempfile
import time


HOST = "token.gateway.invalid"
ADDRESS = "198.51.100.12"
BASE = pathlib.Path(__file__).resolve().parent
SSH = [
    "ssh", "-T", "-oBatchMode=yes", "-oConnectTimeout=7",
    "-oStrictHostKeyChecking=yes", "-oUpdateHostKeys=no", "-oClearAllForwardings=yes",
    "-oForwardAgent=no", "-oControlPath=none", "edge-node2-demo",
]


def get(path, accept, tls, fingerprint):
    with contextlib.closing(http.client.HTTPSConnection(HOST, timeout=12, context=tls)) as client:
        raw = socket.create_connection((ADDRESS, 443), timeout=9)
        client.sock = tls.wrap_socket(raw, server_hostname=HOST)
        if hashlib.sha256(client.sock.getpeercert(binary_form=True)).digest() != fingerprint:
            raise RuntimeError("wrong leaf")
        client.request("GET", path, headers={"Accept": accept, "Connection": "close"})
        with client.getresponse() as response:
            body = response.read(2 << 20)
            kind = response.getheader("Content-Type", "").split(";")[0].lower()
            return response.status, kind, body


def verify():
    subprocess.run(["sh", BASE / "check-alias"], check=True, timeout=6)
    direct = "--direct" in sys.argv[1:]
    remote = "set -eu\nsystemctl is-active --quiet token-secondary-edge.service\n"
    if direct:
        remote += """
systemctl is-active --quiet token-secondary-direct.service
nft list chain ip token_secondary_direct direct_prerouting | grep -q 'redirect to :19848'
nft list chain ip token_secondary_direct direct_prerouting | grep -q 'redirect to :19849'
nft list chain ip token_secondary_direct direct_input | grep -q 'drop'
"""
    else:
        remote += """
systemctl is-active --quiet token-secondary-verify.service
test "${SSH_CONNECTION%% *}" = "$(cat /etc/token-secondary/verification-source)"
nft list table ip token_secondary_candidate >/dev/null
"""
    remote += "openssl x509 -in /etc/token-secondary/public/fullchain.pem -outform der | sha256sum\n"
    result = subprocess.run(SSH + ["sh -s"], input=remote.encode(), capture_output=True, timeout=15, check=True)
    fingerprint = bytes.fromhex(result.stdout.split()[0].decode())
    tls = ssl.create_default_context()
    probes = [
        ("/health", "application/json", lambda status, kind, b: status == 200 and json.loads(b).get("status") == "ok"),
        ("/", "text/html", lambda status, kind, b: status == 200 and kind == "text/html" and b"data-upstreamapp-helper-native" in b),
        ("/login", "text/html", lambda status, kind, b: status == 200 and kind == "text/html"),
        ("/api/v1/settings/public", "application/json", lambda status, kind, b: status == 200 and kind == "application/json" and b"data-upstreamapp-helper-native" not in b),
        ("/_helper/healthz", "application/json", lambda status, kind, b: status == 200),
        ("/v1/models", "application/json", lambda status, kind, b: status == 401 and kind == "application/json"),
    ]
    for path, accept, valid in probes:
        status, kind, body = get(path, accept, tls, fingerprint)
        print(path, status, kind, flush=True)
        if not valid(status, kind, body):
            raise RuntimeError("contract mismatch")
    with contextlib.closing(http.client.HTTPConnection(HOST, timeout=8)) as client:
        client.sock = socket.create_connection((ADDRESS, 80), timeout=8)
        client.request("GET", "/health")
        with client.getresponse() as response:
            if response.status != 308 or response.getheader("Location") != "https://" + HOST + "/health":
                raise RuntimeError("insecure redirect")
    if "--receipt" in sys.argv[1:]:
        output = pathlib.Path("/run/uptime-traffic")
        if output.resolve() != output or output.stat().st_uid != os.getuid():
            raise RuntimeError("untrusted receipt directory")
        with tempfile.NamedTemporaryFile(dir=output, mode="w", delete=False) as receipt:
            scope = "direct-https" if direct else "restricted-https"
            json.dump({"checkedAt": time.time_ns() // 1_000_000, "result": "passed", "scope": scope}, receipt)
            os.fchmod(receipt.fileno(), 0o644)
        os.replace(receipt.name, output / "validation.json")
    print("Candidate TLS, leaf identity, web, login page, settings, Helper, API auth and HTTP redirect OK")


if __name__ == "__main__":
    try:
        verify()
    except Exception as err:
        sys.exit("Verification failed: " + type(err).__name__)
