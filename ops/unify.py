"""One-time, explicitly authorized migration of the three pre-579ae9d pairs.
The DNS writer is separate. Nothing here changes DNS or restarts a scheduler.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess as sp
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release import DEST, CURRENT, SLOTS, require
from fleet_release import TARGETS, inspect_node

sys.path.insert(0, str(DEST / "services/token-fleet"))
import slb_stage as g

JOB = "814813d6-f5bf-4bcf-b965-7f0413bf585c"
ROOT = Path.home()/".local/state/rillmesh"
METRICS = Path("/run/uptime-traffic")
POLICY = g.CONF/"policy.json"
PORT = {"e04": 21042, "e05": 21052, "47": 19862}
OLD = {
    "e04": "e406a84527f17f6a593b8eb1bc65b95fe90e1b930daad07e210284a7bf4c76d5",
    "e05": "3686098f7fee4734a6e37f45cfcbcbcb5519184377b2f0855417b92645ebaf20",
    "47": "d3ebe1e643c97532e31f6cf0760d67c9c8ad1b625877008707a936bb9e6a0e71",
}
ROUTER = "49b8b2fb9133237be0a03913c2ae15992a46b45822cf1bcc19480aa4cafb6536"
FLEET = "db7f0434de5849a1dcb84ce2e9920ca72b5a075c4fa99acbdce4625450ecc773"
PAUSED_AT = 1797998850083  # observedAt of the approved rxt-only CAS
HAPROXY = "55225fec30ae06df4612245a8507328b374cb69675398b65900a3175f6c7765b"


def policy(slot=None):
    return g.encoded(dict(fleet=FLEET, weights={i:int(i != slot) for i in SLOTS}))


def change(slot, restore):
    old, new = (policy(slot), policy()) if restore else (policy(), policy(slot))
    digest = lambda x: hashlib.sha256(x).hexdigest()
    require(digest(policy()) == "ac16ff6b829eff52f3ed4c50f795f849a96a0b9acab0c7cb2770865d42a73110", "POLICY")
    require(POLICY.read_bytes() == old, "POLICY_DRIFT")
    g.admin("bash", "-ec", f"""set -euo pipefail
