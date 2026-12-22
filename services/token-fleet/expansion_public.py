"""Offline renderer for the five commissioned public scheduler fronts."""
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from slb_stage import NODES

FILES = ("direct.conf", "front.conf", "traffic-slb-cert", "traffic-slb-cert.service", "traffic-slb-cert.timer")


def render(slot, output):
    if slot not in NODES or output.exists() or output.is_symlink():
        raise ValueError("expected a commissioned slot and a new directory")
    service, host = NODES[slot][3:]
    mode = "-direct-test" if slot == "115" else "-dedicated"
    original = NODES["e05"][4]
    files = {}
    for name in FILES:
        if name == "direct.conf" and slot == "47":
            continue  # Shared HAProxy, never bind a dedicated router.
        template = (HERE / "e05-public" / name).read_text()
        if name == "traffic-slb-cert" and template.count(original) != 1:
            raise ValueError("renewal host guard changed")
        contents = template.replace(original, host).replace("token-e05", service).replace("e05", slot)
        if name == "direct.conf":
            contents = contents.replace("-dedicated", mode)
        if slot == "47" and name == "front.conf":
            # /usr/bin is inaccessible to the unprivileged primary. Verify
            # the public identity during preflight and HAProxy's TLS checks.
            contents = contents.replace("ExecStartPre=/usr/bin/openssl x509 -in %d/front.pem -noout -checkend 86400\n", "")
        if slot != "e05" and ("e05" in contents or original in contents):
            raise ValueError("mixed deployment targets")
        files[name] = contents
    if ((slot != "47" and f"/opt/{service}/candidate/token-direct {mode} -slb" not in files["direct.conf"])
            or files["front.conf"].count(f"/etc/{service}/public/") != 2
            or host not in files["traffic-slb-cert"]):
        raise ValueError("wrong public entry")
    output.mkdir(mode=0o700)
    for name, contents in files.items():
        with (output / name).open("x") as f:
            f.write(contents)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("expansion_public.py 47|115|120|e04|e05 NEW_DIRECTORY")
    render(sys.argv[1], Path(sys.argv[2]))
