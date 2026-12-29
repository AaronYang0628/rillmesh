#!/usr/bin/env python3
"""Commission a new dedicated entry from an offline-reviewed, root-owned plan.

Never discover SSH targets from reservations. No DNS writer or fleet promotion.
"""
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

HOME = Path("/home/meshoperator")
PLANS = Path("/etc/token-fleet-onboard")
UNITS = Path("/etc/systemd/system")
USER_UNITS = HOME / ".config/systemd/user"
CONTROL = Path("/opt/token-secondary-control")
SSH = ["ssh", "-T", "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oHostKeyAlgorithms=ssh-ed25519",
       "-oUpdateHostKeys=no", "-oClearAllForwardings=yes", "-oForwardAgent=no", "-oControlPath=none",
       "-oConnectTimeout=8", "-oConnectionAttempts=1", "-oLogLevel=ERROR"]


def require(valid):
    if not valid:
        raise ValueError("onboarding check failed")


def run(*args, data=None, timeout=35):
    return subprocess.run(args, input=data or b"", timeout=timeout, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, check=True).stdout


def sudo(*args, **kwargs):
    return run("/usr/bin/sudo", "-n", *args, **kwargs)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def trusted(path):
    meta = path.lstat()
    require(not path.is_symlink() and meta.st_uid == 0 and not meta.st_mode & 0o022)


def approved(job):
    slot = job["id"]
    require(re.fullmatch(r"e(?:0[4-9]|[1-9][0-9])", slot))
    root = PLANS / slot
    if not os.path.lexists(root):
        return None
    trusted(PLANS)
    trusted(root)
    for path in root.rglob("*"):
        trusted(path)
        require(path.is_dir() or path.is_file())
    manifest = (root / "SHA256SUMS").read_bytes()
    files = {str(p.relative_to(root)): digest(p.read_bytes()) for p in root.rglob("*")
             if p.is_file() and p.name != "SHA256SUMS"}
    lines = manifest.decode().splitlines()
    require(len(lines) == len(files) and set(lines) == {f"{v}  {k}" for k, v in files.items()})
    require({"target.json", "fleet.json", "token-gateway", "token-direct", "origin-host/check-alias"} <= files.keys())
    target = json.loads((root / "target.json").read_bytes())
    require(all(target[k] == job[k] for k in ("fleet", "id", "address", "mbps")))
    alias = target["alias"]
    require(re.fullmatch("edge-[a-z0-9][a-z0-9-]{0,30}-demo", alias) and alias not in {"edge-node2-demo", "edge-node3-demo"})
    require(re.fullmatch("[A-Za-z0-9][A-Za-z0-9.-]{0,62}", target["hostname"]))
    require(re.fullmatch("SHA256:[A-Za-z0-9+/]{43}", target["fingerprint"]))
    require(re.fullmatch(r"10\.222\.\d{1,3}\.\d{1,3}", target["ingress"]))
    # Trust is provisioned by the local operator installing a reviewed bundle.
    # Display names and dashboard registrations cannot grant SSH access.
    current = json.loads((CONTROL / "fleet.json").read_bytes())
    require(digest(json.dumps(current, sort_keys=True, separators=(",", ":")).encode()) == job["fleet"])
    staged = current + [dict(id=slot, address=target["address"], mbps=target["mbps"],
                             plannedMbps=target["mbps"], mode="relay", recordId=None)]
    require(json.loads((root / "fleet.json").read_bytes()) == staged)
    return Entry(root, target), digest(manifest)