cd /etc/traffic-slb
test ! -L policy.json
test "$(stat -c %u:%g:%a policy.json)" = 0:0:644
exec 9<policy.json
flock -n 9
check() {{ test "$(sha256sum "$1" | cut -d' ' -f1)" = "$2"; }}
check policy.json {digest(old)}
if test ! -e policy.pre-579ae9d; then cp -p policy.json policy.pre-579ae9d; fi
check policy.pre-579ae9d {digest(policy())}
tmp=$(mktemp .policy.XXXXXXXX)
trap 'rm -f "$tmp"' EXIT
cat > "$tmp"
chmod 644 "$tmp"
check "$tmp" {digest(new)}
check policy.json {digest(old)}
mv -T "$tmp" policy.json
""", data=new)
    require(POLICY.read_bytes() == new, "POLICY_READBACK")


def dns(paused=False):
    d = g.slb.read(METRICS/"status.json")
    expected = {n: (0 if n == "e05" else 25) if paused else 20 for n in SLOTS}
    require(d["fleet"] == FLEET and d["weights"] == expected and not d["error"] and d["ttl"] == 600
            and 0 <= time.time()*1000 - d["observedAt"] < 240000, "DNS_DRIFT")
    auto = json.loads(g.admin("setpriv","--reuid=65532","--regid=65532","--clear-groups","--no-new-privs",
                        "curl","-q","--noproxy","*","--unix-socket","/run/token-secondary-control/auto-dns.sock",
                        "-fsS","--max-time","5","http://localhost/status"))
    require(auto["enabled"] is False and auto["fleet"] == FLEET, "AUTO_DNS")
    return d["observedAt"]


def wait_pool(muted):
    for _ in range(60):
        good = True
        for n in SLOTS:
            d = g.slb.read(METRICS/f"slb-{n}.json")
            now = time.time()*1000
            if (d.get("fleet") != FLEET or d.get("mode") != "slb" or
                    not all(-2000 <= now-d.get(k,0)<35000 for k in ("feedAt","at")) or
                    set(d.get("nodes", {})) != set(SLOTS) or d["waiting"] or
                    any(v["weight"] != int(k != muted) or v["ready"] != int(k != muted)
                        or (k == muted and v["inflight"]) for k,v in d["nodes"].items())):
                good = False
        if good:
            return
        time.sleep(2)
    raise ValueError("POOL_NOT_READY")


def capacity(exclude):
    for n in SLOTS:
        if n == exclude:
            continue
        d = g.slb.read(METRICS/(g.NODES[n][3].removeprefix("token-")+"-load.json"))
        rows = d["history"][-6:]
        require(len(rows)==6 and 0<=time.time()*1000-d["at"]<35000 and d["totals"]["originLimit"]==24
                and d["totals"]["originActive"] < 16 and sum(r["tx"] for r in rows)/6 < 2.55 and
                all(r["limit"]==24 and r["active"]<16 and r["rejected"]==r["originRejected"]==0
                    and r["upstream"]==r["invalid"]==0 for r in rows), "NO_HEADROOM:"+n)


def check_pair(n):
    folder = Path("/opt")/g.NODES[n][3]/"candidate"
    g.metadata(n)
    g.run("sh",folder/"verify-private.sh",timeout=65)
    g.metadata(n)
    g.run("python3","-IB",folder/"verify-ingress.py",timeout=90)
    print(n,"dual mTLS, leaf, HTTP/HTTPS, login, Helper and API auth passed",flush=True)


def primary(action):
    """Change only the already authorized Token runtime gate, not the HAProxy config."""
    require(action in ("off", "on", "status"), "ACTION")
    source = (DEST/"services/token-fleet/primary_edge.py").read_text().split('if __name__ == "__main__":')[0]
    script = source + f'\naction={action!r}\nexpected={HAPROXY!r}\n' + '''
assert hashlib.sha256(Path("/etc/haproxy/haproxy.cfg").read_bytes()).hexdigest() == expected
assert Path("/etc/token-primary/accepted.sha256").read_text().strip() == expected
def check_baseline():
    rows={(row["pxname"],row["svname"]):row["status"] for row in csv.DictReader(io.StringIO(cli("show stat").lstrip("# ")))}
    assert sum(k[1]=="FRONTEND" and v=="OPEN" for k,v in rows.items())==6
    assert all(rows[k+"_backend","mailu"]=="no check" for k in ["smtp","smtps","submission","imaps"])
    assert all(rows[k+"_backend",s]=="UP" for k in ["web_https","web_http"] for s in ["minipc_wg","minipc_ssh"])
    assert rows["token47_scheduler","front"]=="UP"
check_baseline()
assert ready()
if action=="off":
    for addr in ("10.77.0.2:32443","127.0.0.1:18443"):
        import subprocess
        subprocess.run(["curl","-q","--noproxy","*","-fsS","--max-time","5","--connect-to",
            HOST+":443:"+addr,"-o","/dev/null","https://"+HOST+"/health"],check=True)
    assert status()==("compressed",True)
    operate("off")
if action=="on":
    assert status()==("passthrough",True)
    operate("on")
check_baseline()
assert status()==("passthrough" if action=="off" else "compressed",True)
'''
    g.remote("47","python3 -IB -",data=script.encode())
    print("47 HAProxy baseline and Token gate verified:",action,flush=True)


def dispatch_check(n):
    def sample():
        raw=g.remote(n,"curl -q --noproxy '*' --max-time 4 -fsS http://127.0.0.1:23444/metrics")
        data={k:int(v) for k,v in (line.split() for line in raw.decode().splitlines())}
        def total(key):
            return sum(data[f'slb_{key}{{node="{i}"}}'] for i in SLOTS)
        return total("requests_total"), (total("transport_failures_total"),total("backend_503_total"),data["slb_rejected_total"])
    before=sample()
    check_pair(n)
    after=sample()
    require(after[0]-before[0]>=6 and before[1]==after[1],"DISPATCH_VERIFY")
    print(n,"new public assignments",after[0]-before[0],"no new scheduler errors",flush=True)


def ready(n):
    g.remote(n, """systemctl is-active --quiet traffic-slb-cert.timer
