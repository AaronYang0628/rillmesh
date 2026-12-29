#!/usr/bin/env python3
"""Directed, certificate-pinned HTTPS between the two ECS private IPs."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import re
import socket
import ssl
import subprocess

SERVICES = Path(__file__).resolve().parents[1]
NODES = {
    "115": ("edge-node2-demo", "198.51.100.12", "10.202.0.10", "token-secondary", "acme/state/current-cert.pem"),
    "120": ("edge-node3-demo", "198.51.100.13", "10.203.0.10", "token-wrq", "current-cert.pem"),
}
SSH = ["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oHostKeyAlgorithms=ssh-ed25519",
       "-oConnectTimeout=7", "-oClearAllForwardings=yes", "-oForwardAgent=no", "-oUpdateHostKeys=no",
       "-oControlPath=none"]
REMOTE = r"""
import hashlib, http.client, json, socket, ssl, sys, time
source, address, pin = sys.argv[1:]
host = 'token.gateway.invalid'
start = time.monotonic()
try:
    with socket.create_connection((address, 443), timeout=5, source_address=(source, 0)) as raw:
        connected = time.monotonic()
        with ssl.create_default_context().wrap_socket(raw, server_hostname=host) as tls:
            if tls.getpeername()[0] != address or tls.getsockname()[0] != source:
                sys.exit('private address mismatch')
            if hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest() != pin:
                sys.exit('wrong gateway certificate')
            # A Connection: close response may release the SSL socket before
            # its body is read, so capture the negotiated version now.
            version = tls.version()
            conn = http.client.HTTPSConnection(host, timeout=8)
            conn.sock = tls
            conn.request('GET', '/health', headers={'Connection':'close','Accept':'application/json'})
            with conn.getresponse() as response:
                if response.status != 200 or json.loads(response.read(4096)).get('status') != 'ok':
                    sys.exit('unhealthy response')
                print('TCP %.2f ms, %s verified, exact leaf, /health HTTP 200' %
                      ((connected-start)*1000, version))
except Exception as exc:
    sys.exit(type(exc).__name__)
"""


def verify_alias(n):
    alias, public, _, prefix, leaf = NODES[n]
    subprocess.run(["sh", "check-alias"], cwd=SERVICES / prefix, check=True, timeout=10)
    lines = subprocess.check_output(SSH + ["-G", alias], timeout=6, text=True).splitlines()
    for field, value in (("hostname", public), ("port", "22"), ("user", "root")):
        if [s.split()[1] for s in lines if s.startswith(field + " ")] != [value]:
            raise SystemExit("SSH alias mismatch")
    pem = (Path.home() / ".local/state" / prefix / leaf).read_text()
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


def main():
    if socket.gethostname() != "gateway-controller":
        raise SystemExit("wrong execution host")
    pins = {n: verify_alias(n) for n in NODES}
    if len(set(pins.values())) != len(NODES):
        raise SystemExit("independent certificates required")

    def verify(pair):
        a, b = pair
        cmd = SSH + [NODES[a][0], "python3", "-IB", "-", NODES[a][2], NODES[b][2], pins[b]]
        res = subprocess.run(cmd, input=REMOTE, text=True, capture_output=True, timeout=25)
        if res.returncode:
            reason = res.stderr.strip()
            if reason not in ("TimeoutError", "ConnectionRefusedError", "SSLCertVerificationError",
                              "private address mismatch", "wrong gateway certificate", "unhealthy response"):
                reason = "SSH or private HTTPS failed"
            print(f"{a} -> {b}: {reason}")
            return False
        result = res.stdout.strip()
        if not re.fullmatch(r"TCP \d+\.\d{2} ms, TLSv1\.[23] verified, exact leaf, /health HTTP 200", result):
            print(f"{a} -> {b}: unexpected verification result")
            return False
        print(f"{a} -> {b}: {result}")
        return True

    with ThreadPoolExecutor(2) as pool:
        passed = list(pool.map(verify, [("115", "120"), ("120", "115")]))
    return 0 if all(passed) else 1


if __name__ == "__main__":
    raise SystemExit(main())
