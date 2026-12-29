#!/usr/bin/env python3
"""Stage loopback-only fronts on separately verified direct pairs. Never touch a public listener."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import slb
from verify_peer import SSH, REMOTE
from verify_slb import check

NODES = {
    "47": ("edge-node1-demo", "198.51.100.11", "10.201.0.10", "token-p47", "edge-node1-demo"),
    "115": ("edge-node2-demo", "198.51.100.12", "10.202.0.10", "token-secondary", "worker-2.example.invalid"),
    "120": ("edge-node3-demo", "198.51.100.13", "10.203.0.10", "token-wrq", "worker-3.example.invalid"),
    "e04": ("edge-node4-demo", "198.51.100.14", "10.204.0.10", "token-e04", "worker-4.example.invalid"),
    "e05": ("edge-node5-demo", "198.51.100.15", "10.205.0.10", "token-e05", "worker-5.example.invalid"),
}
STATE = Path.home()/".local/state/traffic-slb"
CONF = Path("/etc/traffic-slb")
CA = CONF/"issuer"
SERVICE = "traffic-slb.service"
FEED = "traffic-slb-feed@.service"
UNIT = Path("/etc/systemd/system")


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def run(*args, data=None, timeout=35):
    return subprocess.run(args, input=data or b"", check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=timeout).stdout


def admin(*args, **kwargs):
    return run("sudo", "-n", *args, **kwargs)


def metadata(n):
    alias, public, ip, service, hostname = NODES[n]
    check(slb.load(), alias, n, public)
    base = HERE.parent/service if n in ("115", "120") else Path("/opt")/service/"candidate"
    run("sh", base/"check-alias", timeout=8)
    return alias, ip, service, hostname


def remote(n, script, data=None):
    alias, ip, service, hostname = metadata(n)
    prefix = f"""set -euo pipefail
umask 077
[[ $(hostname) == {hostname} && $(id -u) == 0 ]]
[[ $(ip -4 -o addr show dev eth0 | awk '{{print $4}}') == {ip}/20 ]]
systemctl is-active --quiet {service}-edge.service
"""
    return run(*SSH, "-oClearAllForwardings=yes", alias, "bash -c "+shlex.quote(prefix+script), data=data, timeout=100)


def verify_path(pair):
    import ssl
    src, dst = pair
    alias, local, _, _ = metadata(src)
    _, address, service, _ = metadata(dst)
    leaf = "acme/state/current-cert.pem" if dst == "115" else "current-cert.pem"
    pem = (Path.home()/".local/state"/service/leaf).read_text()
    pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
    reply = run(*SSH, "-oClearAllForwardings=yes", alias, "python3", "-IB", "-", local, address,
                pin, data=REMOTE.encode(), timeout=22).decode().strip()
    require(re.fullmatch(r"TCP \d+\.\d{2} ms, TLSv1\.3 verified, exact leaf, /health HTTP 200", reply), "peer identity")
    print(src, "->", dst, reply, flush=True)


def routes(inv, n, peers):
    ids = [n, *peers]
    require(peers and len(set(ids)) == len(ids) and set(ids) <= set(inv.ids) <= NODES.keys(), "membership")
    require(all(NODES[i][1] == inv.records[i][0] for i in ids), "address drift")
    return dict(fleet=inv.revision, local=n, members=ids, network={i:NODES[i][2] for i in ids})


def encoded(obj):
    return (json.dumps(obj, sort_keys=True, separators=(",", ":"))+"\n").encode()


def setup(inv):
    require(tuple(inv.ids)==tuple(NODES) and not any(os.path.lexists(p) for p in (CONF, STATE, UNIT/FEED)), "pre-existing state")
    require(all(inv.records[k][0]==v[1] for k,v in NODES.items()), "inventory drift")
    policy = dict(fleet=inv.revision, weights={k:1 for k in inv.ids})
    status = slb.read(Path("/run/uptime-traffic/status.json"))
    require(status["fleet"]==inv.revision and inv.valid_weights(status["weights"]) and not status["error"], "snapshot")
    STATE.mkdir(mode=0o700)
    admin("install","-d","-m0755",CONF)
    admin("install","-d","-m0700",CA)
    admin("openssl","genpkey","-algorithm","EC","-pkeyopt","ec_paramgen_curve:P-256","-out",CA/"ca.key")
    admin("openssl","req","-new","-x509","-key",CA/"ca.key","-days","1825","-subj","/CN=Traffic private peers",
          "-addext","basicConstraints=critical,CA:TRUE,pathlen:0","-addext","keyUsage=critical,keyCertSign,cRLSign",
          "-out",CA/"ca.pem")
    admin("install","-m0644","/dev/stdin",CONF/"policy.json",data=encoded(policy))
    admin("install","-m0644",HERE/FEED,UNIT/FEED)
    admin("systemd-analyze","verify","--man=no","traffic-slb-feed@115.service")
    admin("systemctl","daemon-reload")


def put(n, name, data, mode="0644", replace=False):
    require(re.fullmatch(r"/[a-zA-Z0-9_./-]+", name) and ".." not in name, "unsafe path")
    require(not replace or name=="/etc/traffic-slb/routes.json", "immutable")
    op = "mv -T" if replace else "ln"
    remote(n,f"""tmp=$(mktemp {name}.XXXXXXXX)