curl -q --noproxy '*' --max-time 4 -fsS -o /dev/null http://127.0.0.1:23444/ready
curl -q --noproxy '*' --max-time 5 -fsS --connect-to token.72602.space:443:127.0.0.1:19843 -o /dev/null https://token.72602.space/health
""")


def zero(port):
    return f"""curl -q --noproxy '*' -fsS --max-time 3 http://127.0.0.1:{port}/metrics | grep -Fx 'relay_inflight 0' >/dev/null\n"""


EMPTY = """test -z "$(ss -Hnt state established '( sport = :443 or sport = :80 )')"\n"""


def idle(n):
    for _ in range(120):
        try:
            for i in range(2):
                g.run("bash","-ec",zero(PORT[n]))
                g.remote(n, zero(19844)+(EMPTY if n=="e05" else ""))
                if not i:
                    time.sleep(1)
            return
        except sp.CalledProcessError:
            time.sleep(3)
    raise ValueError("NOT_DRAINED")


def expected(n, new):
    pair = TARGETS["edge"] if new else OLD[n]
    hashes = dict(edge=pair,origin=pair,scheduler=TARGETS["scheduler"])
    if n!="47":
        hashes["router"] = ROUTER if n=="e05" and not new else TARGETS["router"]
    return hashes


def replace(n, key, rollback=False):
    tag = g.NODES[n][3]
    local = key=="origin"
    unit = tag+"-"+("direct" if key=="router" else key)+".service"
    path = f"/opt/{tag}/candidate/token-"+("direct" if key=="router" else "gateway")
    if n=="47" and key=="edge":
        path="/usr/local/bin/token-p47-gateway"
    old, new = expected(n,rollback)[key],expected(n,not rollback)[key]
    require(old!=new,"NO_CHANGE")
    prepare = f'''set -euo pipefail
file={path}
unit={unit}
backup="$file.before-579ae9d"
test ! -L "$file"
test "$(stat -c '%u:%g:%a' "$file")" = 0:0:755
live() {{ readlink /proc/$(systemctl show "$unit" -p MainPID --value)/exe; }}
check() {{ test "$(sha256sum "$1" | cut -d' ' -f1)" = "$2"; }}
test "$(live)" = "$file"
check "$file" {old}
check /proc/$(systemctl show "$unit" -p MainPID --value)/exe {old}
tmp=$(mktemp "$file.next.XXXXXXXX")
trap 'rm -f "$tmp"' EXIT
'''
    if rollback:
        prepare+='test ! -L "$backup"\ncat "$backup" > "$tmp"\n'
    else:
        prepare+=f'''test ! -e "$backup" || check "$backup" {old}
test ! -L "$backup"
if test ! -e "$backup"; then cp -p "$file" "$backup"; fi
check "$backup" {old}
'''
        prepare+=('cat > "$tmp"\n' if local else f'cat /opt/rillmesh-stage/{JOB}/candidate/{key} > "$tmp"\n')
    prepare+=f'''chmod 755 "$tmp"
check "$tmp" {new}
check "$file" {old}
'''
    prepare+=zero(PORT[n] if local else 19844)
    if key=="router":
        prepare+=EMPTY
    prepare+=f'''mv -T "$tmp" "$file"
systemctl restart "$unit"
systemctl is-active --quiet "$unit"
test "$(live)" = "$file"
check /proc/$(systemctl show "$unit" -p MainPID --value)/exe {new}
'''
    g.run("bash","-n",data=prepare.encode())
    if local:
        data=None if rollback else (ROOT/"drills"/JOB/n/"candidate/origin").read_bytes()
        g.admin("bash","-ec",prepare,data=data,timeout=110)
    else:
        g.remote(n,prepare)
    print(n,key,"restored" if rollback else "installed",new[:12],flush=True)


