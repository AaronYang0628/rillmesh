#!/usr/bin/python3
"""WRQ-only certificate renewal. Only a CSR and the public chain cross hosts."""
import base64
import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import serialization

HERE = Path(__file__).resolve().parent
HOST = "token.gateway.invalid"
NODE = "worker-3.example.invalid"
PUBLIC = "/etc/token-wrq/public"
STATE = Path.home() / ".local/state/token-wrq"
KUBE = ["/usr/local/bin/kubectl", "-n", "application"]
ISSUER = {"name": "lets-encrypt", "kind": "ClusterIssuer", "group": "cert-manager.io"}


def run(cmd, payload=None, timeout=30):
    return subprocess.run(cmd, input=payload, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=timeout, check=True).stdout


def ssh(script, payload=None):
    run(["/bin/sh", HERE / "check-alias"])
    prefix = f"set -eu; test \"$(hostname)\" = {NODE}; test \"$(id -u)\" = 0; umask 077; cd {PUBLIC}; "
    return run(["/usr/bin/ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes",
                "-oHostKeyAlgorithms=ssh-ed25519", "-oUpdateHostKeys=no", "-oForwardAgent=no",
                "-oClearAllForwardings=yes", "-oControlPath=none", "edge-node3-demo", prefix + script],
               payload, timeout=650 if script == "bash -s -- 1" else 30)


def installed():
    return ssh("""
if test -s fullchain.pem && test -s privkey.pem; then
    openssl x509 -in fullchain.pem -outform DER
else
    test ! -e fullchain.pem && test ! -e privkey.pem || exit 1
fi""")


def verify_name(obj):
    names = obj.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    if list(names) != [x509.DNSName(HOST)]:
        raise RuntimeError("unexpected SAN")


def pubkey(obj):
    return obj.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def record_leaf(leaf):
    # Used by the directed probe; do not cache any key material.
    with tempfile.NamedTemporaryFile(dir=STATE, delete=False) as output:
        output.write(leaf.public_bytes(serialization.Encoding.PEM))
    os.replace(output.name, STATE / "current-cert.pem")


def sync():
    existing = installed()
    if existing:
        active = x509.load_der_x509_certificate(existing)
        verify_name(active)
        recorded = STATE / "current-cert.pem"
        if recorded.exists() and recorded.read_bytes() != active.public_bytes(serialization.Encoding.PEM):
            raise RuntimeError("unexpected active leaf")
        if active.not_valid_after_utc > datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=30):
            if not recorded.exists():
                record_leaf(active)
            print("WRQ certificate has more than 30 days left")
            return
    issuer = json.loads(run(KUBE + ["get", "clusterissuer", ISSUER["name"], "-o", "json"]))
    acme = issuer["spec"]["acme"]
    if (acme["server"] != "https://acme-v02.api.letsencrypt.org/directory" or
            len(acme["solvers"]) != 1 or acme["solvers"][0].get("http01", {}).get("ingress", {}).get("class") != "nginx" or
            not any(c["type"] == "Ready" and c["status"] == "True" for c in issuer["status"]["conditions"])):
        raise RuntimeError("expected ready HTTP-01 issuer")
    # A timeout is not permission to replace a key or open a second Order.
    pem = ssh("""
if test -s .privkey.next && test -s .request.next; then
    cat .request.next
else
    test ! -e .privkey.next && test ! -e .request.next || exit 1
fi""")
    if not pem:
        ssh("bash -s", (HERE / "cert/remote-new-csr.sh").read_bytes())
        pem = ssh("cat .request.next")
    csr = x509.load_pem_x509_csr(pem)
    verify_name(csr)
    if not csr.is_signature_valid or (existing and pubkey(active) == pubkey(csr)):
        raise RuntimeError("invalid CSR")
    name = "token-wrq-" + hashlib.sha256(pem).hexdigest()[:20]
    body = {"apiVersion": "cert-manager.io/v1", "kind": "CertificateRequest",
            "metadata": {"name": name, "namespace": "application", "labels": {"app.kubernetes.io/name": "token-wrq"}},
            "spec": {"issuerRef": ISSUER, "request": base64.b64encode(pem).decode(),
                     "usages": ["digital signature", "server auth"], "isCA": False}}
    get = KUBE + ["get", "certificaterequest", name, "-o", "json"]
    if not run(get + ["--ignore-not-found"]).strip():
        run(KUBE + ["create", "-f", "-"], json.dumps(body).encode())
    print("WRQ request:", name, flush=True)
    run(KUBE + ["wait", "--for=condition=Ready", "--timeout=240s", "certificaterequest.cert-manager.io/" + name], timeout=255)
    result = json.loads(run(get))
    if (base64.b64decode(result["spec"]["request"], validate=True) != pem or
            result["spec"]["issuerRef"] != ISSUER or result["spec"].get("isCA")):
        raise RuntimeError("request changed")
    certs = x509.load_pem_x509_certificates(base64.b64decode(result["status"]["certificate"], validate=True))
    leaf = certs[0]
    verify_name(leaf)
    if (len(certs) < 2 or pubkey(leaf) != pubkey(csr) or
            leaf.not_valid_after_utc < datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=30)):
        raise RuntimeError("certificate mismatch")
    if installed() != existing:
        raise RuntimeError("active identity changed")
    if existing:
        ssh("""if systemctl is-active --quiet token-wrq-edge; then
  curl -q --noproxy '*' -fsS --max-time 3 http://127.0.0.1:19844/metrics | grep -qx 'relay_inflight 0'
fi""")
    for role, chain in (("cert", [leaf]), ("chain", certs[1:])):
        ssh(f"cat > .token-wrq-acme-{role}.upload", b"".join(c.public_bytes(serialization.Encoding.PEM) for c in chain))
    ssh("bash -s -- " + ("1" if existing else "0"), (HERE / "cert/remote-install.sh").read_bytes())
    if installed() != leaf.public_bytes(serialization.Encoding.DER):
        raise RuntimeError("leaf readback mismatch")
    record_leaf(leaf)
    print("WRQ installed, expires", leaf.not_valid_after_utc.isoformat())


if __name__ == "__main__":
    if socket.gethostname() != "gateway-controller" or len(sys.argv) != 1:
        sys.exit("WRQ runs only on gateway-controller")
    os.umask(0o077)
    try:
        with (STATE / "renew.lock").open("a") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            sync()
    except Exception as exc:
        sys.exit("WRQ issuance stopped: " + type(exc).__name__)