trap 'rm -f "$tmp"' EXIT
cat > "$tmp"
test "$(sha256sum "$tmp" | cut -d' ' -f1)" = {hashlib.sha256(data).hexdigest()}
chmod {mode} "$tmp"
{op} "$tmp" {name}
""",data)


def preflight(n):
    remote(n,r"""
for p in /etc/traffic-slb /opt/traffic-slb /usr/local/libexec/traffic-slb /run/traffic-slb /var/lib/traffic-feed /etc/tmpfiles.d/traffic-slb.conf /etc/systemd/system/traffic-slb.service; do
    [[ ! -e $p && ! -L $p ]]
done
for u in traffic-feed traffic-slb; do
    if id "$u" >/dev/null 2>&1 || getent group "$u" >/dev/null;then exit 1;fi
done
ports=$(ss -Hlnt '( sport = :23443 or sport = :23444 or sport = :23445 )')
test -z "$ports"
test "$(uname -m)" = x86_64
sshd -t
""")
    require(not os.path.lexists(STATE/("feed-"+n)) and not os.path.lexists(CONF/f"routes-{n}.json"), "previous enrollment")


def install(n, binary, config, receiver=None):
    require((n == "47") == bool(receiver), "47 requires the restricted login receiver")
    preflight(n)
    key = STATE/("feed-"+n)
    run("ssh-keygen","-q","-t","ed25519","-f",key,"-N","","-C","traffic-feed-"+n)
    public = key.with_suffix(".pub").read_text().strip()
    require(re.fullmatch("ssh-ed25519 [A-Za-z0-9+/=]+ traffic-feed-"+n,public), "feed key")
    forced = 'restrict,command="/usr/bin/python3 -IB /opt/traffic-slb/slb_stream.py receive" '
    runtime = "/opt/traffic-slb"
    shell = "/bin/sh"
    if receiver:
        runtime = "/usr/local/libexec/traffic-slb"
        shell = runtime + "/traffic-feed"
        forced = 'restrict,command="traffic-feed-v1" '
        remote(n, f"install -d -m0755 {runtime}")
        put(n,shell,receiver,"0755")
    name = f"worker-{n}.traffic.internal"
    csr = remote(n,f"""