class Entry:
    def __init__(self, root, target):
        self.root, self.target = root, target
        self.slot = target["id"]
        self.name = name = "token-" + self.slot
        self.local, self.edge = root / "origin-host", root / "edge"
        self.etc = Path("/etc") / name
        self.binary = Path("/opt") / name / "candidate"
        self.state = HOME / ".local/state" / name
        self.base = 21000 + 10 * int(self.slot[1:])
        self.ports = (self.base + 1, self.base + 5)
        self.units = [name + suffix for suffix in ("-limit.socket", "-origin.service", "-metrics.service",
                                                    "-cert.timer", "-cert.service")]
        self.link = name + "-link@.service"

    def identity(self):
        run("sh", self.local / "check-alias")
        keys = run("ssh-keygen", "-F", self.target["address"], "-f", HOME / ".ssh/known_hosts")
        ed, = [line for line in keys.splitlines() if not line.startswith(b"#") and line.split()[1] == b"ssh-ed25519"]
        require(run("ssh-keygen", "-lf", "-", data=ed+b"\n").decode().split()[1] == self.target["fingerprint"])
        cfg = run(*SSH, "-G", self.target["alias"]).decode().splitlines()
        for key, value in (("hostname", self.target["address"]), ("port", "22"), ("user", "root")):
            require([line.split()[1] for line in cfg if line.startswith(key+" ")] == [value])

    def remote(self, script, data=None):
        self.identity()
        command = ("set -euo pipefail\numask 077\n"
                   f'[[ $(hostname) == {self.target["hostname"]} && $(id -u) == 0 ]]\n'
                   f'name={self.name}\n' + script)
        return run(*SSH, self.target["alias"], "bash -c "+shlex.quote(command), data=data, timeout=120)

    def put(self, dest, data, mode="0644"):
        require(re.fullmatch(r"/[a-zA-Z0-9@._/-]+", dest) and ".." not in dest)
        self.remote(f"""test ! -e {dest} && test ! -L {dest} || exit 30
file=$(mktemp {dest}.XXXXXXXX)
trap 'rm -f "$file"' EXIT
cat > "$file"
test "$(sha256sum "$file" | cut -d' ' -f1)" = {digest(data)}
chmod {mode} "$file"
ln "$file" {dest}""", data)

    def preflight(self):
        require(not any(os.path.lexists(p) for p in (
            self.etc, self.binary.parent, self.state, USER_UNITS / self.link,
            Path(f"/var/lib/{self.name}-limit"), Path(f"/run/token-secondary-control/limit-{self.slot}.sock"),
            *(UNITS / u for u in self.units))))
        sudo("true")
        run("systemctl", "--user", "list-jobs", "--no-legend")
        for port in (self.base+1, self.base+2):
            require(not run("ss", "-Hlnt", f"sport = :{port}"))
        service = json.loads(run("kubectl", "-n", "basic-components", "get", "svc",
                                 "ingress-nginx-controller", "-o", "json"))["spec"]
        require(service["clusterIP"] == self.target["ingress"] and any(p["port"] == 443 for p in service["ports"]))
        issuer = json.loads(run("kubectl", "get", "clusterissuer", "lets-encrypt", "-o", "json"))
        require(any(c["type"] == "Ready" and c["status"] == "True" for c in issuer["status"]["conditions"]))
        require(run("kubectl", "-n", "application", "auth", "can-i", "create",
                    "certificaterequests.cert-manager.io").strip() == b"yes")
        self.remote(f"ports='80 443 19843 19844 {self.ports[0]} {self.ports[1]}'\n" + r"""
source /etc/os-release
[[ $ID == ubuntu && $VERSION_ID == 24.04 && $(uname -m) == x86_64 ]]
test -f /sys/fs/cgroup/cgroup.controllers
test -d /sys/class/net/eth0
test -d /etc/ssh/sshd_config.d
for cmd in curl openssl ss systemctl setpriv sshd useradd sha256sum; do command -v "$cmd" >/dev/null; done
sshd -t
systemctl is-active --quiet ssh.service
if id "$name" >/dev/null 2>&1 || getent group "$name" >/dev/null; then exit 2; fi
for p in /opt/"$name" /etc/"$name" /var/lib/"$name"-login /etc/ssh/sshd_config.d/10-"$name".conf \
         /etc/systemd/system/"$name"-{edge,direct}.service; do
    [[ ! -e $p && ! -L $p ]]
done
for port in $ports; do listeners=$(ss -Hlnt "sport = :$port"); [[ -z $listeners ]]; done
awk '/^MemTotal:/{exit !($2>=1000000)}' /proc/meminfo
test "$(df -Pk /opt | awk 'END {print $4}')" -gt 524288
setpriv --reuid=nobody --regid=nogroup --clear-groups --no-new-privs \
  sh -ec 'test -r /proc/stat; test -r /proc/pressure/memory; test -r /sys/class/net/eth0/statistics/tx_bytes'
""")

    def links(self):
        self.state.mkdir(mode=0o700)
        lines = []
        for port in self.ports:
            key = self.state / f"link-{port}"
            run("ssh-keygen", "-q", "-t", "ed25519", "-f", key, "-N", "", "-C", f"{self.name}-{port}")
            pub = key.with_name(key.name+".pub").read_text().strip()
            require(pub.startswith("ssh-ed25519 ") and "\n" not in pub)
            lines.append(f'restrict,port-forwarding,permitlisten="127.0.0.1:{port}",command="/usr/sbin/nologin" {pub}')
        self.remote(r"""
login=/var/lib/$name-login
useradd --system --user-group --no-create-home --home-dir "$login" --shell /usr/sbin/nologin "$name"
install -d -m0755 "$login" "$login/.ssh" "/opt/$name" "/opt/$name/candidate"
install -d -m0700 "/etc/$name" "/etc/$name/public" "/etc/$name/link"
conf=/etc/ssh/sshd_config.d/10-$name.conf
[[ ! -e $conf && ! -L $conf ]]
before=$(sshd -T -C user=root,host=localhost,addr=127.0.0.1 | sha256sum)
trap 'rm -f "$conf"; sshd -t && systemctl reload ssh.service' ERR
install -m0644 /dev/stdin "$conf"
sshd -t
test "$(sshd -T -C user=root,host=localhost,addr=127.0.0.1 | sha256sum)" = "$before"
cfg=$(sshd -T -C user="$name",host=localhost,addr=127.0.0.1)
for v in 'allowtcpforwarding remote' 'gatewayports no' 'maxsessions 0' 'permitopen none' \
         'authenticationmethods publickey' 'allowstreamlocalforwarding no'; do grep -Fxq "$v" <<<"$cfg"; done
systemctl reload ssh.service
systemctl is-active --quiet ssh.service
trap - ERR
""", (self.edge / f"10-{self.name}.conf").read_bytes())
        self.put(f"/var/lib/{self.name}-login/.ssh/authorized_keys", ("\n".join(lines)+"\n").encode())

    def certificates(self):
        # The two link private keys and the public TLS key never leave their hosts.
        link, ca = self.etc / "link", self.etc / "issuer"
        def openssl(*args, data=None):
            return sudo("openssl", *args, data=data)
        def newkey(path):
            openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", path)
        newkey(ca / "ca.key")
        openssl("req", "-new", "-x509", "-key", ca / "ca.key", "-days", "3650",
                "-subj", f"/CN={self.name}-ca", "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-out", link / "ca.pem")
        newkey(link / "origin.key")
        origin = openssl("req", "-new", "-key", link / "origin.key", "-subj", "/CN=relay-origin.internal")
        edge = self.remote(r"""
cd /etc/$name/link
openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -out edge.key
openssl req -new -key edge.key -subj /CN=relay-edge.internal
""")
        self.put(str(link / "ca.pem"), sudo("cat", link / "ca.pem"))
        self.issue("origin", origin)
        self.issue("edge", edge)

    def issue(self, role, csr):
        link, ca = self.etc / "link", self.etc / "issuer"
        usage = {"origin": "serverAuth", "edge": "clientAuth"}[role]
        ext = (f"basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
               f"extendedKeyUsage={usage}\nsubjectAltName=DNS:relay-{role}.internal\n")
        path = ca / (role + ".ext")
        sudo("install", "-m0600", "/dev/stdin", path, data=ext.encode())
        cert = sudo("openssl", "x509", "-req", "-CA", link / "ca.pem", "-CAkey", ca / "ca.key",
                    "-set_serial", "0x"+os.urandom(16).hex(), "-days", "825", "-extfile", path, data=csr)
        if role == "origin":
            sudo("install", "-m0600", "/dev/stdin", link / "origin.pem", data=cert)
        else:
            self.put(str(link / "edge.pem"), cert)

    def install(self):
        self.links()
        sudo("install", "-d", "-m0700", self.etc, self.etc / "link", self.etc / "issuer")
        self.certificates()
        self.install_units()
        self.start()

    def install_units(self):
        sudo("install", "-d", "-m0755", self.binary.parent, self.binary)
        sudo("cp", "-a", str(self.local)+"/.", self.binary)
        sudo("install", "-m0755", self.root / "token-gateway", self.binary)
        sudo("install", "-m0600", self.local / "origin.conf", self.etc)
        for unit in self.units:
            src = self.local / "metrics" if unit.endswith("-metrics.service") else self.local
            sudo("install", "-m0644", src / unit, UNITS)
        run("install", "-m0644", self.local / self.link, USER_UNITS)
        for name in ("token-gateway", "token-direct"):
            self.put(str(self.binary / name), (self.root / name).read_bytes(), "0755")
        self.put(str(self.etc / "edge.conf"), (self.edge / "edge.conf").read_bytes(), "0600")
        for role in ("edge", "direct"):
            unit = f"{self.name}-{role}.service"
            self.put(str(UNITS / unit), (self.edge / unit).read_bytes())
        self.remote('systemd-analyze verify --man=no /etc/systemd/system/"$name"-{edge,direct}.service\n'
                    'systemctl daemon-reload')
        sudo("systemd-analyze", "verify", "--man=no", *(UNITS / u for u in self.units))
        sudo("systemctl", "daemon-reload")
        run("systemctl", "--user", "daemon-reload")
        links = [f"{self.name}-link@{p}.service" for p in self.ports]
        run("systemd-analyze", "--user", "verify", "--man=no", *links)

    def start(self):
        links = [f"{self.name}-link@{p}.service" for p in self.ports]
        sudo("systemctl", "enable", "--now", *self.units[:2])
        run("systemctl", "--user", "enable", "--now", *links)
        sudo("systemctl", "start", self.units[-1], timeout=360)
        run("sh", self.binary / "verify-private.sh", timeout=65)
        self.remote('systemctl enable --now "$name-edge.service" "$name-direct.service"')
        sudo("systemctl", "enable", "--now", self.units[2], self.units[3])

    def verify(self):
        for src in ("check-alias", "verify-private.sh", "verify-ingress.py"):
            trusted(self.binary / src)
            require((self.binary / src).read_bytes() == (self.local / src).read_bytes())
        require(digest((self.binary / "token-gateway").read_bytes()) == digest((self.root / "token-gateway").read_bytes()))
        for executable in ("token-gateway", "token-direct"):
            checksum = self.remote(f"sha256sum /opt/$name/candidate/{executable} | cut -d' ' -f1")
            require(checksum.decode().strip() == digest((self.root / executable).read_bytes()))
        run("sh", self.binary / "verify-private.sh", timeout=65)
        run("python3", "-IB", self.binary / "verify-ingress.py", "--receipt", timeout=155)
        for unit in self.units[:-1]:
            run("systemctl", "is-active", "--quiet", unit)
        stats = Path("/run/uptime-traffic") / f"{self.slot}-load.json"
        for attempt in range(7):
            if stats.is_file() and not stats.is_symlink():
                snapshot = json.loads(stats.read_bytes())
                status = json.loads(sudo("setpriv", "--reuid=65532", "--regid=65532", "--clear-groups",
                                         "--no-new-privs", "/usr/bin/curl", "-q", "--noproxy", "*", "-fsS",
                                         "--max-time", "5", "--unix-socket",
                                         f"/run/token-secondary-control/limit-{self.slot}.sock", "http://localhost/limit"))
                if (0 <= time.time()*1000-snapshot["at"] < 35000 and snapshot["history"]
                        and status["synced"] is True and snapshot["history"][-1]["at"] == snapshot["at"]
                        and 8 <= snapshot["history"][-1]["limit"] == snapshot["totals"]["originLimit"] == status["limit"] <= 24):
                    return
            if attempt < 6:
                time.sleep(5)
        raise RuntimeError("paired samples unavailable")


