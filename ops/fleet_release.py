"""Inspect running binaries through the installed, pinned SSH helpers only."""
import hashlib
import json
import re
import subprocess
import sys

# Reproducible build for the reviewed host release: linux/amd64, go1.26.8,
# CGO_ENABLED=0, -mod=readonly -buildvcs=false -trimpath.
GATEWAY = "e9f910bf95e56347442da9a11a1588c36f36523133faf2083ff1e7c85bb5e425"
TARGETS = {
    "origin": GATEWAY,
    "edge": GATEWAY,
    "scheduler": "af637d36226662be1965799b28c310281cefbaf9304bc996fcdff5a5dff3976f",
    "router": "f91800147c2db6a2f7cafd03749540f9eeb3465d75f43573520260008f7422d4",
}


def inspect_node(stage, slot):
    service = stage.NODES[slot][3]
    origin = service + "-origin.service"

    def pid():
        value = int(stage.run("systemctl", "show", origin, "-p", "MainPID", "--value"))
        if value <= 1:
            raise ValueError("ORIGIN_INACTIVE")
        return value

    initial = pid()
    hashes = {"origin": stage.admin("sha256sum", f"/proc/{initial}/exe").split()[0].decode()}
    units = {"edge": service + "-edge.service", "scheduler": "traffic-slb.service"}
    if slot != "47":
        units["router"] = service + "-direct.service"
    # Only fixed unit names derived from the verified stage inventory.
    cmd = "for unit in " + " ".join(units.values()) + r"""; do
        systemctl is-active --quiet "$unit"
        pid=$(systemctl show "$unit" -p MainPID --value)
        [[ "$pid" =~ ^[0-9]+$ && "$pid" -gt 1 ]]
        sha256sum "/proc/$pid/exe" | cut -d' ' -f1
        test "$pid" = "$(systemctl show "$unit" -p MainPID --value)"
    done
    curl -q --noproxy '*' -fsS --max-time 3 -o /dev/null http://127.0.0.1:23444/ready
    """
    values = stage.remote(slot, cmd).decode("ascii").splitlines()
    hashes.update(zip(units, values, strict=True))
    if initial != pid() or not all(re.fullmatch("[0-9a-f]{64}", v) for v in hashes.values()):
        raise ValueError("UNSTABLE_BINARY")
    return hashes


def compare(slot, hashes):
    if set(hashes) != (set(TARGETS) - ({"router"} if slot == "47" else set())):
        raise ValueError("INCOMPLETE_BINARY_SET")
    return dict(id=slot, running=hashes, paired=hashes["edge"] == hashes["origin"],
                ingress={"47": "shared-haproxy", "115": "isolated-test-sni"}.get(slot, "dedicated"),
                different=[name for name, value in hashes.items() if value != TARGETS[name]])


def inspect(root, slots, revision):
    sys.path.insert(0, str(root / "services/token-fleet"))
    import slb_stage as stage
    fleet = stage.slb.load()
    if set(fleet.ids) != set(stage.NODES):
        raise ValueError("INVENTORY_DRIFT")
    for slot in slots:
        stage.metadata(slot)
    nodes = []
    for slot in slots:
        try:
            hashes = inspect_node(stage, slot)
        except (OSError, subprocess.SubprocessError, ValueError, RuntimeError, IndexError):
            raise ValueError("INSPECTION_FAILED:" + slot) from None
        nodes.append(compare(slot, hashes) if revision else {"id": slot, "running": hashes})
    result = dict(scope="ecs", readOnly=True, fleet=fleet.revision, nodes=nodes)
    if revision:
        result.update(revision=revision, target=TARGETS, canApply=False)
        result["comparisonId"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result