useradd --system --user-group --no-create-home --shell /usr/sbin/nologin traffic-slb
useradd --system --user-group --no-create-home --home-dir /var/lib/traffic-feed --shell {shell} traffic-feed
install -d -m0755 {runtime} /etc/traffic-slb /var/lib/traffic-feed /var/lib/traffic-feed/.ssh
cd /etc/traffic-slb
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out worker.key
openssl req -new -key worker.key -subj /CN={name} -out worker.csr
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out front.key
openssl req -new -x509 -key front.key -days 90 -subj /CN=token.gateway.invalid -addext 'subjectAltName=DNS:token.gateway.invalid' -addext 'basicConstraints=critical,CA:FALSE' -addext 'extendedKeyUsage=serverAuth' -out front.pem
cat worker.csr
""")
    require(len(csr)<4096 and csr.startswith(b'-----BEGIN CERTIFICATE REQUEST-----'),"invalid peer CSR")
    run("openssl","req","-noout","-verify",data=csr)
    ext = f"basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=clientAuth,serverAuth\nsubjectAltName=DNS:{name}\n"
    extfile = CA/f"{n}.ext"
    admin("install","-m0600","/dev/stdin",extfile,data=ext.encode())
    cert = admin("openssl","x509","-req","-CA",CA/"ca.pem","-CAkey",CA/"ca.key","-days","365",
                 "-set_serial","0x"+os.urandom(16).hex(),"-extfile",extfile,data=csr)
    put(n,"/etc/traffic-slb/mesh-ca.pem",admin("cat",CA/"ca.pem"))
    put(n,"/etc/traffic-slb/worker.pem",cert)
    put(n,"/etc/traffic-slb/routes.json",encoded(config))
    put(n,runtime+"/traffic-slb",binary,"0755")
    if not receiver:
        put(n,runtime+"/slb_stream.py",(HERE/"slb_stream.py").read_bytes())
    unit = (HERE/SERVICE).read_text().replace("/opt/traffic-slb/",runtime+"/")
    put(n,"/etc/systemd/system/traffic-slb.service",unit.encode())
    put(n,"/etc/tmpfiles.d/traffic-slb.conf",b"d /run/traffic-slb 2750 traffic-feed traffic-slb -\n")
    put(n,"/var/lib/traffic-feed/.ssh/authorized_keys",(forced+public+"\n").encode())
    remote(n,f"""
cd /etc/traffic-slb
for p in sslclient sslserver; do openssl verify -CAfile mesh-ca.pem -purpose "$p" -verify_hostname {name} worker.pem; done
systemd-tmpfiles --create /etc/tmpfiles.d/traffic-slb.conf
test "$(stat -c '%U:%G:%a' /run/traffic-slb)" = traffic-feed:traffic-slb:2750
systemd-analyze verify --man=no /etc/systemd/system/traffic-slb.service
systemctl daemon-reload
""")
    admin("install","-m0644","/dev/stdin",CONF/f"routes-{n}.json",data=encoded(config))


def start(n):
    feed = f"traffic-slb-feed@{n}.service"
    admin("systemctl","enable","--now",feed)
    remote(n,r"""
timeout 20 bash -ec 'until test -s /run/traffic-slb/state.json; do sleep 1; done'
systemctl enable --now traffic-slb.service
systemctl is-active --quiet traffic-slb.service
""")
    run("systemctl","is-active","--quiet",feed)


def staged_routes(inv, n):
    require(n in NODES, "unknown front")
    require(not os.path.lexists(CONF/f"production-{n}"), "public front is not eligible for staging")
    config = slb.read(CONF/f"routes-{n}.json")
    require(config == routes(inv, n, config["members"][1:]), "unexpected starting set")
    require(remote(n, "cat /etc/traffic-slb/routes.json") == encoded(config), "front drift")
    # A staging change must never stop a serving process.
    guard = ("systemctl is-active --quiet haproxy\n"
             "test -r /etc/haproxy/haproxy.cfg\n"
             "if grep -q 23443 /etc/haproxy/haproxy.cfg; then exit 1; fi" if n=="47" else
             f"systemctl is-active --quiet {NODES[n][3]}-direct\n"
             f'case "$(systemctl show {NODES[n][3]}-direct -p ExecStart --value)" in *-slb*) exit 1;; esac')
    remote(n, guard + """