def execute(job):
    action, plan = job["action"], job["plan"]
    failure = {"preflight": "identity", "deploy": "expired", "verify": "unverified"}[action]
    try:
        bundle = approved(job)
        if not bundle:
            return ("unbound" if action == "preflight" else failure), plan
        node, actual = bundle
        if action != "preflight":
            require(plan == actual)
        node.identity()
        if action != "verify":
            if action == "preflight":
                failure = "environment"
            node.preflight()
            if action == "preflight":
                return "ready", actual
            failure = "review"
            node.install()
        failure = "unverified"
        node.verify()
        return "healthy", actual
    except Exception as exc:
        trace = exc.__traceback__
        while (trace.tb_next and trace.tb_next.tb_frame.f_code.co_filename == __file__
               and trace.tb_next.tb_frame.f_code.co_name not in {"run", "require", "sudo"}):
            trace = trace.tb_next
        # Only fixed source coordinates and exit status. Never print a
        # subprocess exception, argv, request content or remote output.
        print(f"{type(exc).__name__}:{trace.tb_lineno}:{getattr(exc, 'returncode', 0)}", file=sys.stderr)
        return failure, plan


if __name__ == "__main__":
    require(socket.gethostname() == "gateway-controller" and os.getuid() == 1000)
    os.umask(0o077)
    print(json.dumps(execute(json.loads(sys.stdin.buffer.read(2048)))))
