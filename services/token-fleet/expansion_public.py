"""Offline renderer for already commissioned, dedicated e04/e05 routers."""
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from slb_stage import NODES

FILES = ("direct.conf", "front.conf", "traffic-slb-cert", "traffic-slb-cert.service", "traffic-slb-cert.timer")


def render(slot, output):
    if slot not in ("e04", "e05") or output.exists() or output.is_symlink():
        raise ValueError("expected a dedicated slot and a new directory")
    host = NODES[slot][4]
    original = NODES["e05"][4]
    files = {}
    for name in FILES:
        template = (HERE / "e05-public" / name).read_text()
        if name == "traffic-slb-cert" and template.count(original) != 1:
            raise ValueError("renewal host guard changed")
        contents = template.replace(original, host).replace("e05", slot)
        if slot != "e05" and ("e05" in contents or original in contents):
            raise ValueError("mixed deployment targets")
        files[name] = contents
    if (f"/opt/token-{slot}/candidate/token-direct -dedicated -slb" not in files["direct.conf"]
            or files["front.conf"].count(f"/etc/token-{slot}/public/") != 2
            or host not in files["traffic-slb-cert"]):
        raise ValueError("wrong public entry")
    output.mkdir(mode=0o700)
    for name, contents in files.items():
        with (output / name).open("x") as f:
            f.write(contents)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("expansion_public.py e04|e05 NEW_DIRECTORY")
    render(sys.argv[1], Path(sys.argv[2]))