openssl x509 -in /etc/traffic-slb/front.pem -noout -issuer | grep -q 'CN = token.gateway.invalid'
openssl verify -CAfile /etc/traffic-slb/front.pem -check_ss_sig /etc/traffic-slb/front.pem
""")
    return config


def change_routes(n, config):
    location = CONF/f"routes-{n}.json"
    feed = f"traffic-slb-feed@{n}.service"
    admin("systemctl","stop",feed)
    remote(n,"systemctl stop traffic-slb.service")
    put(n,"/etc/traffic-slb/routes.json",encoded(config),replace=True)
    admin("install","-m0644","/dev/stdin",str(location)+".next",data=encoded(config))
    admin("mv","-T",str(location)+".next",location)
    remote(n,"rm -f /run/traffic-slb/state.json")
    start(n)


def extend(inv, n, peer):
    """Only add a directly validated, reciprocal path to testing fronts."""
    require(n in NODES and peer in NODES and n!=peer,"invalid pair")
    previous = {k:staged_routes(inv,k) for k in (n,peer)}
    updated = {}
    for a,b in ((n,peer),(peer,n)):
        verify_path((a,b))
        current = previous[a]["members"]
        if b not in current:
            updated[a] = routes(inv, a, [*current[1:],b])
    attempted = []
    try:
        for key, target in updated.items():
            require(staged_routes(inv, key)==previous[key],"front changed")
            attempted.append(key)
            change_routes(key,target)
        for key, other in ((n,peer),(peer,n)):
            require(staged_routes(inv,key)==updated.get(key,previous[key]),"mismatched readback")
            remote(key, f"""timeout 28 bash -ec 'until curl -q --noproxy "*" -fs --max-time 3 http://127.0.0.1:23444/metrics | grep -Fxq "slb_ready{{node=\\"{other}\\"}} 1"; do sleep 1; done'""")
    except Exception:
        for key in reversed(attempted):
            if remote(key, "cat /etc/traffic-slb/routes.json") in (encoded(previous[key]),encoded(updated[key])):
                change_routes(key,previous[key])
        raise


def inspect(n):
    print(n, remote(n,r"""
systemctl is-active --quiet traffic-slb.service
ss -Hlnt '( sport = :23443 or sport = :23444 or sport = :23445 )' | awk '{print $4}'
curl -q --noproxy '*' -sS --max-time 4 -o /dev/null -w 'ready=%{http_code}\n' http://127.0.0.1:23444/ready
curl -q --noproxy '*' -fsS --max-time 4 http://127.0.0.1:23444/metrics | grep '^slb_ready'
""").decode().strip(), flush=True)


def main():
    require(socket.gethostname()=="gateway-controller" and os.getuid()==1000,"host")
    os.umask(0o077)
    action, *args = sys.argv[1:]
    inv = slb.load()
    if action=="setup" and not args:
        return setup(inv)
    if action=="paths":
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(verify_path, [tuple(pair.split(":")) for pair in args]))
        return
    if action=="extend" and len(args)==2:
        return extend(inv,*args)
    if action in ("install","install-47"):
        receiver = None
        if action=="install-47":
            path, digest, *args = args
            receiver = Path(path).read_bytes()
            require(args[2]=="47" and hashlib.sha256(receiver).hexdigest()==digest
                    and receiver.startswith(b"\x7fELF"),"receiver identity")
        binary, checksum, n, *peers = args
        config = routes(inv,n,peers)
        data = Path(binary).read_bytes()
        require(hashlib.sha256(data).hexdigest()==checksum and data.startswith(b"\x7fELF"),"binary drift")
        for peer in peers:
            verify_path((n,peer))
            verify_path((peer,n))
        return install(n,data,config,receiver)
    require(action in ("start","inspect","preflight") and args and set(args)<=NODES.keys(),"action")
    for n in args:
        {"start":start,"inspect":inspect,"preflight":preflight}[action](n)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        tb = exc.__traceback__
        while tb:
            if tb.tb_frame.f_code.co_filename==__file__:
                print(tb.tb_frame.f_code.co_name, tb.tb_lineno, file=sys.stderr)
            tb = tb.tb_next
        sys.exit("Check failed: "+type(exc).__name__)