def check_window(n, first):
    if n != "e05":
        dns()
        return
    require(first == PAUSED_AT, "PAUSE_RECEIPT")
    require(600000 <= dns(True) - first < 3600000, "WAIT_FOR_TTL_OR_EXPIRED")


def preflight_files(n):
    """Verify every staged file before replacing the first member of a pair."""
    path = ROOT/"drills"/JOB/n/"candidate/origin"
    require(not path.is_symlink() and hashlib.sha256(path.read_bytes()).hexdigest() == TARGETS["origin"],
            "ORIGIN_ARTIFACT")
    checks = []
    for name in (("edge","router") if n=="e05" else ("edge",)):
        staged = f"/opt/rillmesh-stage/{JOB}/candidate/{name}"
        checks.append(f'''test ! -L {staged}
test "$(stat -c %u:%g:%a {staged})" = 0:0:500
test "$(sha256sum {staged} | cut -d' ' -f1)" = {TARGETS[name]}''')
    g.remote(n, "\n".join(checks))


def main(n, action, first):
    require(socket.gethostname()=="72602-minipc" and os.getuid()==1000 and CURRENT.readlink()==DEST
            and g.slb.load().revision==FLEET, "CONTEXT")
    require(g.slb.read(ROOT/"drills"/JOB/"receipt.json")["phase"]=="verified","NO_DRILL")
    g.metadata(n)
    if action=="drain":
        dns()
        wait_pool(None)
        capacity(n)
        require(inspect_node(g,n)==expected(n,False),"VERSION_DRIFT")
        preflight_files(n)
        if n=="47":
            primary("status")
        ready(n)
        check_pair(n)
        change(n,False)
        wait_pool(n)
        print(n,"withdrawn on all schedulers, no assignments outstanding")
        return
    require(POLICY.read_bytes()==policy(n),"NOT_WITHDRAWN")
    if action=="restore":
        require(inspect_node(g,n) in [expected(n,True),expected(n,False)],"INCONSISTENT")
        ready(n)
        check_pair(n)
        dns()
        change(n,True)
        wait_pool(None)
        print(n,"restored; all schedulers ready")
        return
    check_window(n,first)
    wait_pool(n)
    capacity(n)
    require(inspect_node(g,n)==expected(n,False),"VERSION_DRIFT")
    preflight_files(n)
    idle(n)
    wait_pool(n)
    capacity(n)
    require(POLICY.read_bytes()==policy(n),"POLICY_DRIFT")
    check_window(n,first)
    if n=="47":
        primary("off")
        g.run("curl","-q","--noproxy","*","-fsS","--max-time","7","--resolve",
              "token.72602.space:443:"+g.NODES[n][1],"-o","/dev/null","https://token.72602.space/health")
        idle(n)
    replace(n,"origin")
    replace(n,"edge")
    if n=="e05":
        replace(n,"router")
    for _ in range(30):
        try:
            ready(n)
            g.remote(n, "curl -q --noproxy '*' -fsS --max-time 3 http://127.0.0.1:19844/metrics | grep -Fx 'relay_limit 24' >/dev/null")
            break
        except sp.CalledProcessError:
            time.sleep(1)
    else:
        raise ValueError("EDGE_NOT_READY")
    require(inspect_node(g,n)==expected(n,True),"VERIFY_FAILED")
    if n=="47":
        primary("on")
    if n=="e05":
        # Allow two cycles of the SNI router's readiness and public chain probe.
        time.sleep(4)
    dispatch_check(n)
    print(n,"verified; still drained",flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node",choices=PORT)
    parser.add_argument("action",choices=("drain","replace","restore"))
    parser.add_argument("--first-paused",type=int)
    a=parser.parse_args()
    with (ROOT/"unify.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:
            main(a.node,a.action,a.first_paused)
        except Exception as e:
            print("STOP and inspect",a.node,a.action,str(e) if isinstance(e,ValueError) else type(e).__name__)
            raise SystemExit(1)
