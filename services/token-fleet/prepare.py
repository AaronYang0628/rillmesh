#!/usr/bin/env python3
"""Prepare a dedicated gateway. Optional local reservation read; no remote changes."""
import argparse
from dataclasses import asdict
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import sys

SERVICES = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVICES / "token-secondary/control"))
from fleet import Fleet, load


def stage(inventory, slot, address, mbps=3):
    if not re.fullmatch(r"e(?:0[4-9]|[1-9][0-9])", slot):
        raise ValueError("expected dedicated slot e04–e99")
    return Fleet([*(asdict(n) for n in inventory.nodes),
                  dict(id=slot, address=address, mode="relay", mbps=mbps,
                        plannedMbps=mbps, recordId=None)])


def reserved(inventory, slot, expected_address, registry):
    """Use a pending record only after independent SSH address verification."""
    if registry.get("fleet") != inventory.revision:
        raise ValueError("inventory changed")
    row, = [n for n in registry["pending"] if n["id"] == slot]
    if row["address"] != expected_address:
        raise ValueError("verified alias does not match reservation")
    return stage(inventory, slot, expected_address, row["mbps"])


def render(inventory, slot, alias, hostname, fingerprint, ingress, out, *, primary=False):
    """A null recordId makes the node observable, never a DNS recipient."""
    node = next((n for n in inventory.nodes if n.id == ("47" if primary else slot)), None)
    if primary:
        if (slot != "p47" or alias != "edge-node1-demo" or not node or node.mode != "passthrough"
                or node.address != "198.51.100.11"):
            raise ValueError("incorrect shared primary")
    elif not node or node.recordId is not None or not slot.startswith("e"):
        raise ValueError("only a new, unregistered slot can be prepared")
    elif (not re.fullmatch(r"edge-[a-z0-9][a-z0-9-]{0,30}-demo", alias)
            or alias in {"edge-node2-demo", "edge-node3-demo"}):
        raise ValueError("expected independent ECS alias")
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,62}", hostname) or hostname in {"gateway-controller", "localhost"}:
        raise ValueError("invalid edge hostname")
    if not re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}", fingerprint):
        raise ValueError("expected trusted ED25519 host fingerprint")
    if ipaddress.IPv4Address(ingress) not in ipaddress.ip_network("10.222.0.0/16"):
        raise ValueError("expected verified internal ingress")
    base = 19860 if primary else 21000 + int(slot[1:]) * 10
    origin, metrics, backup = base + 1, base + 2, base + 5
    service = "token-" + slot
    files = {}

    def emit(path, content):
        if path in files:
            raise ValueError("duplicate output")
        files[path] = content

    # Generate units from typed values, never from a shell-supplied command.
    for side, role in (("edge", "edge"), ("origin-host", "origin")):
        local = role == "origin"
        binary = ("/usr/local/bin/token-p47-gateway" if primary and not local
                  else f"/opt/{service}/candidate/token-gateway")
        dependencies = f"Requires={service}-limit.socket\nAfter={service}-limit.socket\n" if local else ""
        control = (f"Sockets={service}-limit.socket\nStateDirectory={service}-limit\nStateDirectoryMode=0700\n"
                   f"Environment=TOKEN_LIMIT_CONTROL=1 TOKEN_LIMIT_INSTANCE={slot}\n") if local else ""
        cert = ("-cert=%d/server-cert -key=%d/server-key" if local else
                "-cert=%d/public-cert -key=%d/public-key -client-cert=%d/client-cert -client-key=%d/client-key")
        bind = (f"-listen=${{ORIGIN_BIND}} -peer=${{INGRESS_ADDR}} -metrics=127.0.0.1:{metrics}" if local else
                "-listen=127.0.0.1:19843 -metrics=127.0.0.1:19844 -peer=${ORIGIN_ADDR} -backup=${BACKUP_ADDR}")
        leaves = ({"server-cert": "link/origin.pem", "server-key": "link/origin.key"} if local else
                  {"public-cert": "public/fullchain.pem", "public-key": "public/privkey.pem",
                   "client-cert": "link/edge.pem", "client-key": "link/edge.key"})
        credentials = "".join(f"LoadCredential={key}:/etc/{service}/{value}\n"
                              for key, value in {"link-ca": "link/ca.pem", **leaves}.items())
        emit(f"{side}/{service}-{role}.service", f"""[Unit]
Description=Token {slot} {role}
After=network-online.target
Wants=network-online.target
{dependencies}ConditionPathExists=/etc/{service}/{role}.conf

[Service]
Type=exec
DynamicUser=yes
{control}Environment=GOMAXPROCS=2 GOMEMLIMIT={320 if local else 256}MiB
EnvironmentFile=/etc/{service}/{role}.conf
{credentials}ExecStart={binary} -mode={role} -host=token.gateway.invalid {bind} {cert} -link-ca=%d/link-ca
Restart=on-failure
RestartSec=5s
TimeoutStopSec=615s
NoNewPrivileges=yes
PrivateDevices=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
CapabilityBoundingSet=
LimitCORE=0
UMask=0077
MemoryMax={448 if local else 384}M
TasksMax=64

[Install]
WantedBy=multi-user.target
""")
    emit("origin-host/origin.conf", f"ORIGIN_BIND=127.0.0.1:{origin}\nINGRESS_ADDR={ingress}:443\n")
    emit("edge/edge.conf", f"ORIGIN_ADDR=127.0.0.1:{origin}\nBACKUP_ADDR=127.0.0.1:{backup}\n")
    emit(f"origin-host/{service}-link@.service", f"""[Unit]
Description=Token {slot} private return %i
StartLimitIntervalSec=0

[Service]
Type=exec
UMask=0077
ExecStartPre=/opt/{service}/candidate/check-alias %i
ExecStart=/usr/bin/ssh -NT -oBatchMode=yes -oConnectTimeout=8 -oStrictHostKeyChecking=yes -oHostKeyAlgorithms=ssh-ed25519 -oUpdateHostKeys=no -oForwardAgent=no -oControlPath=none -oIdentityAgent=none -oIdentitiesOnly=yes -oExitOnForwardFailure=yes -oCompression=no -oServerAliveInterval=12 -oServerAliveCountMax=3 -i %h/.local/state/{service}/link-%i -l {service} -R 127.0.0.1:%i:127.0.0.1:{origin} {alias}
Restart=always
RestartSec=5s
NoNewPrivileges=yes
LimitCORE=0

[Install]
WantedBy=default.target
""")
    # Reuse the reviewed dedicated listener and helpers (never runtime files).
    # Match entire typed literals in a single pass so substituted inputs
    # cannot be recursively interpreted as template expressions.
    helpers = SERVICES / "token-wrq"
    old_host = re.search(r'^NODE = "([^"]+)"$', (helpers / "certificate.py").read_text(), re.M)[1]
    old_pin = re.search(r'SHA256:[a-zA-Z0-9+/]{43}', (helpers / "check-alias").read_text())[0]
    replacements = {
        "edge-node3-demo": alias, "198.51.100.13": node.address, old_host: hostname, old_pin: fingerprint,
        "wrq": slot, "WRQ": slot.upper(), "19851": str(origin), "19852": str(metrics), "19855": str(backup),
        "/opt/rillmesh/current/services/token-wrq": f"/opt/{service}/candidate",
    }
    pattern = re.compile("|".join(re.escape(s) for s in sorted(replacements, key=len, reverse=True)))
    for side, names in {
        "edge": ["10-token-wrq.conf", "token-wrq-direct.service"],
        "origin-host": ["check-alias", "token-wrq-limit.socket", "token-wrq-cert.service", "token-wrq-cert.timer",
                   "certificate.py", "cert/remote-new-csr.sh", "cert/remote-install.sh",
                   "verify-private.sh", "verify-ingress.py", "metrics/collect.py", "metrics/sample.sh",
                   "metrics/token-wrq-metrics.service"],
    }.items():
        for name in names:
            if primary and name == "token-wrq-direct.service":
                # 47 already owns HAProxy and the primary whole-host collector.
                # Never install a dedicated listener or replace its sampler.
                continue
            src = helpers / name
            if src.is_symlink() or not src.resolve().is_relative_to(helpers):
                raise ValueError("unexpected helper")
            text = pattern.sub(lambda m: replacements[m[0]], src.read_text())
            if pattern.search(text) or "edge-node2-demo" in text or "token-test" in text:
                raise ValueError("foreign identity in rendered helper")
            if name == "check-alias":
                if primary:
                    text = text.replace("ssh -TG ", "ssh -TG -oStrictHostKeyChecking=yes -oForwardAgent=no ")
                    text = text.replace("awk '{print $2}')", "awk '{print $2}' | sort -u)")
                text += f'\ncase "${{1:-}}" in ""|{origin}|{backup}) ;; *) exit 1 ;; esac\n'
            if primary and name == "verify-ingress.py":
                # Use only the public pinned edge for post-cutover verification.
                text = text.replace(" token-p47-direct.service", "")
            if primary and name == "verify-private.sh":
                text = text.replace('/opt/token-p47/candidate/token-gateway | sha256sum',
                                    '/usr/local/bin/token-p47-gateway | sha256sum')
            if primary and name == "metrics/sample.sh":
                emit("origin-host/metrics/sample_p47.py", Path(__file__).with_name("sample_p47.py").read_text())
                continue
            if primary and name == "metrics/collect.py":
                text = text.replace('"sample.sh"', '"sample_p47.py"').replace(
                    "exec /usr/bin/setpriv --reuid=nobody --regid=nogroup --clear-groups --no-new-privs /bin/sh -s",
                    "exec /usr/bin/python3 -IB -")
            if name.endswith("-metrics.service"):
                text = text.replace("ExecStart=", f"ExecStartPre=/opt/{service}/candidate/check-alias\nExecStart=")
            emit(f"{side}/{name.replace('wrq', slot)}", text)

    if not primary:
        emit("fleet.json", json.dumps([asdict(n) for n in inventory.nodes], indent=2) + "\n")
    emit("SHA256SUMS", "".join(f"{hashlib.sha256(v.encode()).hexdigest()}  {k}\n" for k, v in sorted(files.items())))
    out.mkdir(mode=0o700, exist_ok=False)
    for name, text in files.items():
        path = out / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with path.open("x") as handle:
            handle.write(text)
        path.chmod(0o755 if text.startswith("#!") else 0o644)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", type=Path, default=SERVICES / "token-secondary/control/fleet.json")
    for name in ("slot", "address", "alias", "hostname", "fingerprint", "ingress"):
        parser.add_argument("--" + name, required=True)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--mbps", type=int)
    choice.add_argument("--reserved", action="store_true", help="verify a Traffic reservation via the host socket")
    parser.add_argument("--binaries", type=Path, help="include reviewed token-gateway and token-direct for onboarding")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    current = load(args.inventory)
    if args.reserved:
        import socket
        import subprocess
        if socket.gethostname() != "gateway-controller" or os.getuid() == 0:
            parser.error("use a trusted operator session on gateway-controller for --reserved")
        raw = subprocess.check_output(["/usr/bin/sudo", "-n", "/usr/bin/setpriv", "--reuid=65532", "--regid=65532", "--clear-groups",
                                       "--no-new-privs", "/usr/bin/curl", "-q", "--noproxy", "*", "-fsS",
                                       "--unix-socket", "/run/token-secondary-control/members.sock",
                                       "http://localhost/members"], timeout=5)
        inventory = reserved(current, args.slot, args.address, json.loads(raw))
    else:
        inventory = stage(current, args.slot, args.address, 3 if args.mbps is None else args.mbps)
    render(inventory, args.slot, args.alias, args.hostname, args.fingerprint, args.ingress, args.output)
    if args.binaries:
        if not args.reserved:
            parser.error("onboarding bundles require a live reservation")
        for name in ("token-gateway", "token-direct"):
            src = args.binaries / name
            if src.is_symlink() or not src.is_file() or not os.access(src, os.X_OK):
                parser.error("expected executable gateway and direct listener")
            shutil.copyfile(src, args.output / name)
            (args.output / name).chmod(0o755)
        plan = dict(id=args.slot, address=args.address, alias=args.alias, hostname=args.hostname,
                    fingerprint=args.fingerprint, ingress=args.ingress, fleet=current.revision,
                    mbps=inventory.nodes[-1].mbps)
        (args.output / "target.json").write_text(json.dumps(plan, sort_keys=True) + "\n")
        with (args.output / "SHA256SUMS").open("a") as f:
            for name in ("token-gateway", "token-direct", "target.json"):
                f.write(f"{hashlib.sha256((args.output / name).read_bytes()).hexdigest()}  {name}\n")
    print(f"{args.slot}: prepared, DNS excluded; inventory {inventory.revision[:12]}")


if __name__ == "__main__":
    os.umask(0o077)
    main()
