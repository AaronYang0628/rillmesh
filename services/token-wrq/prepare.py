"""Render the WRQ deployment tree offline. Does not run SSH, install or activate."""
import argparse
import ipaddress
import os
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "token-secondary"
ALIAS = "ecs-wrq-99"
ADDRESS = "120.55.74.105"


def change_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError("unexpected template version: " + old[:32])
    return text.replace(old, new)


def render(out, hostname, ingress):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,62}", hostname):
        raise ValueError("hostname must come from verified inventory")
    if hostname in {"72602-minipc", "localhost"}:
        raise ValueError("invalid edge hostname")
    if ipaddress.IPv4Address(ingress) not in ipaddress.ip_network("10.43.0.0/16"):
        raise ValueError("expected the verified 72602 ingress ClusterIP")
    original = re.search(r"^EXPECTED_HOST=([a-zA-Z0-9.-]+)$",
                         (SOURCE / "acme/bin/issue-renew.sh").read_text(), re.M)
    if not original or hostname == original[1]:
        raise ValueError("expected a separate hostname")
    out.mkdir(mode=0o700, exist_ok=False)

    def emit(name, text):
        checked = text.replace("/run/token-secondary-control/limit-wrq.sock", "")
        if any(s in checked for s in ("ecs-lc-99", "115.29.224.174", "token-test.", "token_secondary_direct",
                                       "token-secondary", "secondary-load.json", "secondary-incidents.json",
                                       "ecs-99", "47.110.67.161", original[1])):
            raise ValueError("foreign target in " + name)
        path = out / name
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with path.open("x") as f:
            f.write(text)
        path.chmod(0o755 if text.startswith("#!") else 0o644)

    def template(name):
        src = SOURCE / name
        if src.is_symlink() or not src.resolve().is_relative_to(SOURCE):
            raise ValueError("unexpected template")
        value = src.read_text()
        for a, b in (("ecs-lc-99", ALIAS), ("115.29.224.174", ADDRESS),
                     ("token-secondary", "token-wrq"), ("19841", "19851"),
                     ("19842", "19852"), ("19845", "19855"),
                     (original[1], hostname)):
            value = value.replace(a, b)
        value = value.replace("Token secondary candidate", "Token WRQ candidate")
        value = value.replace("Dedicated secondary mTLS", "Dedicated WRQ mTLS")
        value = value.replace("Read-only secondary gateway", "Read-only WRQ gateway")
        return value

    emit("minipc/origin.conf", f"ORIGIN_BIND=127.0.0.1:19851\nINGRESS_ADDR={ingress}:443\n")
    emit("edge/edge.conf", "ORIGIN_ADDR=127.0.0.1:19851\nBACKUP_ADDR=127.0.0.1:19855\n")
    emit("edge/token-wrq-direct.service", (HERE / "token-wrq-direct.service").read_text())
    emit("minipc/token-wrq-limit.socket", (HERE / "token-wrq-limit.socket").read_text())
    for role, machine in (("origin", "minipc"), ("edge", "edge")):
        unit = template(f"token-secondary-{role}.service")
        unit = change_once(unit, "Restart=no", "Restart=on-failure\nRestartSec=5s")
        if role == "origin":
            unit = change_once(unit, "[Unit]", "[Unit]\nRequires=token-wrq-limit.socket\nAfter=token-wrq-limit.socket")
            unit = change_once(unit, "[Service]", "[Service]\nSockets=token-wrq-limit.socket\n"
                               "StateDirectory=token-wrq-limit\nStateDirectoryMode=0700\n"
                               "Environment=TOKEN_LIMIT_CONTROL=1 TOKEN_LIMIT_INSTANCE=wrq")
        emit(f"{machine}/token-wrq-{role}.service", unit + "\n[Install]\nWantedBy=multi-user.target\n")
    emit("minipc/check-alias", template("check-alias"))
    emit("minipc/token-wrq-link@.service", template("token-secondary-link@.service"))
    emit("minipc/verify-private.sh", template("verify-private.sh"))
    verify = template("verify-ingress.py")
    start = verify.index('    direct = "--direct"')
    stop = verify.index('    remote += "openssl x509', start)
    verify = verify[:start] + (
        '    direct = True\n'
        '    remote = "set -eu\\nsystemctl is-active --quiet token-wrq-edge.service token-wrq-direct.service\\n"\n'
    ) + verify[stop:]
    emit("minipc/verify-ingress.py", change_once(verify, '"validation.json"', '"wrq-validation.json"'))

    # Render only the candidate branch. Do not copy the primary HAProxy sampler.
    collect = template("metrics/collect.py")
    start = collect.index('    if sys.argv[1:] == ["--primary"]:')
    stop = collect.index("        alias, address, fields = ", collect.index("    elif not sys.argv[1:]:", start))
    collect = collect[:start] + "    if not sys.argv[1:]:\n" + collect[stop:]
    collect = change_once(collect, "secondary-load.json", "wrq-load.json")
    collect = change_once(collect, "secondary-incidents.json", "wrq-incidents.json")
    emit("minipc/metrics/collect.py", collect)
    emit("minipc/metrics/sample.sh", template("metrics/sample.sh"))
    emit("minipc/metrics/token-wrq-metrics.service", template("metrics/token-secondary-metrics.service"))

    # Copy only reviewed source, never state, certificate material or a venv.
    for name in ("alidns_hook.py", "alidns-hook.sh", "issue-renew.sh", "remote-clean-stage.sh",
                 "remote-install.sh", "remote-new-csr.sh", "revoke-candidate.sh"):
        text = template("acme/bin/" + name)
        if name == "revoke-candidate.sh":
            text = text.replace("REVOKE TOKEN SECONDARY", "REVOKE TOKEN WRQ")
        emit("minipc/acme/bin/" + name, text.replace(" 115 ", " 120 ").replace("/115 ", "/120 "))
    for ext in ("service", "timer"):
        emit("minipc/acme/systemd/token-wrq-acme." + ext,
             template("acme/systemd/token-secondary-acme." + ext))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--ingress", required=True)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    render(args.destination, args.hostname, args.ingress)
